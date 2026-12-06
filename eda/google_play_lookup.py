#!/usr/bin/env python3
"""Stage 1 read-only Google Play analogs for the approved RuStore EDA candidates.

Only rustore_catalog.gap.gp network adapters are used. Raw search/card responses
are cached under eda/data/gp/<package>/; the default rerun is strictly offline
when all responses are cached. No database, phone, or gap/store/jobs access.
"""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import io
import json
import math
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rustore_catalog.gap import gp  # noqa: E402

CANDIDATES = ROOT / "out" / "candidates.csv"
CACHE_ROOT = ROOT / "data" / "gp"
OUT = ROOT / "out"
PROXY_ALIAS = "eda-local-http-proxy"
TIMEOUT = 30
N_HITS = 20
LANG = "ru"
COUNTRY = "ru"
FORMAT_VERSION = 1
HIT_FIELDS = [
    "package_name", "candidate_name", "anchor_tag", "app_id", "title", "developer",
    "developer_id", "genre", "genre_id", "score", "ratings", "reviews", "installs_text",
    "min_installs", "price", "free", "offers_iap", "ad_supported", "content_rating",
    "released_raw", "updated_ts", "version", "summary", "url", "query_ordinals",
    "first_query_ordinal", "first_search_position", "card_cache_file", "card_sha256",
]

