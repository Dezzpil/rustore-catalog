"""Команды модуля гэпа.

Без `--apply` команда только печатает план: ни запросов к магазинам, ни записи в БД.
Миграцию модуля эта команда не применяет — это делает владелец, поэтому отсутствие схемы
объясняется сообщением, а не падением.
"""

from __future__ import annotations

import json
from pathlib import Path

from psycopg.errors import UndefinedTable

from .. import db
from . import collect, exact, store
from .rustore import RuStoreClient

NO_SCHEMA = "схема гэпа не применена: выполните `python -m rustore_catalog migrate`"


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _genres(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [x.strip() for x in raw.split(",") if x.strip()]


def _match_plan(conn, run_id: int) -> dict:
    run = conn.execute("SELECT * FROM gap_runs WHERE id = %(id)s", {"id": run_id}).fetchone()
    if run is None:
        raise ValueError(f"запуск гэпа {run_id} не найден")
    stats = conn.execute(
        """SELECT count(*) AS total,
                  count(*) FILTER (WHERE c.observation_id IS NOT NULL) AS with_gp_card,
                  count(*) FILTER (WHERE t.status = 'done') AS checked,
                  count(*) FILTER (WHERE t.status = 'failed') AS failed
           FROM gap_candidates c
           LEFT JOIN gap_tasks t
                  ON t.run_id = c.run_id AND t.kind = 'compute' AND t.key = 'match:' || c.gp_app_id
           WHERE c.run_id = %(run)s""",
        {"run": run_id},
    ).fetchone()
    return {
        "run_id": run_id,
        "candidates": stats["total"],
        "with_gp_card": stats["with_gp_card"],
        "already_checked": stats["checked"],
        "failed_checks": stats["failed"],
        "budget": run["budget"] or {},
        "order": "локальная БД → публичная карточка по пакету → поиск по названию и разработчику",
    }


def _match(conn, run_id: int, *, app_id: str | None, limit: int | None, force: bool,
           stale_sec: int) -> dict:
    store.release_stale_tasks(conn, stale_sec)
    conn.commit()
    rows = conn.execute(
        "SELECT gp_app_id FROM gap_candidates WHERE run_id = %(run)s ORDER BY id", {"run": run_id}
    ).fetchall()
    ids = [r["gp_app_id"] for r in rows]
    if app_id:
        ids = [i for i in ids if i == app_id]
    if limit:
        ids = ids[:limit]
    rs = RuStoreClient()
    try:
        matcher = exact.ExactMatcher(conn, run_id, rs_client=rs)
        results = []
        for gp_app_id in ids:
            journal = matcher.match(gp_app_id, force=force)
            results.append({
                "gp_app_id": gp_app_id,
                "absence_state": journal.get("absence_state"),
                "accepted": len(journal.get("accepted", [])),
                "rejected": len(journal.get("rejected", [])),
            })
    finally:
        rs.close()
    return {"run_id": run_id, "checked": len(results), "results": results}


def _stage_three(args) -> int:
    from . import analogs, review

    conn = db.connect()
    try:
        if args.gap_cmd == "report":
            row = conn.execute(
                "SELECT status, result FROM gap_tasks WHERE run_id = %s AND key = %s",
                (args.run_id, f"analogs:{args.app_id}"),
            ).fetchone()
            if row is None:
                raise ValueError("проверка аналогов ещё не выполнялась")
            _print({"status": row["status"], "report": row["result"]})
            return 0
        if args.gap_cmd == "review":
            path = Path(args.file)
            if path.stat().st_size > 256_000:
                raise ValueError("файл разметки больше 256 КБ")
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not args.apply:
                _print(review.validate_review(conn, args.run_id, payload))
                print("без --apply решение не записывается")
                return 0
            lock = f"gap-analogs:{args.run_id}"
            if not conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(current_schema() || ':' || %s, 0)) AS locked", (lock,)).fetchone()["locked"]:
                raise ValueError("проверка аналогов этого запуска уже выполняется")
            decision = review.apply_review(conn, args.run_id, payload)
            conn.commit()
            _print({"decision_id": decision["id"], "next": "gap analogs: пересчитать объяснение с новым решением"})
            return 0
        if args.limit is not None and args.limit < 1:
            raise ValueError("limit должен быть положительным")
        options = {name: getattr(args, name) for name in analogs.ResearchRules.model_fields
                   if name != "categories" and getattr(args, name) is not None}
        if args.categories is not None:
            options["categories"] = _genres(args.categories) or []
        previous = analogs.study_plan(conn, args.run_id, taxonomy_version=args.taxonomy_version)
        rules = {**previous["rules"], **options}
        plan = analogs.study_plan(conn, args.run_id, taxonomy_version=args.taxonomy_version, rules=rules)
        rows = conn.execute(
            """SELECT gp_app_id FROM gap_candidates WHERE run_id = %(run)s
               AND (%(app)s::text IS NULL OR gp_app_id = %(app)s) ORDER BY id LIMIT %(limit)s""",
            {"run": args.run_id, "app": args.app_id, "limit": args.limit},
        ).fetchall()
        if args.app_id and not rows:
            raise ValueError("кандидата нет в запуске")
        if not args.apply:
            _print({"run_id": args.run_id, "candidates": len(rows), **plan})
            print("без --apply запросы к магазинам не выполняются и в БД ничего не пишется")
            return 0
        matcher = analogs.AnalogMatcher(conn, args.run_id, taxonomy_version=args.taxonomy_version, rules=rules)
        try:
            for row in rows:
                result = matcher.match(row["gp_app_id"], force=args.force)
                _print({"gp_app_id": row["gp_app_id"], "gap_flags": result["gap_flags"],
                        "supply": result["supply"], "unknowns": result["unknowns"]})
        finally:
            matcher.close()
        return 0
    except UndefinedTable:
        conn.rollback()
        print(NO_SCHEMA)
        return 1
    except (ValueError, OSError) as exc:
        conn.rollback()
        print(str(exc))
        return 1
    finally:
        conn.close()


