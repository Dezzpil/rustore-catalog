import asyncio
import csv
import io
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg.errors import UndefinedTable
from pydantic import BaseModel, ConfigDict, Field

from . import crawler, db, live
from .analysis import gate
from .api_analysis import router as analysis_router
from .api_gap import router as gap_router
from .api_research import router as research_router
from .origin import same_origin
from .sse import sse_frame

WEB_DIR = Path(__file__).parent / "web"
DIST_DIR = WEB_DIR / "dist"
DIST_INDEX = DIST_DIR / "index.html"

# Как часто монитор отдаёт новый кадр. Соединение с базой открывается на тик и закрывается.
LIVE_TICK = float(os.environ.get("LIVE_TICK", "1.5"))

# Прогон обхода без движения задач дольше этого считается зависшим и доступен к закрытию из интерфейса.
STUCK_MINUTES = 10

log = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        yield
    finally:
        worker = getattr(app.state, "catalog_worker", None)
        if worker is not None:
            thread, stop = worker
            stop.set()
            await asyncio.to_thread(thread.join)


app = FastAPI(title="RuStore Games Catalog", version="0.1.0", lifespan=lifespan)


@app.exception_handler(UndefinedTable)
def _schema_not_applied(_request, exc: UndefinedTable):
    """Таблицы нет — значит миграция не применена: объясняем это, а не отдаём 500."""
    log.warning("схема не применена: %s", exc)
    return JSONResponse(
        status_code=503,
        content={
            "detail": {
                "code": "schema_missing",
                "message": "Схема БД не применена: выполните `python -m rustore_catalog migrate`.",
            }
        },
    )

SORTS = {
    "monthly": "g.monthly_downloads",
    "weekly": "g.weekly_downloads",
    "downloads": "g.downloads_bucket",
    "votes": "g.rating_votes",
    "rating": "g.rating_avg",
    "updated": "g.app_updated_at",
    "name": "g.name",
    "size": "g.file_size",
}

SortKey = Literal["monthly", "weekly", "downloads", "votes", "rating", "updated", "name", "size"]

LIST_COLUMNS = """
    g.package_name, g.name, g.url, g.short_description, g.company_name, g.main_category,
    g.price, g.age_rating, g.rating_avg, g.rating_votes, g.downloads_text, g.downloads_bucket,
    g.weekly_downloads, g.monthly_downloads, g.version_name, g.app_updated_at, g.icon_url, g.file_size,
    (SELECT coalesce(array_agg(gc.category_id ORDER BY gc.category_id), '{}') FROM game_categories gc
        WHERE gc.package_name=g.package_name) AS categories,
    (SELECT coalesce(array_agg(t.label ORDER BY t.label), '{}') FROM game_tags gt JOIN tags t ON t.id=gt.tag_id
        WHERE gt.package_name=g.package_name) AS tags
"""


