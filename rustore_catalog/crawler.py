"""Обход каталога игр RuStore.

Порядок:
  1. Задача categories: страница /catalog/games -> справочник жанров -> задачи list для первой страницы каждого жанра.
  2. Задача list "<жанр>:<страница>": страница «популярные» жанра -> позиции в рейтинге,
     задачи detail для новых игр и задача на следующую страницу (пока не достигнут лимит).
  3. Задача detail "<package>": страница игры -> карточка, жанры, тематики, снимок метрик.

Все задачи лежат в crawl_tasks, поэтому обход можно прервать и продолжить командой resume.
"""

import logging
import signal
from threading import Event

from psycopg.types.json import Jsonb

from . import db, parser
from .config import settings
from .fetcher import FetchCancelled, Fetcher, NotFound

log = logging.getLogger(__name__)

PRIORITY = {"categories": 100, "list": 50, "detail": 10}


class CrawlAlreadyRunning(Exception):
    pass


class ResumeRefused(Exception):
    """Возобновлять нечего; причина в тексте."""


def connect_for_crawl():
    conn = db.connect()
    try:
        # Блокировка живёт до закрытия соединения и общая для CLI и API.
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(current_schema() || ':catalog-crawl', 0)) AS locked"
        ).fetchone()["locked"]
        if not locked:
            raise CrawlAlreadyRunning("Обход каталога уже идёт")
        return conn
    except BaseException:
        conn.close()
        raise


def norm_cat(source_id: str) -> str:
    return source_id.lower()


