"""Ручное исследование для калибровки: альтернативные запросы к RuStore без записи в БД.

Нужно там, где автоматическая проверка сказала «не найдено»: человек ищет ту же игру
под другим названием, у другого пакета или у другого издателя. Результат — материал
для эталона, а не запись в таблицы гэпа.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rustore_catalog import db
from rustore_catalog.gap import exact
from rustore_catalog.gap.rustore import RuStoreClient

HERE = Path(__file__).resolve().parent
CARD_SIMILARITY = 0.5


def gp_card(conn, app_id: str) -> dict:
    row = conn.execute(
        """SELECT o.normalized FROM gap_observations o
           WHERE o.store = 'google_play' AND o.external_id = %(app)s
             AND o.provenance->>'adapter' = 'rustore_catalog.gap.gp.card'
           ORDER BY o.id DESC LIMIT 1""",
        {"app": app_id},
    ).fetchone()
    return (row or {}).get("normalized") or {}


def local_cards(conn, packages: list[str]) -> dict[str, dict]:
    if not packages:
        return {}
    rows = conn.execute(
        """SELECT package_name, name, company_name, main_category,
                  COALESCE(jsonb_typeof(raw->'aggregatorInfo') = 'object', false) AS is_aggregator,
                  raw->'aggregatorInfo'->>'source' AS aggregator_source
           FROM games WHERE package_name = ANY(%(pkgs)s)""",
        {"pkgs": packages},
    ).fetchall()
    return {r["package_name"]: dict(r) for r in rows}


def queries_for(card: dict, extra: list[str]) -> list[str]:
    title = (card.get("title") or "").strip()
    developer = (card.get("developer") or "").strip()
    base = exact._SUBTITLE_RE.split(title)[0].strip() if title else ""
    queries = [q for q in [title, base, developer, *extra] if q and len(q) >= 3]
    seen, unique = set(), []
    for query in queries:
        key = exact.normalize_name(query)
        if key and key not in seen:
            seen.add(key)
            unique.append(query)
    return unique


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("app_id")
    ap.add_argument("--query", action="append", default=[], help="дополнительный запрос")
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    conn = db.connect()
    rs = RuStoreClient()
    try:
        card = gp_card(conn, args.app_id)
        if not card:
            print(json.dumps({"error": f"карточки Google Play для {args.app_id} нет"}, ensure_ascii=False))
            return 1
        found: dict[str, dict] = {}
        for query in queries_for(card, args.query):
            for hit in rs.search(query, max_pages=args.pages):
                entry = found.setdefault(hit["package_name"], {**hit, "queries": []})
                entry["queries"].append(query)
        packages = list(found)
        local = local_cards(conn, packages)
        for package, entry in found.items():
            entry["name_similarity"] = exact.name_similarity(card.get("title"), entry.get("app_name"))
            entry["developer_similarity"] = exact.developer_similarity(card.get("developer"), entry.get("company_name"))
            entry["local"] = local.get(package)
            if entry["name_similarity"] >= CARD_SIMILARITY:
                detail = rs.card(package)
                if detail:
                    entry["card"] = {k: detail.get(k) for k in
                                     ("packageName", "appName", "companyName", "categories", "shortDescription",
                                      "description", "aggregatorInfo", "unavailableLocation", "roundedDownloadsText")}
        payload = {"gp": {k: card.get(k) for k in ("app_id", "title", "developer", "genre", "installs_text", "summary")},
                   "queries": queries_for(card, args.query), "hits": sorted(found.values(),
                   key=lambda e: -e["name_similarity"])}
    finally:
        rs.close()
        conn.close()
    path = Path(args.out) if args.out else HERE / f"research-{args.app_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"app_id": args.app_id, "queries": payload["queries"], "hits": len(payload["hits"]),
                      "out": str(path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
