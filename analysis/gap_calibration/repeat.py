"""Повторяемость калибровки: пересчёт связей по сохранённым наблюдениям, без сети.

Проверяет то, что обещано планом: завершённый отчёт воспроизводим по тем же наблюдениям и
версиям правил, повторный пересчёт не создаёт новых наблюдений и не меняет даты, а решения
человека переживают пересчёт. Клиент RuStore не передаётся намеренно: если пересчёт попросит
сеть, он упадёт, и это будет видно.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rustore_catalog import db
from rustore_catalog.gap import exact

HERE = Path(__file__).resolve().parent


def snapshot(conn, run_id: int, app_ids: list[str]) -> dict:
    links = conn.execute(
        """SELECT gp_app_id, rustore_package, relation, confidence, algorithm_version, observation_id,
                  needs_recheck, evidence_hash, created_at, updated_at
           FROM gap_links WHERE run_id = %(run)s AND gp_app_id = ANY(%(ids)s)
           ORDER BY gp_app_id, rustore_package""",
        {"run": run_id, "ids": app_ids},
    ).fetchall()
    states = conn.execute(
        """SELECT gp_app_id, rustore_package, effective_state FROM v_gap_links
           WHERE run_id = %(run)s AND gp_app_id = ANY(%(ids)s) ORDER BY gp_app_id, rustore_package""",
        {"run": run_id, "ids": app_ids},
    ).fetchall()
    journals = conn.execute(
        """SELECT key, result FROM gap_tasks WHERE run_id = %(run)s AND kind = 'compute'
             AND key = ANY(%(keys)s) ORDER BY key""",
        {"run": run_id, "keys": [f"match:{a}" for a in app_ids]},
    ).fetchall()
    observations = conn.execute(
        """SELECT count(*) AS total, max(fetched_at) AS last FROM gap_observations
           WHERE task_id IN (SELECT id FROM gap_tasks WHERE run_id = %(run)s)""",
        {"run": run_id},
    ).fetchone()
    candidates = conn.execute(
        """SELECT gp_app_id, absence_state, updated_at FROM gap_candidates
           WHERE run_id = %(run)s AND gp_app_id = ANY(%(ids)s) ORDER BY gp_app_id""",
        {"run": run_id, "ids": app_ids},
    ).fetchall()
    decisions = conn.execute(
        """SELECT count(*) AS total FROM gap_decisions
           WHERE subject_key = ANY(%(ids)s) OR subject_key LIKE ANY(%(prefixes)s)""",
        {"ids": app_ids, "prefixes": [f"{a}|%" for a in app_ids]},
    ).fetchone()
    return {
        "links": [dict(r) for r in links],
        "states": [dict(r) for r in states],
        "journals": {r["key"]: r["result"] for r in journals},
        "observations": dict(observations),
        "candidates": [dict(r) for r in candidates],
        "decisions": decisions["total"],
    }


def strip_volatile(journal: dict) -> dict:
    return {k: v for k, v in (journal or {}).items() if k != "checked_at"}


def diff(before: dict, after: dict) -> dict:
    def rows(items, *keys):
        return sorted(tuple(str(i.get(k)) for k in keys) for i in items)

    link_keys = ("gp_app_id", "rustore_package", "relation", "confidence", "algorithm_version",
                 "observation_id", "needs_recheck", "evidence_hash", "created_at")
    return {
        "links_changed": rows(before["links"], *link_keys) != rows(after["links"], *link_keys),
        "states_changed": rows(before["states"], "gp_app_id", "rustore_package", "effective_state")
                          != rows(after["states"], "gp_app_id", "rustore_package", "effective_state"),
        "link_rows": [len(before["links"]), len(after["links"])],
        "link_updated_at_moved": sum(1 for b, a in zip(before["links"], after["links"])
                                     if b["updated_at"] != a["updated_at"]),
        "journals_changed": [k for k in before["journals"]
                             if strip_volatile(before["journals"][k]) != strip_volatile(after["journals"].get(k))],
        "observations": [before["observations"], after["observations"]],
        "observations_same": before["observations"] == after["observations"],
        "absence_states_changed": rows(before["candidates"], "gp_app_id", "absence_state")
                                  != rows(after["candidates"], "gp_app_id", "absence_state"),
        "decisions": [before["decisions"], after["decisions"]],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run_id", type=int)
    ap.add_argument("--ids", required=True)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    app_ids = json.loads(Path(args.ids).read_text(encoding="utf-8"))["app_ids"]
    conn = db.connect()
    try:
        before = snapshot(conn, args.run_id, app_ids)
        matcher = exact.ExactMatcher(conn, args.run_id)
        for app_id in app_ids:
            matcher.match(app_id, force=True)
        after = snapshot(conn, args.run_id, app_ids)
    finally:
        conn.close()

    report = {"run_id": args.run_id, "candidates": len(app_ids), "network": "клиент RuStore не передан",
              **diff(before, after)}
    path = Path(args.out) if args.out else HERE / f"repeat-run{args.run_id}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
