"""Калибровка этапа 5: систематическая выборка кандидатов, прогон точной проверки, сборка пар.

Пары — это (кандидат Google Play, карточка RuStore) с доказательствами и местом для
эталона. Эталон ставит человек: скрипт только собирает то, что реально сделал пайплайн.

Запись идёт только в ту БД, на которую указывает `DATABASE_URL`. Команда `match` без
`--apply` ничего не запрашивает и не пишет.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rustore_catalog import db
from rustore_catalog.gap import exact
from rustore_catalog.gap.rustore import RuStoreClient

HERE = Path(__file__).resolve().parent
NEAR_MISS_MIN = 0.4
NEAR_MISS_PER_CANDIDATE = 2


def _dump(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def candidates_with_cards(conn, run_id: int) -> list[dict]:
    return conn.execute(
        """SELECT c.id, c.gp_app_id, o.normalized AS gp_card
           FROM gap_candidates c JOIN gap_observations o ON o.id = c.observation_id
           WHERE c.run_id = %(run)s ORDER BY c.id""",
        {"run": run_id},
    ).fetchall()


def systematic_sample(rows: list[dict], size: int) -> list[dict]:
    """Равномерный шаг по порядку источника: без ручного отбора «интересных» кандидатов."""
    if size >= len(rows):
        return rows
    step = len(rows) / size
    return [rows[int(i * step)] for i in range(size)]


def cmd_sample(args) -> int:
    conn = db.connect()
    try:
        rows = candidates_with_cards(conn, args.run_id)
        picked = systematic_sample(rows, args.size)
        _dump(HERE / f"sample-run{args.run_id}.json",
              {"run_id": args.run_id, "with_cards": len(rows), "size": len(picked),
               "app_ids": [r["gp_app_id"] for r in picked]})
        print(json.dumps({"run_id": args.run_id, "with_cards": len(rows), "picked": len(picked)},
                         ensure_ascii=False))
        return 0
    finally:
        conn.close()


def cmd_match(args) -> int:
    ids = json.loads(Path(args.ids).read_text(encoding="utf-8"))["app_ids"]
    if not args.apply:
        print(json.dumps({"run_id": args.run_id, "candidates": len(ids),
                          "note": "без --apply запросы к магазинам не выполняются"}, ensure_ascii=False))
        return 0
    conn = db.connect()
    rs = RuStoreClient()
    try:
        matcher = exact.ExactMatcher(conn, args.run_id, rs_client=rs)
        results = []
        for app_id in ids:
            journal = matcher.match(app_id)
            results.append({"gp_app_id": app_id, "absence_state": journal.get("absence_state"),
                            "accepted": len(journal.get("accepted", [])),
                            "rejected": len(journal.get("rejected", [])),
                            "unknowns": journal.get("unknowns", [])})
    finally:
        rs.close()
        conn.close()
    print(json.dumps({"run_id": args.run_id, "checked": len(results), "results": results},
                     ensure_ascii=False, indent=2, default=str))
    return 0


def _local_cards(conn, packages: list[str]) -> dict[str, dict]:
    if not packages:
        return {}
    rows = conn.execute(
        """SELECT package_name, name, company_name, main_category, downloads_text,
                  COALESCE(jsonb_typeof(raw->'aggregatorInfo') = 'object', false) AS is_aggregator,
                  raw->'aggregatorInfo'->>'source' AS aggregator_source
           FROM games WHERE package_name = ANY(%(pkgs)s)""",
        {"pkgs": packages},
    ).fetchall()
    return {r["package_name"]: dict(r) for r in rows}


def _gp_side(gp_card: dict) -> dict:
    return {key: gp_card.get(key) for key in
            ("app_id", "title", "developer", "developer_id", "genre", "installs_text", "score",
             "ratings", "summary", "content_rating", "url")}


CONF_RANK = {"high": 3, "medium": 2, "low": 1}
RELATION_RANK = {"same_package": 2, "possible_match": 1}


def _merge_proposal(existing: dict, item: dict, link: dict) -> None:
    """Один пакет может прийти и из проверки по пакету, и из поиска: это одна пара."""
    pipeline = existing["pipeline"]
    pipeline["checks"].append({"check": item.get("check"), "query": item.get("query")})
    if RELATION_RANK.get(item.get("relation"), 0) > RELATION_RANK.get(pipeline.get("relation"), 0):
        pipeline["relation"] = item.get("relation")
    if CONF_RANK.get(link.get("confidence"), 0) > CONF_RANK.get(pipeline.get("confidence"), 0):
        pipeline["confidence"] = link.get("confidence")
    if link.get("effective_state"):
        pipeline["effective_state"] = link.get("effective_state")


def build_pairs(conn, run_id: int, app_ids: list[str]) -> list[dict]:
    pairs: dict[str, dict] = {}
    for app_id in app_ids:
        candidate = conn.execute(
            """SELECT c.gp_app_id, o.normalized AS gp_card FROM gap_candidates c
               JOIN gap_observations o ON o.id = c.observation_id
               WHERE c.run_id = %(run)s AND c.gp_app_id = %(app)s""",
            {"run": run_id, "app": app_id},
        ).fetchone()
        if candidate is None:
            continue
        gp = _gp_side(candidate["gp_card"] or {})
        journal = conn.execute(
            "SELECT result FROM gap_tasks WHERE run_id = %(run)s AND kind = 'compute' AND key = %(key)s",
            {"run": run_id, "key": f"match:{app_id}"},
        ).fetchone()
        result = (journal or {}).get("result") or {}
        links = {
            r["rustore_package"]: dict(r)
            for r in conn.execute(
                "SELECT * FROM v_gap_links WHERE run_id = %(run)s AND gp_app_id = %(app)s",
                {"run": run_id, "app": app_id},
            ).fetchall()
        }
        packages = [a["package_name"] for a in result.get("accepted", [])]
        near = sorted(
            (r for r in result.get("rejected", []) if (r.get("name_similarity") or 0) >= NEAR_MISS_MIN),
            key=lambda r: -(r.get("name_similarity") or 0),
        )[:NEAR_MISS_PER_CANDIDATE]
        packages += [r["package_name"] for r in near]
        local = _local_cards(conn, packages)

        for item in result.get("accepted", []):
            link = links.get(item["package_name"], {})
            pair_id = f"r{run_id}:{app_id}:{item['package_name']}"
            if pair_id in pairs:
                _merge_proposal(pairs[pair_id], item, link)
                continue
            pairs[pair_id] = {
                "pair_id": pair_id,
                "run_id": run_id, "origin": "auto_proposal",
                "gp": gp,
                "rs": {"package_name": item["package_name"], "app_name": item.get("rs_name"),
                       "company_name": item.get("rs_company"),
                       "aggregator_source": item.get("aggregator_source"),
                       "unavailable_location": item.get("unavailable_location"),
                       "card_verified": item.get("card_verified"),
                       "in_local_catalog": item["package_name"] in local,
                       "local": local.get(item["package_name"])},
                "pipeline": {"relation": item.get("relation"), "confidence": link.get("confidence"),
                             "effective_state": link.get("effective_state"),
                             "checks": [{"check": item.get("check"), "query": item.get("query")}],
                             "name_similarity": item.get("name_similarity"),
                             "developer_similarity": item.get("developer_similarity")},
                "absence_state": result.get("absence_state"),
                "unknowns": result.get("unknowns", []),
            }
        for item in near:
            pair_id = f"r{run_id}:{app_id}:{item['package_name']}"
            if pair_id in pairs:
                continue
            pairs[pair_id] = {
                "pair_id": pair_id,
                "run_id": run_id, "origin": "auto_rejected",
                "gp": gp,
                "rs": {"package_name": item["package_name"], "app_name": item.get("app_name"),
                       "company_name": item.get("company_name"), "search_page": item.get("search_page"),
                       "search_position": item.get("search_position"),
                       "in_local_catalog": item["package_name"] in local,
                       "local": local.get(item["package_name"])},
                "pipeline": {"relation": None, "reason": item.get("reason"),
                             "name_similarity": item.get("name_similarity"),
                             "developer_similarity": item.get("developer_similarity")},
                "absence_state": result.get("absence_state"),
                "unknowns": result.get("unknowns", []),
            }
    return list(pairs.values())


def cmd_pairs(args) -> int:
    ids = json.loads(Path(args.ids).read_text(encoding="utf-8"))["app_ids"]
    conn = db.connect()
    try:
        pairs = build_pairs(conn, args.run_id, ids)
    finally:
        conn.close()
    _dump(HERE / f"pairs-run{args.run_id}.json", {"run_id": args.run_id, "pairs": pairs})
    origins: dict[str, int] = {}
    for pair in pairs:
        origins[pair["origin"]] = origins.get(pair["origin"], 0) + 1
    print(json.dumps({"run_id": args.run_id, "pairs": len(pairs), "by_origin": origins}, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample", help="систематическая выборка кандидатов с карточками")
    s.add_argument("run_id", type=int)
    s.add_argument("--size", type=int, default=25)
    s.set_defaults(func=cmd_sample)
    m = sub.add_parser("match", help="прогон точной проверки по списку app_id")
    m.add_argument("run_id", type=int)
    m.add_argument("--ids", required=True)
    m.add_argument("--apply", action="store_true")
    m.set_defaults(func=cmd_match)
    p = sub.add_parser("pairs", help="собрать пары с доказательствами")
    p.add_argument("run_id", type=int)
    p.add_argument("--ids", required=True)
    p.set_defaults(func=cmd_pairs)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