# Small, explicit dictionary: tag vocabulary is not assumed to be English or to
# describe the same canonical mechanic in every candidate.
MECHANICS = {
    "Пасьянс маджонг": ("mahjong solitaire", "пасьянс маджонг"),
    "Поиск совпадений": ("tile match 3", "совпадение плиток три в ряд"),
    "Пасьянс": ("mahjong solitaire", "пасьянс маджонг"),
    "Кроссворды": ("word connect crossword", "кроссворды слова"),
    "Поиск выхода": ("arrows puzzle escape", "стрелки побег головоломка"),
    "Магия": ("idle rpg pixel", "ролевая idle игра пиксельная"),
    "Развитие памяти": ("logic brain memory puzzle", "логические задачи развитие памяти"),
    "Пиксельная графика": ("nonogram picross", "японские кроссворды нонограммы"),
    "Поиск отличий": ("find the difference", "найди отличия"),
    "Арканоид": ("bubble shooter", "стрельба по шарикам"),
    "Idle-игра": ("idle clicker", "idle игра кликер"),
    "Три в ряд": ("match 3", "три в ряд"),
    "Крестики-нолики": ("tic tac toe", "крестики нолики"),
    "Поиск пар": ("tile match 3", "поиск пар три в ряд"),
    "Экономическая стратегия": ("idle tower builder", "экономическая стратегия небоскреб"),
    "Автомобили": ("car games kids", "машинки игры для малышей"),
    "Раннеры": ("dinosaur runner", "динозавр раннер"),
    "MMORPG": ("card mmorpg", "карточная mmorpg"),
}
BROAD_TAGS = {
    "офлайн", "однопользовательская игра", "интеллектуальные игры",
    "логическая игра", "гиперказуальная игра", "обучающие", "соревновательная",
    "пиксельная графика",
}
SEO_TOKENS = {
    "игра", "игры", "игру", "game", "games", "free", "offline", "online",
    "бесплатно", "бесплатная", "бесплатный", "оффлайн", "онлайн", "без",
    "интернета", "на", "в", "и", "одна", "русском", "уровней", "уровня", "3d", "2d", "навсегда",
}
BRAND_TOKENS = {
    "tile", "explorer", "wow", "jcross", "rowbux", "новы", "магии",
    "классический", "классическая",
}
CAVEATS = [
    "Порядок выдачи Google Play поиска не является рейтингом популярности.",
    "minInstalls — накопленная нижняя граница числа установок за всё время; она не сопоставима с месячными загрузками RuStore.",
    "Отсутствие игры в RuStore этим поиском не доказывается: покрытие магазина и поиск ограничены.",
    "Совпадение названий между магазинами ненадёжно; карточки — поисковые аналоги, а не подтверждённые соответствия.",
    "Поиск ограничен 20 хитами на запрос, русским языком и регионом ru; выборка не является полным рынком.",
    "Доля same_developer использует точное нормализованное совпадение названий разработчиков и может пропускать алиасы.",
    "Доли булевых полей и медианы рейтинга считаются по известным значениям; покрытие указано отдельно.",
    "Неудачные загрузки карточек закэшированы как ошибки и повторно не запрашиваются без явного --retry-failures.",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8")


def atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(payload)
    temporary.replace(path)


def write_json(path: Path, value: Any) -> None:
    atomic_write(path, json_bytes(value))


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def load_candidates() -> list[dict[str, str]]:
    with CANDIDATES.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    required = {"name", "main_category", "tags", "anchor_tag"}
    if not rows or not required.issubset(rows[0]):
        raise ValueError(f"{CANDIDATES}: expected non-empty CSV with {sorted(required)}")
    packages = [row["package_name"] for row in rows]
    if len(packages) != len(set(packages)):
        raise ValueError(f"{CANDIDATES}: duplicate package_name")
    for row in rows:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", row["package_name"]):
            raise ValueError(f"Unsafe package_name for cache path: {row['package_name']!r}")
    return rows


def parse_tags(value: str) -> list[str]:
    try:
        parsed = ast.literal_eval(value or "[]")
    except (SyntaxError, ValueError):
        parsed = value.split(";") if value else []
    return [str(tag).strip() for tag in parsed if str(tag).strip()]


def title_keywords(title: str) -> str:
    tokens = re.findall(r"[^\W_]+", title.casefold(), flags=re.UNICODE)
    kept = [token for token in tokens if token not in SEO_TOKENS | BRAND_TOKENS and not token.isdigit()]
    return " ".join(dict.fromkeys(kept)).strip()


def build_queries(row: dict[str, str]) -> list[dict[str, str]]:
    anchor = row["anchor_tag"].strip()
    mechanic_en, mechanic_ru = MECHANICS.get(anchor, (anchor, anchor))
    tags = [tag for tag in parse_tags(row["tags"]) if tag.casefold() not in BROAD_TAGS]
    tag_query = " ".join([mechanic_en, mechanic_ru, *tags[:1]])
    cleaned_title = title_keywords(row["name"])
    # The title query preserves mechanic words but drops brands/SEO. If only a
    # brand remains, the Russian canonical mechanic is the meaningful fallback.
    title_query = cleaned_title or mechanic_ru
    queries = [
        {"kind": "mechanic_tags", "query": tag_query.strip()},
        {"kind": "title_keywords", "query": title_query},
        {"kind": "canonical_mechanic", "query": mechanic_en},
    ]
    deduplicated: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in queries:
        key = re.sub(r"\s+", " ", item["query"]).strip().casefold()
        if key and key not in seen:
            seen.add(key)
            deduplicated.append(item)
    return deduplicated


def empty_manifest(row: dict[str, str], queries: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "format_version": FORMAT_VERSION,
        "package_name": row["package_name"],
        "candidate": {key: row[key] for key in ("name", "main_category", "anchor_tag", "tags", "company_name")},
        "fetched_at": utc_now(),
        "proxy": {"alias": PROXY_ALIAS, "timeout_seconds": TIMEOUT},
        "limits": {"lang": LANG, "country": COUNTRY, "n_hits": N_HITS, "search_pages": 1},
        "queries": queries,
        "searches": {},
        "cards": {},
        "network_calls": {"search": 0, "card": 0},
        "network_calls_total": {"search": 0, "card": 0},
    }


def load_manifest(package_dir: Path, row: dict[str, str], queries: list[dict[str, str]]) -> dict[str, Any]:
    path = package_dir / "manifest.json"
    if not path.exists():
        if package_dir.exists() and any(package_dir.iterdir()):
            raise ValueError(f"Cache directory without manifest: {package_dir}")
        return empty_manifest(row, queries)
    manifest = read_json(path)
    if manifest.get("format_version") != FORMAT_VERSION:
        raise ValueError(f"Unsupported cache format: {path}")
    if manifest.get("package_name") != row["package_name"]:
        raise ValueError(f"Cache package mismatch: {path}")
    if manifest.get("queries") != queries or manifest.get("limits", {}).get("n_hits") != N_HITS:
        raise ValueError(f"Cached queries/limits differ from current lookup: {path}")
    # Backward-compatible adoption of the first cache format. Counters for the
    # current invocation are always reset; cumulative counters remain auditable.
    previous = manifest.get("network_calls_total", manifest.get("network_calls", {"search": 0, "card": 0}))
    manifest["network_calls_total"] = {"search": int(previous.get("search", 0)), "card": int(previous.get("card", 0))}
    manifest["network_calls"] = {"search": 0, "card": 0}
    return manifest


def verified_cached_json(package_dir: Path, entry: dict[str, Any]) -> Any:
    if not entry or "file" not in entry or "sha256" not in entry:
        raise ValueError(f"Manifest entry lacks file/sha256 in {package_dir}")
    path = package_dir / entry["file"]
    if not path.is_file():
        raise ValueError(f"Cached response is missing: {path}")
    payload = path.read_bytes()
    if sha256(payload) != entry["sha256"]:
        raise ValueError(f"Cached response checksum mismatch: {path}")
    return json.loads(payload.decode("utf-8"))


def cache_response(package_dir: Path, filename: str, value: Any, status: str = "ok") -> dict[str, Any]:
    path = package_dir / filename
    payload = json_bytes(value)
    atomic_write(path, payload)
    return {"file": filename, "sha256": sha256(payload), "fetched_at": utc_now(), "status": status}


def save_manifest(package_dir: Path, manifest: dict[str, Any]) -> None:
    write_json(package_dir / "manifest.json", manifest)


def cached_search(package_dir: Path, key: str, manifest: dict[str, Any]) -> list[dict] | None:
    entry = manifest["searches"].get(key)
    if entry is None:
        return None
    value = verified_cached_json(package_dir, entry)
    if entry.get("status") != "ok":
        return value["error"]
    return value


def fetch_search(query: str, package_dir: Path, key: str, manifest: dict[str, Any]) -> list[dict]:
    manifest["network_calls"]["search"] += 1
    manifest["network_calls_total"]["search"] += 1
    result: list[dict] | dict
    try:
        result = gp.search(query, lang=LANG, country=COUNTRY, n_hits=N_HITS)
        if result is None:
            result = []
        if not isinstance(result, list):
            raise TypeError(f"search returned {type(result).__name__}, expected list")
        entry = cache_response(package_dir, f"{key}.json", result)
        entry.update({"query": query, "n_hits": N_HITS})
    except Exception as error:
        error_value = {"type": type(error).__name__, "message": str(error)}
        result = {"error": error_value}
        entry = cache_response(
            package_dir, f"{key}.json", result, status="error",
        )
        entry.update({"query": query, "n_hits": N_HITS})
    manifest["searches"][key] = entry
    manifest["fetched_at"] = utc_now()
    save_manifest(package_dir, manifest)
    return result


def card_filename(app_id: str) -> str:
    # Google Play package ids match this safe subset; quote others so arbitrary
    # search output can never escape the candidate cache directory.
    if re.fullmatch(r"[A-Za-z0-9._-]+", app_id):
        return f"cards/{app_id}.json"
    return f"cards/{app_id.encode('utf-8').hex()}.json"


def fetch_card(app_id: str, package_dir: Path, manifest: dict[str, Any], retry_failures: bool) -> dict | None:
    entry = manifest["cards"].get(app_id)
    if entry is not None and not (retry_failures and entry.get("status") == "error"):
        value = verified_cached_json(package_dir, entry)
        if entry.get("status") == "error":
            return None
        return None if value is None else value
    manifest["network_calls"]["card"] += 1
    manifest["network_calls_total"]["card"] += 1
    try:
        value = gp.card(app_id, lang=LANG, country=COUNTRY)
        entry = cache_response(
            package_dir, card_filename(app_id), value,
            status="not_found" if value is None else "ok",
        )
    except Exception as error:
        entry = cache_response(
            package_dir, card_filename(app_id),
            {"error": {"type": type(error).__name__, "message": str(error)}}, status="error",
        )
    manifest["cards"][app_id] = entry
    manifest["fetched_at"] = utc_now()
    save_manifest(package_dir, manifest)
    return None if entry["status"] != "ok" else value


def collect_candidate(row: dict[str, str], retry_failures: bool) -> tuple[list[dict], dict[str, Any]]:
    queries = build_queries(row)
    package_dir = CACHE_ROOT / row["package_name"]
    manifest = load_manifest(package_dir, row, queries)
    save_manifest(package_dir, manifest)  # Creates an explicit offline manifest even for an empty cache.
    hits: dict[str, dict[str, Any]] = {}
    search_failures = 0
    for ordinal, query_spec in enumerate(queries, start=1):
        key = f"search_{ordinal:02d}"
        entry = manifest["searches"].get(key)
        if entry is not None and not (retry_failures and entry.get("status") == "error"):
            result = cached_search(package_dir, key, manifest)
        else:
            result = fetch_search(query_spec["query"], package_dir, key, manifest)
        if not isinstance(result, list):
            search_failures += 1
            continue
        for position, search_hit in enumerate(result, start=1):
            if not isinstance(search_hit, dict):
                continue
            app_id = search_hit.get("appId")
            if not isinstance(app_id, str) or not app_id:
                continue
            hits.setdefault(app_id, {"queries": [], "first_query": ordinal, "first_position": position})
            if ordinal not in hits[app_id]["queries"]:
                hits[app_id]["queries"].append(ordinal)

    cards: list[tuple[dict, dict[str, Any]]] = []
    failures: dict[str, str] = {}
    not_found: list[str] = []
    for app_id in hits:
        raw = fetch_card(app_id, package_dir, manifest, retry_failures)
        entry = manifest["cards"].get(app_id, {})
        if entry.get("status") == "error":
            failures[app_id] = entry.get("error", {}).get("type", "unknown_error")
        elif entry.get("status") == "not_found" or raw is None:
            not_found.append(app_id)
        else:
            try:
                normalized = gp.normalize_card(raw)
                if not isinstance(normalized, dict) or not normalized.get("app_id"):
                    raise ValueError("normalize_card returned an invalid card")
                cards.append((normalized, hits[app_id]))
            except Exception as error:
                failures[app_id] = f"normalize:{type(error).__name__}"

    manifest["summary"] = {
        "query_count": len(queries), "unique_search_ids": len(hits), "cards_ok": len(cards),
        "card_errors": len(failures), "cards_not_found": len(not_found),
        "search_errors": search_failures, "failed_app_ids": failures,
        "not_found_app_ids": not_found,
        "network_calls_this_invocation": manifest["network_calls"],
    }
    manifest["caveats"] = CAVEATS
    manifest["finished_at"] = utc_now()
    save_manifest(package_dir, manifest)
    return cards, manifest


def number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def median(values: list[float]) -> float | None:
    return percentile(values, 0.5)


def bool_stats(values: list[Any]) -> tuple[float | None, int]:
    known = [value for value in values if isinstance(value, bool)]
    return (sum(known) / len(known) if known else None), len(known)


def developer_key(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).strip()


def aggregate(row: dict[str, str], cards: list[tuple[dict, dict[str, Any]]], manifest: dict[str, Any]) -> dict[str, Any]:
    normalized = [card for card, _ in cards]
    installs = [value for card in normalized if (value := number(card.get("installs_min"))) is not None]
    scores = [value for card in normalized if (value := number(card.get("score"))) is not None]
    ratings = [value for card in normalized if (value := number(card.get("ratings"))) is not None]
    ad_share, ad_n = bool_stats([card.get("ad_supported") for card in normalized])
    iap_share, iap_n = bool_stats([card.get("offers_iap") for card in normalized])
    free_share, free_n = bool_stats([card.get("free") for card in normalized])
    ratings_distribution: dict[str, int] = {}
    for card in normalized:
        label = str(card.get("content_rating") or "unknown")
        ratings_distribution[label] = ratings_distribution.get(label, 0) + 1
    candidate_developer = developer_key(row.get("company_name"))
    same_developer = [
        card["app_id"] for card in normalized
        if candidate_developer and developer_key(card.get("developer")) == candidate_developer
    ]
    queries = manifest["queries"]
    return {
        "package_name": row["package_name"],
        "candidate_name": row["name"],
        "company_name": row.get("company_name", ""),
        "anchor_tag": row["anchor_tag"],
        "queries_json": json.dumps(queries, ensure_ascii=False, sort_keys=True),
        "limits_json": json.dumps(manifest["limits"], ensure_ascii=False, sort_keys=True),
        "unique_search_ids": manifest["summary"]["unique_search_ids"],
        "unique_similar_games": len(cards),
        "card_failures": manifest["summary"]["card_errors"],
        "cards_not_found": manifest["summary"]["cards_not_found"],
        "search_failures": manifest["summary"]["search_errors"],
        "failed_app_ids_json": json.dumps(manifest["summary"]["failed_app_ids"], ensure_ascii=False, sort_keys=True),
        "min_installs_n": len(installs),
        "median_min_installs": median(installs),
        "p90_min_installs": percentile(installs, 0.9),
        "max_min_installs": max(installs) if installs else None,
        "share_min_installs_ge_1m": (sum(value >= 1_000_000 for value in installs) / len(installs)) if installs else None,
        "share_min_installs_ge_100k": (sum(value >= 100_000 for value in installs) / len(installs)) if installs else None,
        "score_n": len(scores), "median_score": median(scores),
        "ratings_n": len(ratings), "median_ratings": median(ratings),
        "ad_supported_n": ad_n, "share_ad_supported": ad_share,
        "offers_iap_n": iap_n, "share_offers_iap": iap_share,
        "free_n": free_n, "share_free": free_share,
        "content_rating_distribution_json": json.dumps(ratings_distribution, ensure_ascii=False, sort_keys=True),
        "same_developer_hits": len(same_developer),
        "same_developer_app_ids_json": json.dumps(same_developer, ensure_ascii=False),
        "search_network_calls": manifest["network_calls"]["search"],
        "card_network_calls": manifest["network_calls"]["card"],
        "search_network_calls_total": manifest["network_calls_total"]["search"],
        "card_network_calls_total": manifest["network_calls_total"]["card"],
        "fetched_at": manifest.get("finished_at", ""),
    }


def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str] | None = None) -> None:
    fields = list(rows[0]) if rows else fieldnames
    if not fields:
        raise ValueError(f"No rows or fieldnames to write: {path}")
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    atomic_write(path, buffer.getvalue().encode("utf-8"))