def _filters(q, category, tag, min_downloads, min_rating, min_votes, free,
             single_player=None, mp_signal=None, untagged=None):
    where, params = [], {}
    if q:
        where.append("(g.name ILIKE %(q)s OR g.short_description ILIKE %(q)s OR g.package_name ILIKE %(q)s"
                     " OR g.company_name ILIKE %(q)s)")
        params["q"] = f"%{q}%"
    if category:
        where.append("EXISTS (SELECT 1 FROM game_categories gc WHERE gc.package_name=g.package_name"
                     " AND gc.category_id = ANY(%(cats)s))")
        params["cats"] = [c.lower() for c in category]
    if tag:
        for i, t in enumerate(tag):
            where.append(f"EXISTS (SELECT 1 FROM game_tags gt WHERE gt.package_name=g.package_name AND gt.tag_id=%(tag{i})s)")
            params[f"tag{i}"] = t
    if min_downloads is not None:
        where.append("g.downloads_bucket >= %(mind)s")
        params["mind"] = min_downloads
    if min_rating is not None:
        where.append("g.rating_avg >= %(minr)s")
        params["minr"] = min_rating
    if min_votes is not None:
        where.append("g.rating_votes >= %(minv)s")
        params["minv"] = min_votes
    if free is not None:
        where.append("coalesce(g.price,0) = 0" if free else "g.price > 0")
    # Гейт мультиплеера в фильтре каталога: списки тегов берём из analysis.gate,
    # чтобы «без тега можно» и «наблюдался мультиплеер» были аудируемы в одном месте.
    if single_player:
        where.append(gate.sql_not_multiplayer(params))
    if mp_signal == "hard":
        where.append("EXISTS (SELECT 1 FROM game_tags gt WHERE gt.package_name=g.package_name"
                     " AND gt.tag_id = ANY(%(mp_hard)s))")
        params["mp_hard"] = list(gate.MP_HARD)
    elif mp_signal == "soft":
        where.append("EXISTS (SELECT 1 FROM game_tags gt WHERE gt.package_name=g.package_name"
                     " AND gt.tag_id = ANY(%(mp_soft)s))")
        params["mp_soft"] = list(gate.MP_SOFT)
    elif mp_signal == "observed":
        where.append("EXISTS (SELECT 1 FROM analysis_results ar WHERE ar.package_name=g.package_name"
                     " AND ar.is_multiplayer_observed)")
    if untagged is not None:
        where.append(("NOT EXISTS" if untagged else "EXISTS")
                     + " (SELECT 1 FROM game_tags gt WHERE gt.package_name=g.package_name)")
    return ("WHERE " + " AND ".join(where)) if where else "", params


def _query_games(sort, order, limit, offset, **flt):
    where, params = _filters(**flt)
    col = SORTS.get(sort, SORTS["monthly"])
    direction = "ASC" if order == "asc" else "DESC"
    sql = f"""SELECT {LIST_COLUMNS}, count(*) OVER() AS _total FROM games g {where}
              ORDER BY {col} {direction} NULLS LAST, g.package_name
              LIMIT %(limit)s OFFSET %(offset)s"""
    params.update(limit=limit, offset=offset)
    with db.connection() as conn:
        rows = conn.execute(sql, params).fetchall()
        if not rows and offset:
            total = conn.execute(f"SELECT count(*) AS n FROM games g {where}", params).fetchone()["n"]
        else:
            total = rows[0]["_total"] if rows else 0
    for r in rows:
        r.pop("_total", None)
    return total, rows


