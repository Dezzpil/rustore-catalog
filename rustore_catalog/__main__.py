import argparse
import json
import logging
from datetime import datetime

from psycopg.errors import UndefinedTable

from . import crawler, db
from .analysis import queue


def _iso_datetime(raw: str) -> datetime:
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"не время в формате ISO: {raw}") from None


def main():
    ap = argparse.ArgumentParser(prog="python -m rustore_catalog", description="RuStore games catalog")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="создать/обновить схему БД")
    c = sub.add_parser("crawl", help="новый обход каталога")
    c.add_argument("--max-pages", type=int, default=None, help="страниц на жанр (36 игр), 0 = все; по умолчанию CRAWL_MAX_PAGES")
    c.add_argument("--categories", default=None, help="жанры через запятую, например puzzle,casual")
    r = sub.add_parser("resume", help="продолжить незавершённый обход")
    r.add_argument("run_id", type=int, nargs="?")
    sub.add_parser("reparse", help="пересчитать поля из сохранённых raw без запросов к RuStore")
    s = sub.add_parser("status", help="прогресс обходов")
    s.add_argument("run_id", type=int, nargs="?")
    sv = sub.add_parser("serve", help="API и веб-интерфейс")
    sv.add_argument("--host", default="127.0.0.1", help="API теперь меняет очередь разбора, поэтому по умолчанию только localhost")
    sv.add_argument("--port", type=int, default=8000)
    e = sub.add_parser("enqueue", help="поставить игру в очередь разбора")
    e.add_argument("package_name")
    e.add_argument("--mode", default="scan", choices=["scan", "deep_dive"])
    e.add_argument("--priority", type=int, default=0)
    e.add_argument("--earliest-at", type=_iso_datetime, default=None, help="не брать задачу раньше этого момента")
    j = sub.add_parser("jobs", help="очередь разбора")
    j.add_argument("--status", default=None)
    j.add_argument("--mode", default=None, choices=["scan", "deep_dive"])
    j.add_argument("--limit", type=int, default=50)
    cn = sub.add_parser("cancel", help="отменить задачу разбора")
    cn.add_argument("job_id", type=int)
    rc = sub.add_parser(
        "analysis-recompute",
        help="пересчитать колонки результатов из сохранённого raw; без --apply — только план",
    )
    rc.add_argument("--apply", action="store_true", help="записать пересчитанные колонки в БД")
    w = sub.add_parser("worker", help="воркер разбора: устройство и qodercli, только на хосте")
    w.add_argument("--driver", default=None, choices=["adb", "fake"], help="по умолчанию ANALYSIS_DEVICE_DRIVER")
    w.add_argument("--max-parallel", type=int, default=None, help="слотов; по умолчанию ANALYSIS_MAX_PARALLEL")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.cmd == "migrate":
        print("applied:", db.migrate() or "nothing")
    elif args.cmd == "crawl":
        db.migrate()
        cats = [x.strip() for x in args.categories.split(",")] if args.categories else None
        crawler.start_run(args.max_pages, cats)
    elif args.cmd == "resume":
        db.migrate()
        crawler.resume_run(args.run_id)
    elif args.cmd == "reparse":
        db.migrate()
        print("reparsed:", crawler.reparse_all())
    elif args.cmd == "status":
        with db.connection() as conn:
            q = "SELECT * FROM crawl_runs" + (" WHERE id=%s" if args.run_id else " ORDER BY id DESC LIMIT 5")
            for run in conn.execute(q, (args.run_id,) if args.run_id else ()).fetchall():
                print(run["id"], run["status"], run["started_at"], json.dumps(crawler.progress(conn, run["id"])))
    elif args.cmd == "serve":
        import uvicorn

        db.migrate()
        uvicorn.run("rustore_catalog.api:app", host=args.host, port=args.port)
    elif args.cmd == "enqueue":
        db.migrate()
        with db.connection() as conn:
            try:
                job = queue.enqueue(conn, args.package_name, args.mode, origin="cli",
                                    priority=args.priority, earliest_at=args.earliest_at)
            except queue.UnknownGameError as exc:
                raise SystemExit(f"{exc.package_name}: игры нет в каталоге") from None
            except queue.MultiplayerGameError as exc:
                raise SystemExit(f"{exc.package_name}: многопользовательская игра, теги {exc.tags}") from None
            except queue.DuplicateJobError as exc:
                raise SystemExit(f"{exc.package_name}: задача уже в очереди, id={exc.job_id}") from None
            print("enqueued:", job["id"], job["package_name"], job["mode"], job["status"],
                  f"зависимость={job['depends_on_job_id']}" if job["depends_on_job_id"] else "")
    elif args.cmd == "jobs":
        try:
            with db.connection() as conn:
                for job in queue.list_jobs(conn, status=args.status, mode=args.mode, limit=args.limit):
                    print(job["id"], job["status"], job["mode"], job["package_name"],
                          f"попыток={job['attempts']}", f"приоритет={job['priority']}",
                          job["blocked_reason"] or job["error"] or "")
        except UndefinedTable as exc:
            # `jobs` схему не применяет: миграции — за владельцем, поэтому объясняем, а не падаем.
            raise SystemExit(
                f"схема разбора не применена: выполните `python -m rustore_catalog migrate` ({exc})"
            ) from None
    elif args.cmd == "cancel":
        db.migrate()
        with db.connection() as conn:
            job = queue.cancel(conn, args.job_id)
        if job is None:
            raise SystemExit(f"задача {args.job_id} не найдена или уже закрыта")
        print("cancelled:", job["id"], job["package_name"], job["mode"])
    elif args.cmd == "analysis-recompute":
        from .analysis import recompute

        with db.connection() as conn:
            changes = recompute.plan(conn)
            for change in changes:
                print(change["id"], "job", change["job_id"], json.dumps(change["new"], ensure_ascii=False))
            if args.apply:
                print("обновлено:", recompute.apply(conn, changes))
            else:
                print("план: строк к изменению", len(changes), "(запись только с --apply)")
    elif args.cmd == "worker":
        from .analysis import worker

        db.migrate()
        raise SystemExit(worker.run(args.driver, max_parallel=args.max_parallel))


if __name__ == "__main__":
    main()