def main(args) -> int:
    if args.gap_cmd == "work":
        if args.run_id is not None and args.run_id < 1:
            print("run-id должен быть положительным")
            return 1
        if not args.apply:
            _print({"run_id": args.run_id, "plan": "обработать ожидающие UI-задачи и восстановить прерванные",
                    "note": "один worker на запуск; отмена проверяется между кандидатами"})
            print("без --apply нет подключения к БД, записи и запросов к магазинам")
            return 0
        from . import jobs

        conn = db.connect()
        try:
            _print(jobs.work(conn, args.run_id))
            return 0
        except UndefinedTable:
            conn.rollback()
            print(NO_SCHEMA)
            return 1
        except ValueError as exc:
            conn.rollback()
            print(str(exc))
            return 1
        finally:
            conn.close()

    if args.gap_cmd in ("analogs", "review", "report"):
        return _stage_three(args)

    if args.gap_cmd == "collect":
        genres = _genres(args.genres)
        planned = collect.plan(genres=genres, hubs=not args.no_hubs, card_budget=args.card_budget)
        if not args.apply:
            _print(planned)
            print("без --apply запросы к магазинам не выполняются и в БД ничего не пишется")
            return 0
        conn = db.connect()
        try:
            try:
                run = store.create_run(
                    conn,
                    scope={"genres": genres, "hubs": not args.no_hubs},
                    sources={"google_play": "google-play-scraper"},
                    budget={
                        "cards": args.card_budget,
                        "search_pages": args.search_pages,
                        "queries_per_candidate": args.queries,
                        "rs_cards": args.rs_card_budget,
                    },
                    rule_versions={"discover": "1", "card": "1", "exact": exact.ALGORITHM_VERSION},
                )
                conn.commit()
            except UndefinedTable:
                print(NO_SCHEMA)
                return 1
            summary = collect.Collector(conn, run["id"], card_budget=args.card_budget).collect()
        finally:
            conn.close()
        _print(summary)
        return 0

    if args.gap_cmd == "resume":
        if not args.apply:
            _print({"run_id": args.run_id, "plan": "продолжить незавершённые задачи запуска"})
            print("без --apply запросы к магазинам не выполняются и в БД ничего не пишется")
            return 0
        conn = db.connect()
        try:
            try:
                run = conn.execute("SELECT * FROM gap_runs WHERE id = %(id)s", {"id": args.run_id}).fetchone()
            except UndefinedTable:
                print(NO_SCHEMA)
                return 1
            if run is None:
                print(f"запуск гэпа {args.run_id} не найден")
                return 1
            summary = collect.Collector(conn, run["id"]).collect(release_stale_sec=args.stale_sec)
        finally:
            conn.close()
        _print(summary)
        return 0

    if args.gap_cmd == "match":
        conn = db.connect()
        try:
            try:
                plan = _match_plan(conn, args.run_id)
            except UndefinedTable:
                print(NO_SCHEMA)
                return 1
            except ValueError as exc:
                print(exc)
                return 1
            if not args.apply:
                _print(plan)
                print("без --apply запросы к магазинам не выполняются и в БД ничего не пишется")
                return 0
            summary = _match(conn, args.run_id, app_id=args.app_id, limit=args.limit,
                             force=args.force, stale_sec=args.stale_sec)
        finally:
            conn.close()
        _print(summary)
        return 0

    return 1
