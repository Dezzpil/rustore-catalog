import argparse
import json
import logging

from . import crawler, db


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
    sv.add_argument("--host", default="0.0.0.0")
    sv.add_argument("--port", type=int, default=8000)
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


if __name__ == "__main__":
    main()