@app.get("/api/games")
def list_games(
    q: str | None = None,
    category: list[str] | None = Query(None, description="id жанра, можно несколько"),
    tag: list[int] | None = Query(None, description="id тематики, можно несколько (И)"),
    min_downloads: int | None = None,
    min_rating: float | None = None,
    min_votes: int | None = None,
    free: bool | None = None,
    single_player: bool | None = Query(None, description="только игры без признаков мультиплеера"),
    mp_signal: Literal["hard", "soft", "observed"] | None = Query(
        None, description="признак мультиплеера: жёсткий тег, мягкий тег или наблюдение агента"),
    untagged: bool | None = Query(None, description="игры без тегов вообще"),
    sort: SortKey = "monthly",
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    total, rows = _query_games(sort, order, limit, offset, q=q, category=category, tag=tag,
                               min_downloads=min_downloads, min_rating=min_rating,
                               min_votes=min_votes, free=free, single_player=single_player,
                               mp_signal=mp_signal, untagged=untagged)
    return {"total": total, "limit": limit, "offset": offset, "items": rows}


@app.get("/api/games.csv")
def export_games(
    q: str | None = None,
    category: list[str] | None = Query(None),
    tag: list[int] | None = Query(None),
    min_downloads: int | None = None,
    min_rating: float | None = None,
    min_votes: int | None = None,
    free: bool | None = None,
    single_player: bool | None = None,
    mp_signal: Literal["hard", "soft", "observed"] | None = None,
    untagged: bool | None = None,
    sort: SortKey = "monthly",
    order: Literal["asc", "desc"] = "desc",
):
    _, rows = _query_games(sort, order, 100000, 0, q=q, category=category, tag=tag,
                           min_downloads=min_downloads, min_rating=min_rating,
                           min_votes=min_votes, free=free, single_player=single_player,
                           mp_signal=mp_signal, untagged=untagged)
    buf = io.StringIO()
    fields = ["package_name", "name", "url", "main_category", "categories", "tags", "rating_avg",
              "rating_votes", "downloads_text", "downloads_bucket", "weekly_downloads", "monthly_downloads",
              "price", "age_rating", "company_name", "version_name", "app_updated_at", "short_description"]
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        r = dict(r)
        r["categories"] = ";".join(r["categories"] or [])
        r["tags"] = ";".join(r["tags"] or [])
        w.writerow(r)
    return StreamingResponse(iter(["\ufeff" + buf.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=rustore_games.csv"})


@app.get("/api/games/{package_name}")
def get_game(package_name: str):
    with db.connection() as conn:
        g = conn.execute(f"SELECT {LIST_COLUMNS}, g.full_description, g.whats_new, g.screenshots, g.labels,"
                         " g.video_url, g.min_android, g.device_types, g.first_seen_at, g.detail_fetched_at,"
                         " g.public_company_id, g.app_id"
                         " FROM games g WHERE g.package_name=%s", (package_name,)).fetchone()
        if not g:
            raise HTTPException(404, "game not found")
        g["tag_items"] = conn.execute(
            "SELECT t.id, t.label FROM game_tags gt JOIN tags t ON t.id=gt.tag_id WHERE gt.package_name=%s ORDER BY t.label",
            (package_name,)).fetchall()
        g["rankings"] = conn.execute(
            """SELECT DISTINCT ON (r.category_id) r.category_id, c.name AS category_name, r.position, r.run_id
               FROM category_rankings r LEFT JOIN categories c ON c.id=r.category_id
               WHERE r.package_name=%s ORDER BY r.category_id, r.run_id DESC""", (package_name,)).fetchall()
        g["history"] = conn.execute(
            "SELECT * FROM game_snapshots WHERE package_name=%s ORDER BY captured_at", (package_name,)).fetchall()
    return g


@app.get("/api/categories")
def list_categories(tag: int | None = None):
    join, params = "", {}
    if tag is not None:
        join = "JOIN game_tags gt ON gt.package_name=g.package_name AND gt.tag_id=%(tag)s"
        params["tag"] = tag
    sql = f"""
        SELECT c.id, c.source_id, c.name, c.icon_url, c.total_games AS total_on_rustore,
               count(g.package_name) AS games, round(avg(g.rating_avg), 2) AS avg_rating,
               coalesce(sum(g.rating_votes), 0) AS votes, coalesce(sum(g.monthly_downloads), 0) AS monthly_downloads,
               count(*) FILTER (WHERE c.id = g.main_category) AS as_main
        FROM categories c
        LEFT JOIN game_categories gc ON gc.category_id=c.id
        LEFT JOIN games g ON g.package_name=gc.package_name
        {join}
        GROUP BY c.id ORDER BY monthly_downloads DESC, games DESC"""
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


@app.get("/api/tags")
def list_tags(category: str | None = None, limit: int = Query(500, le=5000)):
    join, params = "", {"limit": limit}
    if category:
        join = "JOIN game_categories gc ON gc.package_name=g.package_name AND gc.category_id=%(cat)s"
        params["cat"] = category.lower()
    sql = f"""
        SELECT t.id, t.label, count(g.package_name) AS games, round(avg(g.rating_avg), 2) AS avg_rating,
               coalesce(sum(g.monthly_downloads), 0) AS monthly_downloads
        FROM tags t JOIN game_tags gt ON gt.tag_id=t.id JOIN games g ON g.package_name=gt.package_name
        {join}
        GROUP BY t.id ORDER BY games DESC, t.label LIMIT %(limit)s"""
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


@app.get("/api/stats")
def stats():
    with db.connection() as conn:
        totals = conn.execute(
            """SELECT (SELECT count(*) FROM games) AS games,
                      (SELECT count(*) FROM categories WHERE id IN (SELECT category_id FROM game_categories)) AS categories,
                      (SELECT count(*) FROM tags) AS tags,
                      (SELECT count(DISTINCT company_name) FROM games) AS companies,
                      (SELECT coalesce(sum(monthly_downloads),0) FROM games) AS monthly_downloads,
                      (SELECT max(detail_fetched_at) FROM games) AS last_update""").fetchone()
        buckets = conn.execute(
            """SELECT downloads_text, downloads_bucket, count(*) AS games FROM games
               WHERE downloads_text IS NOT NULL GROUP BY 1,2 ORDER BY 2 NULLS FIRST""").fetchall()
        ratings = conn.execute(
            """SELECT floor(rating_avg*2)/2 AS bin, count(*) AS games FROM games
               WHERE rating_avg IS NOT NULL AND rating_votes > 0 GROUP BY 1 ORDER BY 1""").fetchall()
        tags_per_game = conn.execute(
            """SELECT n AS tags, count(*) AS games FROM (
                   SELECT g.package_name, count(gt.tag_id) AS n FROM games g
                   LEFT JOIN game_tags gt ON gt.package_name=g.package_name GROUP BY 1) s
               GROUP BY 1 ORDER BY 1""").fetchall()
    return {"totals": totals, "downloads_buckets": buckets, "rating_bins": ratings, "tags_per_game": tags_per_game}


@app.get("/api/runs")
def runs():
    with db.connection() as conn:
        rows = conn.execute(
            """SELECT r.*,
                      (SELECT max(t.updated_at) FROM crawl_tasks t WHERE t.run_id = r.id) AS last_task_at,
                      (SELECT count(*) FROM crawl_tasks t WHERE t.run_id = r.id AND status = 'running') AS running_tasks
               FROM crawl_runs r ORDER BY r.id DESC LIMIT 50"""
        ).fetchall()
        for r in rows:
            r["progress"] = crawler.progress(conn, r["id"])
        return rows


class StartRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    max_pages: int | None = Field(default=None, ge=0, le=2_147_483_647, strict=True)
    categories: list[str] | None = None


def _run_catalog(crawl: crawler.Crawler, stop: Event):
    try:
        with crawl.conn:
            crawl.run(stop)
    except Exception:
        log.exception("Ошибка прогона каталога %s", crawl.run_id)


@app.post("/api/runs", status_code=202, dependencies=[Depends(same_origin)])
def start_catalog_run(payload: StartRunInput, request: Request):
    try:
        conn = crawler.connect_for_crawl()
    except crawler.CrawlAlreadyRunning as exc:
        raise HTTPException(409, str(exc)) from exc

    try:
        crawl = crawler.prepare_run(conn, payload.max_pages, payload.categories)
        stop = Event()
        thread = Thread(target=_run_catalog, args=(crawl, stop), name=f"catalog-crawl-{crawl.run_id}", daemon=True)
        request.app.state.catalog_worker = thread, stop
        try:
            thread.start()
        except RuntimeError as exc:
            request.app.state.catalog_worker = None
            crawl.mark_stopped("Не удалось запустить обход.")
            raise HTTPException(503, "Не удалось запустить обход.") from exc
    except BaseException:
        conn.close()
        raise
    return {"id": crawl.run_id}


@app.post("/api/runs/{run_id}:resume", status_code=202, dependencies=[Depends(same_origin)])
def resume_catalog_run(run_id: int, request: Request):
    """Продолжить остановленный обход тем же прогоном: его задачи возвращаются в очередь.

    Новая запись не создаётся — собранные страницы и карточки остаются на месте.
    """
    try:
        conn = crawler.connect_for_crawl()
    except crawler.CrawlAlreadyRunning as exc:
        raise HTTPException(409, str(exc)) from exc

    try:
        crawl = crawler.prepare_resume(conn, run_id)
        if crawl is None:
            raise HTTPException(404, "Прогон не найден")
        stop = Event()
        thread = Thread(target=_run_catalog, args=(crawl, stop), name=f"catalog-crawl-{crawl.run_id}", daemon=True)
        request.app.state.catalog_worker = thread, stop
        try:
            thread.start()
        except RuntimeError as exc:
            request.app.state.catalog_worker = None
            crawl.mark_stopped("Не удалось возобновить обход.")
            raise HTTPException(503, "Не удалось возобновить обход.") from exc
    except crawler.ResumeRefused as exc:
        conn.close()
        raise HTTPException(409, str(exc)) from exc
    except BaseException:
        conn.close()
        raise
    return {"id": crawl.run_id}


class FinishInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, max_length=500)


@app.post("/api/runs/{run_id}:finish", dependencies=[Depends(same_origin)])
def finish_run(run_id: int, payload: FinishInput):
    """Закрыть зависший прогон обхода так же, как это делает сам краулер при остановке.

    Задачи в статусе `running` возвращаются в ожидание, поэтому прогон остаётся
    возобновляемым через `resume`. Причина закрытия сохраняется в прогоне.
    """
    with db.connection() as conn:
        run = conn.execute("SELECT * FROM crawl_runs WHERE id = %s FOR UPDATE", (run_id,)).fetchone()
        if run is None:
            raise HTTPException(404, "Прогон не найден")
        if run["status"] != "running":
            raise HTTPException(409, f"Закрыть можно только прогон в статусе running; сейчас {run['status']}")
        stale = conn.execute(
            """SELECT COALESCE(max(updated_at) < now() - make_interval(mins => %(minutes)s), true) AS stale
               FROM crawl_tasks WHERE run_id = %(run)s""",
            {"minutes": STUCK_MINUTES, "run": run_id},
        ).fetchone()["stale"]
        if not stale:
            raise HTTPException(
                409,
                f"Задачи прогона обновлялись менее {STUCK_MINUTES} минут назад: возможно, обход ещё работает",
            )
        conn.execute(
            "UPDATE crawl_tasks SET status = 'pending', updated_at = now() WHERE run_id = %s AND status = 'running'",
            (run_id,),
        )
        return conn.execute(
            "UPDATE crawl_runs SET status = 'stopped', stop_reason = %s WHERE id = %s RETURNING *",
            (payload.reason, run_id),
        ).fetchone()


@app.get("/api/live")
def live_snapshot(run_id: int | None = Query(None, description="запуск, по умолчанию последний запущенный")):
    return live.build_snapshot(run_id)


@app.get("/api/live/stream")
def live_stream(run_id: int | None = Query(None), tick: float = Query(LIVE_TICK, ge=0.2, le=60)):
    def frames():
        try:
            yield sse_frame("snapshot", live.build_snapshot(run_id))
        except Exception as exc:
            log.warning("live first frame failed: %s", exc)
            yield sse_frame("error", {"error": f"{type(exc).__name__}: {exc}"})
        while True:
            time.sleep(tick)
            try:
                yield sse_frame("snapshot", live.build_snapshot(run_id))
            except Exception as exc:  # кадр не должен рвать соединение
                log.warning("live frame failed: %s", exc)
                yield sse_frame("error", {"error": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@app.get("/api/health")
def health():
    with db.connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


# Раздел разбора подключается ДО catch-all `spa()`: маршруты сопоставляются в порядке
# регистрации, и `/{full_path:path}` иначе проглотил бы весь `/api/analysis`.
app.include_router(analysis_router)
app.include_router(gap_router)
app.include_router(research_router)


if (DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="app-assets")


def _frontend_missing() -> JSONResponse:
    return JSONResponse(
        {"detail": "фронтенд не собран: npm ci && npm run build в frontend/, затем перезапустить serve"},
        status_code=503,
    )


@app.get("/", include_in_schema=False)
def index():
    if not DIST_INDEX.is_file():
        return _frontend_missing()
    return FileResponse(DIST_INDEX)


@app.get("/{full_path:path}", include_in_schema=False)
def spa(full_path: str):
    """Отдай собранный файл, иначе — точку входа SPA. /api здесь быть не может."""
    if full_path.startswith("api/"):
        raise HTTPException(404, "not found")
    if not DIST_INDEX.is_file():
        return _frontend_missing()
    candidate = (DIST_DIR / full_path).resolve()
    if candidate.is_file() and candidate.is_relative_to(DIST_DIR.resolve()):
        return FileResponse(candidate)
    return FileResponse(DIST_INDEX)