def hit_rows(row: dict[str, str], cards: list[tuple[dict, dict[str, Any]]], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for card, provenance in cards:
        entry = manifest["cards"][card["app_id"]]
        rows.append({
            "package_name": row["package_name"], "candidate_name": row["name"],
            "anchor_tag": row["anchor_tag"], "app_id": card["app_id"],
            "title": card.get("title"), "developer": card.get("developer"),
            "developer_id": card.get("developer_id"), "genre": card.get("genre"),
            "genre_id": card.get("genre_id"), "score": card.get("score"),
            "ratings": card.get("ratings"), "reviews": card.get("reviews"),
            "installs_text": card.get("installs_text"), "min_installs": card.get("installs_min"),
            "price": card.get("price"), "free": card.get("free"),
            "offers_iap": card.get("offers_iap"), "ad_supported": card.get("ad_supported"),
            "content_rating": card.get("content_rating"),
            "released_raw": card.get("released_raw"), "updated_ts": card.get("updated_ts"),
            "version": card.get("version"), "summary": card.get("summary"),
            "url": card.get("url"), "query_ordinals": ";".join(map(str, provenance["queries"])),
            "first_query_ordinal": provenance["first_query"],
            "first_search_position": provenance["first_position"],
            "card_cache_file": f"data/gp/{row['package_name']}/{entry['file']}",
            "card_sha256": entry["sha256"],
        })
    return rows


def print_caveats() -> None:
    print("\nCaveats:")
    for caveat in CAVEATS:
        print(f"- {caveat}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retry-failures", action="store_true", help="explicitly retry cached failed searches/cards")
    args = parser.parse_args(argv)
    gp.configure(proxy="http://192.168.68.100:8889", timeout=30)
    rows = load_candidates()
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    summary_rows: list[dict[str, Any]] = []
    all_hits: list[dict[str, Any]] = []
    query_rows: list[dict[str, Any]] = []
    run_manifests: dict[str, Any] = {}
    run_started_at = utc_now()
    for index, row in enumerate(rows, start=1):
        print(f"[{index}/{len(rows)}] {row['package_name']}", flush=True)
        cards, manifest = collect_candidate(row, retry_failures=args.retry_failures)
        summary_rows.append(aggregate(row, cards, manifest))
        all_hits.extend(hit_rows(row, cards, manifest))
        for ordinal, query in enumerate(manifest["queries"], start=1):
            query_rows.append({
                "package_name": row["package_name"], "query_ordinal": ordinal,
                "query_kind": query["kind"], "query": query["query"],
                "lang": LANG, "country": COUNTRY, "n_hits": N_HITS, "search_pages": 1,
                "proxy_alias": PROXY_ALIAS, "timeout_seconds": TIMEOUT,
            })
        run_manifests[row["package_name"]] = manifest
        stats = manifest["summary"]
        print(
            f"  {stats['cards_ok']} cards, {stats['card_errors']} card errors, "
            f"{stats['cards_not_found']} not found; network calls this invocation: "
            f"{manifest['network_calls']['search']} search + {manifest['network_calls']['card']} card",
            flush=True,
        )

    summary_path = OUT / "gp_summary.csv"
    hits_path = OUT / "gp_hits.csv"
    queries_path = OUT / "gp_queries.csv"
    write_csv(summary_path, summary_rows)
    write_csv(hits_path, all_hits, fieldnames=HIT_FIELDS)
    write_csv(queries_path, query_rows)
    caveats_path = OUT / "gp_caveats.md"
    caveat_text = "# Google Play analog lookup: caveats\n\n" + "\n".join(f"- {item}" for item in CAVEATS) + "\n"
    atomic_write(caveats_path, caveat_text.encode("utf-8"))
    top_manifest = {
        "format_version": FORMAT_VERSION, "started_at": run_started_at,
        "finished_at": utc_now(), "proxy_alias": PROXY_ALIAS, "timeout_seconds": TIMEOUT,
        "candidates_file": "out/candidates.csv", "candidate_count": len(rows),
        "files": {}, "candidates": {},
    }
    for path, row_count in ((summary_path, len(summary_rows)), (hits_path, len(all_hits)), (queries_path, len(query_rows)), (caveats_path, None)):
        payload = path.read_bytes()
        top_manifest["files"][f"out/{path.name}"] = {"sha256": sha256(payload), "bytes": len(payload), "rows": row_count}
    for package, manifest in run_manifests.items():
        top_manifest["candidates"][package] = {
            "manifest": f"{package}/manifest.json", **manifest["summary"],
            "network_calls": manifest["network_calls"],
            "network_calls_total": manifest["network_calls_total"],
        }
    write_json(CACHE_ROOT / "manifest.json", top_manifest)
    print_caveats()
    print(
        f"\nWrote {len(summary_rows)} candidate summaries and {len(all_hits)} unique hit rows.\n"
        f"Network calls this invocation: {sum(r['search_network_calls'] for r in summary_rows)} search + "
        f"{sum(r['card_network_calls'] for r in summary_rows)} card.\n"
        f"Card errors: {sum(r['card_failures'] for r in summary_rows)}; "
        f"not found: {sum(r['cards_not_found'] for r in summary_rows)}; "
        f"search errors: {sum(r['search_failures'] for r in summary_rows)}.\n"
        f"Outputs: {summary_path}, {hits_path}, {queries_path}, {caveats_path}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
