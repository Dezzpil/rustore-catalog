import argparse
import json
import logging
from datetime import datetime

from psycopg.errors import UndefinedTable

from . import crawler, db
from .analysis import queue
from .gap import collect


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
    rd = sub.add_parser("research-deep", help="запустить глубокий разбор выбранных игр исследования")
    rd.add_argument("research_id", type=int)
    rw = sub.add_parser("research-card", help="получить карточку и видимые веб-рекомендации RuStore")
    rw.add_argument("package")
    g = sub.add_parser("gap", help="гэп Google Play → RuStore: план и сбор")
    gsub = g.add_subparsers(dest="gap_cmd", required=True)
    gc = gsub.add_parser("collect", help="план без сети и записи; с --apply — сбор выборки и карточек")
    gc.add_argument("--genres", default=None, help="жанры Google Play через запятую, например GAME_PUZZLE,GAME_RACING")
    gc.add_argument("--no-hubs", action="store_true", help="не брать хаб /store/games")
    gc.add_argument("--card-budget", type=int, default=collect.DEFAULT_CARD_BUDGET, help="сколько карточек скачать")
    gc.add_argument("--search-pages", type=int, default=1, help="глубина поиска RuStore на запрос, страниц по 36 игр")
    gc.add_argument("--queries", type=int, default=3, help="запросов поиска на кандидата")
    gc.add_argument("--rs-card-budget", type=int, default=50, help="сколько карточек RuStore проверять за запуск")
    gc.add_argument("--apply", action="store_true", help="разрешить запросы к магазинам и запись в БД")
    gw = gsub.add_parser("work", help="одноразовый worker UI-очереди гэпа; без --apply — только план")
    gw.add_argument("--run-id", type=int, default=None, help="обработать только этот запуск")
    gw.add_argument("--apply", action="store_true", help="разрешить запросы к магазинам и запись прогресса")
    gr = gsub.add_parser("resume", help="продолжить прерванный сбор")
    gr.add_argument("run_id", type=int)
    gr.add_argument("--stale-sec", type=int, default=120, help="считать задачу зависшей после этого молчания")
    gr.add_argument("--apply", action="store_true", help="разрешить запросы к магазинам и запись в БД")
    gm = gsub.add_parser("match", help="этап 2: точная игра в RuStore для кандидатов запуска")
    gm.add_argument("run_id", type=int)
    gm.add_argument("--app-id", default=None, help="проверить одного кандидата")
    gm.add_argument("--limit", type=int, default=None, help="сколько кандидатов проверить за вызов")
    gm.add_argument("--force", action="store_true", help="пересчитать связи по уже сохранённым наблюдениям")
    gm.add_argument("--stale-sec", type=int, default=120, help="считать задачу зависшей после этого молчания")
    gm.add_argument("--apply", action="store_true", help="разрешить запросы к магазинам и запись в БД")
    ga = gsub.add_parser("analogs", help="этап 3: аналоги и объяснение гэпа; без --apply — только план")
    ga.add_argument("run_id", type=int)
    ga.add_argument("--app-id", default=None)
    ga.add_argument("--limit", type=int, default=None)
    ga.add_argument("--force", action="store_true", help="пересчитать по сохранённым источникам и новым решениям")
    ga.add_argument("--taxonomy-version", default=None)
    ga.add_argument("--query-budget", type=int, default=None, help="попыток поисковых запросов, включая повторы; по умолчанию 20")
    ga.add_argument("--search-pages", type=int, default=None, help="страниц на запрос; по умолчанию 1")
    ga.add_argument("--card-budget", type=int, default=None, help="попыток загрузки карточек RuStore, включая повторы; по умолчанию 40")
    ga.add_argument("--local-limit", type=int, default=None, help="локальных кандидатов на игру; по умолчанию 60")
    ga.add_argument("--few-analogs-max", type=int, default=None, help="порог малого числа подтверждённых продуктов; по умолчанию 2")
    ga.add_argument("--max-age-days", type=int, default=None, help="срок актуальности наблюдений; по умолчанию 90 дней")
    ga.add_argument("--categories", default=None, help="дополнительные жанровые списки RuStore, идентификаторы через запятую")
    ga.add_argument("--apply", action="store_true")
    gd = gsub.add_parser("review", help="ручная разметка/решение из JSON; без --apply — проверка файла")
    gd.add_argument("run_id", type=int)
    gd.add_argument("--file", required=True, help="JSON: kind=profile, link или same_product")
    gd.add_argument("--apply", action="store_true")
    gp = gsub.add_parser("report", help="досье кандидата с аналогами, основаниями и неизвестными полями")
    gp.add_argument("run_id", type=int)
    gp.add_argument("--app-id", required=True)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.cmd == "migrate":
        print("applied:", db.migrate() or "nothing")
    elif args.cmd == "crawl":
        db.migrate()
        cats = [x.strip() for x in args.categories.split(",")] if args.categories else None
        try:
            crawler.start_run(args.max_pages, cats)
        except crawler.CrawlAlreadyRunning as exc:
            ap.exit(1, f"{exc}\n")
    elif args.cmd == "resume":
        db.migrate()
        try:
            crawler.resume_run(args.run_id)
        except crawler.CrawlAlreadyRunning as exc:
            ap.exit(1, f"{exc}\n")
        except crawler.ResumeRefused as exc:
            ap.exit(1, f"{exc}\n")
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
    elif args.cmd == "research-card":
        from .research_cli import web_card
        raise SystemExit(web_card(args.package))
    elif args.cmd == "research-deep":
        from .research_cli import deep
        raise SystemExit(deep(args.research_id))
    elif args.cmd == "worker":
        from .analysis import worker

        db.migrate()
        raise SystemExit(worker.run(args.driver, max_parallel=args.max_parallel))
    elif args.cmd == "gap":
        from .gap import cli as gap_cli

        raise SystemExit(gap_cli.main(args))


if __name__ == "__main__":
    main()