class Crawler:
    def __init__(self, conn, run_id: int, max_pages: int, only_categories: list[str] | None = None):
        self.conn = conn
        self.run_id = run_id
        self.max_pages = max_pages
        self.only = {norm_cat(c) for c in (only_categories or [])}
        self._stop = False

    # ---------- очередь ----------
    def enqueue(self, kind: str, key: str):
        self.conn.execute(
            "INSERT INTO crawl_tasks(run_id, kind, key, priority) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (self.run_id, kind, key, PRIORITY[kind]),
        )

    def next_task(self):
        row = self.conn.execute(
            """
            UPDATE crawl_tasks SET status='running', attempts=attempts+1, updated_at=now()
            WHERE id = (
                SELECT id FROM crawl_tasks
                WHERE run_id=%s AND status='pending'
                ORDER BY priority DESC, id
                FOR UPDATE SKIP LOCKED LIMIT 1
            ) RETURNING id, kind, key, attempts
            """,
            (self.run_id,),
        ).fetchone()
        self.conn.commit()
        return row

    def finish(self, task_id: int, status: str, error: str | None = None):
        self.conn.execute(
            "UPDATE crawl_tasks SET status=%s, error=%s, updated_at=now() WHERE id=%s",
            (status, error, task_id),
        )
        self.conn.commit()

    # ---------- обработчики ----------
    def do_categories(self, _key: str):
        html = self.fetcher.get("/catalog/games")
        cats = parser.parse_categories(html)
        if not cats:
            raise ValueError("no categories on /catalog/games")
        for c in cats:
            cid = norm_cat(c["source_id"])
            self.conn.execute(
                """INSERT INTO categories(id, source_id, name, icon_url) VALUES (%s,%s,%s,%s)
                   ON CONFLICT (id) DO UPDATE SET source_id=EXCLUDED.source_id, name=EXCLUDED.name,
                   icon_url=EXCLUDED.icon_url, updated_at=now()""",
                (cid, c["source_id"], c["name"], c["icon_url"]),
            )
            if not self.only or cid in self.only:
                self.enqueue("list", f"{cid}:1")

    def do_list(self, key: str):
        cid, page = key.rsplit(":", 1)
        page = int(page)
        path = f"/catalog/games/{cid}" + (f"/page-{page}" if page > 1 else "")
        data = parser.parse_list_page(self.fetcher.get(path))
        self.conn.execute(
            "UPDATE categories SET total_games=%s, updated_at=now() WHERE id=%s", (data["total"], cid)
        )
        offset = (page - 1) * (data["page_size"] or 36)
        for i, app in enumerate(data["apps"]):
            pkg = app["packageName"]
            self.conn.execute(
                """INSERT INTO category_rankings(run_id, category_id, position, package_name)
                   VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (self.run_id, cid, offset + i + 1, pkg),
            )
            self.enqueue("detail", pkg)
        last = data["total_pages"] or page
        limit = last if self.max_pages == 0 else min(last, self.max_pages)
        if page < limit and data["apps"]:
            self.enqueue("list", f"{cid}:{page + 1}")

    def do_detail(self, pkg: str):
        app = parser.parse_app_page(self.fetcher.get(f"/catalog/app/{pkg}"), pkg)
        save_game(self.conn, self.run_id, app)

    # ---------- цикл ----------
    def run(self, stop: Event | None = None):
        if stop is None:
            signal.signal(signal.SIGINT, self._on_signal)
            signal.signal(signal.SIGTERM, self._on_signal)
        try:
            self.fetcher = Fetcher(stop=stop)
            try:
                self._run(stop)
            finally:
                self.fetcher.close()
        except Exception:
            self.conn.rollback()
            self.mark_stopped("Внутренняя ошибка обхода. Подробности в журнале.")
            raise

    def _run(self, stop: Event | None):
        handlers = {"categories": self.do_categories, "list": self.do_list, "detail": self.do_detail}

        def stopping():
            return self._stop if stop is None else stop.is_set()

        done = 0
        while not stopping():
            task = self.next_task()
            if task is None:
                break
            try:
                handlers[task["kind"]](task["key"])
                self.conn.commit()
                self.finish(task["id"], "done")
            except FetchCancelled:
                self.conn.rollback()
                break
            except NotFound as e:
                self.conn.rollback()
                self.finish(task["id"], "gone", str(e))
            except Exception as e:  # noqa: BLE001
                self.conn.rollback()
                log.exception("task %s %s failed", task["kind"], task["key"])
                status = "failed" if task["attempts"] >= settings.max_attempts else "pending"
                self.finish(task["id"], status, f"{type(e).__name__}: {e}"[:2000])
            done += 1
            if done % 25 == 0:
                log.info("progress: %s, fetcher=%s", progress(self.conn, self.run_id), self.fetcher.stats)

        if stopping():
            self.mark_stopped()
            log.info("stopped; resume with: python -m rustore_catalog resume %s", self.run_id)
        else:
            self.conn.execute(
                "UPDATE crawl_runs SET status='finished', finished_at=now() WHERE id=%s", (self.run_id,)
            )
            self.conn.commit()
            log.info("run %s finished: %s", self.run_id, progress(self.conn, self.run_id))
    def mark_stopped(self, reason: str | None = None):
        self.conn.execute(
            """UPDATE crawl_runs SET status='stopped', stop_reason=COALESCE(%s, stop_reason)
               WHERE id=%s AND status='running'""",
            (reason, self.run_id),
        )
        self.conn.execute(
            "UPDATE crawl_tasks SET status='pending', updated_at=now() WHERE run_id=%s AND status='running'",
            (self.run_id,),
        )
        self.conn.commit()

    def _on_signal(self, *_):
        log.info("stop requested, finishing current task…")
        self._stop = True


def save_game(conn, run_id: int | None, app: dict):
    pkg = app["packageName"]
    rating = app.get("rating") or {}
    downloads_text = app.get("roundedDownloadsText") or app.get("downloads")
    dl = parser.parse_downloads(downloads_text)
    bucket = dl["bucket"]
    video = (app.get("video") or {}).get("url")
    screenshots = [
        {"url": f.get("fileUrl"), "ordinal": f.get("ordinal"), "orientation": f.get("orientation")}
        for f in sorted(app.get("fileUrls") or [], key=lambda f: f.get("ordinal") or 0)
        if f.get("type") == "SCREENSHOT"
    ]
    labels = [{"id": l.get("id"), "name": l.get("name")} for l in app.get("labels") or []]
    cats = [norm_cat(c) for c in (app.get("categories") or [app.get("category")]) if c]
    main_cat = norm_cat(app["category"]) if app.get("category") else (cats[0] if cats else None)
    for c in set(cats + ([main_cat] if main_cat else [])):
        conn.execute(
            "INSERT INTO categories(id, source_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (c, c)
        )

    conn.execute(
        """
        INSERT INTO games (package_name, app_id, name, url, short_description, full_description, whats_new,
            company_name, public_company_id, main_category, price, age_rating, file_size, version_name,
            min_android, device_types, app_updated_at, icon_url, video_url, screenshots, labels,
            rating_avg, rating_votes, downloads_text, downloads_min, downloads_max, downloads_bucket,
            weekly_downloads, monthly_downloads, raw, detail_fetched_at)
        VALUES (%(pkg)s, %(app_id)s, %(name)s, %(url)s, %(short)s, %(full)s, %(new)s, %(company)s, %(cid)s,
            %(main)s, %(price)s, %(age)s, %(size)s, %(ver)s, %(minand)s, %(devices)s, %(upd)s, %(icon)s,
            %(video)s, %(shots)s, %(labels)s, %(ravg)s, %(rvotes)s, %(dtext)s, %(dmin)s, %(dmax)s, %(dbucket)s, %(weekly)s,
            %(monthly)s, %(raw)s, now())
        ON CONFLICT (package_name) DO UPDATE SET
            app_id=EXCLUDED.app_id, name=EXCLUDED.name, url=EXCLUDED.url,
            short_description=EXCLUDED.short_description, full_description=EXCLUDED.full_description,
            whats_new=EXCLUDED.whats_new, company_name=EXCLUDED.company_name,
            public_company_id=EXCLUDED.public_company_id, main_category=EXCLUDED.main_category,
            price=EXCLUDED.price, age_rating=EXCLUDED.age_rating, file_size=EXCLUDED.file_size,
            version_name=EXCLUDED.version_name, min_android=EXCLUDED.min_android,
            device_types=EXCLUDED.device_types, app_updated_at=EXCLUDED.app_updated_at,
            icon_url=EXCLUDED.icon_url, video_url=EXCLUDED.video_url, screenshots=EXCLUDED.screenshots,
            labels=EXCLUDED.labels, rating_avg=EXCLUDED.rating_avg, rating_votes=EXCLUDED.rating_votes,
            downloads_text=EXCLUDED.downloads_text, downloads_min=EXCLUDED.downloads_min,
            downloads_max=EXCLUDED.downloads_max, downloads_bucket=EXCLUDED.downloads_bucket,
            weekly_downloads=EXCLUDED.weekly_downloads, monthly_downloads=EXCLUDED.monthly_downloads,
            raw=EXCLUDED.raw, detail_fetched_at=now()
        """,
        {
            "pkg": pkg,
            "app_id": app.get("appId"),
            "name": app.get("appName") or pkg,
            "url": f"{settings.base_url}/catalog/app/{pkg}",
            "short": app.get("shortDescription"),
            "full": app.get("fullDescription"),
            "new": app.get("whatsNew"),
            "company": app.get("companyName"),
            "cid": app.get("publicCompanyId"),
            "main": main_cat,
            "price": app.get("price"),
            "age": (app.get("ageRestriction") or {}).get("category"),
            "size": app.get("fileSize"),
            "ver": app.get("versionName"),
            "minand": app.get("minAndroidVersion"),
            "devices": app.get("deviceTypes"),
            "upd": app.get("appVerUpdatedAt"),
            "icon": app.get("iconUrl"),
            "video": video,
            "shots": Jsonb(screenshots),
            "labels": Jsonb(labels),
            "ravg": rating.get("average"),
            "rvotes": rating.get("votes"),
            "dtext": downloads_text,
            "dmin": dl["min"],
            "dmax": dl["max"],
            "dbucket": bucket,
            "weekly": app.get("weeklyDownloads"),
            "monthly": app.get("monthlyDownloads"),
            "raw": Jsonb(app),
        },
    )
    conn.execute("DELETE FROM game_categories WHERE package_name=%s", (pkg,))
    for c in set(cats):
        conn.execute("INSERT INTO game_categories VALUES (%s,%s) ON CONFLICT DO NOTHING", (pkg, c))
    conn.execute("DELETE FROM game_tags WHERE package_name=%s", (pkg,))
    for t in app.get("seoTags") or []:
        conn.execute(
            "INSERT INTO tags(id, label) VALUES (%s,%s) ON CONFLICT (id) DO UPDATE SET label=EXCLUDED.label",
            (t["id"], t["label"]),
        )
        conn.execute("INSERT INTO game_tags VALUES (%s,%s) ON CONFLICT DO NOTHING", (pkg, t["id"]))
    if run_id is None:
        return
    conn.execute(
        """INSERT INTO game_snapshots(run_id, package_name, rating_avg, rating_votes, downloads_text,
               downloads_bucket, weekly_downloads, monthly_downloads, version_name)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (run_id, package_name) DO UPDATE SET captured_at=now(),
               rating_avg=EXCLUDED.rating_avg, rating_votes=EXCLUDED.rating_votes,
               downloads_text=EXCLUDED.downloads_text, downloads_bucket=EXCLUDED.downloads_bucket,
               weekly_downloads=EXCLUDED.weekly_downloads, monthly_downloads=EXCLUDED.monthly_downloads,
               version_name=EXCLUDED.version_name""",
        (run_id, pkg, rating.get("average"), rating.get("votes"), downloads_text, bucket,
         app.get("weeklyDownloads"), app.get("monthlyDownloads"), app.get("versionName")),
    )


def progress(conn, run_id: int) -> dict:
    rows = conn.execute(
        "SELECT kind, status, count(*) AS n FROM crawl_tasks WHERE run_id=%s GROUP BY 1,2", (run_id,)
    ).fetchall()
    out: dict = {}
    for r in rows:
        out.setdefault(r["kind"], {})[r["status"]] = r["n"]
    return out


def prepare_run(conn, max_pages: int | None = None, categories: list[str] | None = None) -> Crawler:
    max_pages = settings.max_pages if max_pages is None else max_pages
    categories = categories if categories is not None else settings.categories
    run_id = conn.execute(
        "INSERT INTO crawl_runs(max_pages, params) VALUES (%s,%s) RETURNING id",
        (max_pages, Jsonb({"categories": categories, "delay": settings.request_delay})),
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO crawl_tasks(run_id, kind, key, priority) VALUES (%s,'categories','games',%s)",
        (run_id, PRIORITY["categories"]),
    )
    conn.commit()
    return Crawler(conn, run_id, max_pages, categories)


def start_run(max_pages: int | None = None, categories: list[str] | None = None) -> int:
    with connect_for_crawl() as conn:
        crawl = prepare_run(conn, max_pages, categories)
        crawl.run()
        return crawl.run_id


def prepare_resume(conn, run_id: int) -> Crawler | None:
    """Подготовить продолжение существующего прогона: прерванные и ошибочные задачи снова в очереди.

    Возвращает None, если прогона нет. Завершённый прогон возобновлять некуда — ResumeRefused.
    Блокировку на обход берёт вызывающий: живого краулера при этом уже быть не должно.
    """
    run = conn.execute("SELECT * FROM crawl_runs WHERE id=%s", (run_id,)).fetchone()
    if run is None:
        return None
    if run["status"] == "finished":
        raise ResumeRefused("Прогон завершён: возобновлять нечего, запустите новый обход")
    conn.execute(
        "UPDATE crawl_tasks SET status='pending' WHERE run_id=%s AND status IN ('running','failed')",
        (run_id,),
    )
    conn.execute("UPDATE crawl_runs SET status='running', finished_at=NULL WHERE id=%s", (run_id,))
    conn.commit()
    return Crawler(conn, run_id, run["max_pages"], (run["params"] or {}).get("categories"))


def resume_run(run_id: int | None = None):
    with connect_for_crawl() as conn:
        if run_id is None:
            row = conn.execute(
                "SELECT id FROM crawl_runs WHERE status IN ('running', 'stopped') ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                raise SystemExit("no unfinished runs")
            run_id = row["id"]
        crawl = prepare_resume(conn, run_id)
        if crawl is None:
            raise SystemExit(f"run {run_id} not found")
        crawl.run()


def reparse_all() -> int:
    """Пересчитать поля games из сохранённого raw (после изменения парсера) без запросов к RuStore."""
    n = 0
    with db.connection() as conn:
        rows = conn.execute(
            """SELECT g.raw, (SELECT max(run_id) FROM game_snapshots s WHERE s.package_name=g.package_name) AS run_id
               FROM games g WHERE g.raw IS NOT NULL"""
        ).fetchall()
        for r in rows:
            if r["run_id"] is None:
                continue
            save_game(conn, r["run_id"], r["raw"])
            n += 1
    return n
