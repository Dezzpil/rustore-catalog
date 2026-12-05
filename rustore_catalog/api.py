import csv
import io
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .crawler import progress

WEB_DIR = Path(__file__).parent / "web"

app = FastAPI(title="RuStore Games Catalog", version="0.1.0")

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


def _filters(q, category, tag, min_downloads, min_rating, min_votes, free):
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
    sort: SortKey = "monthly",
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    total, rows = _query_games(sort, order, limit, offset, q=q, category=category, tag=tag,
                               min_downloads=min_downloads, min_rating=min_rating,
                               min_votes=min_votes, free=free)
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
    sort: SortKey = "monthly",
    order: Literal["asc", "desc"] = "desc",
):
    _, rows = _query_games(sort, order, 100000, 0, q=q, category=category, tag=tag,
                           min_downloads=min_downloads, min_rating=min_rating,
                           min_votes=min_votes, free=free)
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
        rows = conn.execute("SELECT * FROM crawl_runs ORDER BY id DESC LIMIT 50").fetchall()
        for r in rows:
            r["progress"] = progress(conn, r["id"])
        return rows


@app.get("/api/health")
def health():
    with db.connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")
