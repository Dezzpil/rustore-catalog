"""Агрегаты для живого монитора обхода: очередь, темп, жанры, ошибки, поток.

Схема заморожена в 001_init.sql, поэтому все метрики считаются только по существующим
колонкам: crawl_tasks.updated_at (переход задачи), games.detail_fetched_at (карточка),
category_rankings (что увидели в списке жанра). Прокси-счётчик fetcher.stats живёт в памяти
процесса краулера и сюда не попадает.
"""

from datetime import datetime, timedelta, timezone

from . import db
from .analysis import live as analysis_live
from .config import settings

TASK_KINDS = ("categories", "list", "detail")
TASK_STATUSES = ("pending", "running", "done", "failed", "gone")
FINISHED_STATUSES = ("done", "failed", "gone")
RATE_WINDOW_MIN = 60
ETA_WINDOW_MIN = 15
EVENTS_LIMIT = 40
FEED_LIMIT = 12
ERRORS_LIMIT = 12


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def minute_floor(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


def bucket_labels(window_end: datetime, minutes: int) -> list[datetime]:
    """Минутки окна слева направо: от самых старых к window_end включительно."""
    end = minute_floor(window_end)
    return [end - timedelta(minutes=minutes - 1 - i) for i in range(minutes)]


def to_per_minute(points: list[dict], window_end: datetime, minutes: int) -> list[dict]:
    """Ряд {ts, n} -> плотный ряд по минутам с нулями в пропусках."""
    counts: dict[datetime, int] = {}
    for p in points:
        ts = p.get("ts")
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        counts[minute_floor(ts)] = counts.get(minute_floor(ts), 0) + (p.get("n") or 0)
    return [{"ts": label.isoformat(), "n": counts.get(label, 0)} for label in bucket_labels(window_end, minutes)]


def compute_eta(pending: int, running: int, rate_per_min: float | None) -> int | None:
    """Секунды до конца очереди по текущему темпу. None, когда темп нулевой."""
    left = max(0, int(pending)) + max(0, int(running))
    if left == 0:
        return 0
    if not rate_per_min or rate_per_min <= 0:
        return None
    return round(left / rate_per_min * 60)


def avg_rate(series: list[dict], minutes: int) -> float | None:
    tail = series[-minutes:] if minutes > 0 else series
    if not tail:
        return None
    return round(sum(item["n"] for item in tail) / len(tail), 2)


def window_rates(series: list[dict], window_min: int) -> tuple[float | None, float | None]:
    """Темп за последние window_min минут и за предыдущие window_min.

    Последняя минутка ряда ещё не закрыта, поэтому её нельзя показывать как «скорость»:
    она растёт от 0 до полного значения в течение минуты. Дельта тоже сравнивает окна,
    иначе на здоровом прогоне она почти всегда отрицательная.
    """
    if not series or window_min <= 0:
        return None, None
    def mean(part: list[dict]) -> float | None:
        return round(sum(p["n"] for p in part) / len(part), 2) if part else None

    return mean(series[-window_min:]), mean(series[-2 * window_min : -window_min])


def last_activity(conn, run_id: int) -> datetime | None:
    """Когда в этом запуске в последний раз что-то произошло: переход задачи или карточка."""
    row = conn.execute(
        """SELECT greatest(
               (SELECT max(updated_at) FROM crawl_tasks WHERE run_id=%(run)s AND status <> 'pending'),
               (SELECT max(detail_fetched_at) FROM games)) AS at""",
        {"run": run_id},
    ).fetchone()
    return row["at"] if row else None


def latest_run(conn) -> int | None:
    row = conn.execute(
        """SELECT r.id AS id FROM crawl_runs r
           LEFT JOIN crawl_tasks t ON t.run_id = r.id
           GROUP BY r.id
           ORDER BY max(t.updated_at) DESC NULLS LAST, r.started_at DESC, r.id DESC
           LIMIT 1"""
    ).fetchone()
    return row["id"] if row else None


def queue_counts(conn, run_id: int) -> dict:
    rows = conn.execute(
        "SELECT kind, status, count(*) AS n FROM crawl_tasks WHERE run_id=%(run)s GROUP BY 1,2",
        {"run": run_id},
    ).fetchall()
    out = {kind: {status: 0 for status in TASK_STATUSES} for kind in TASK_KINDS}
    other: dict = {}
    for r in rows:
        bucket = out.setdefault(r["kind"], other.setdefault(r["kind"], {}))
        bucket[r["status"]] = r["n"]
    for kind in out:
        out[kind]["total"] = sum(out[kind][s] for s in TASK_STATUSES)
    return {"by_kind": out, "other_kinds": other}


def transitions(conn, run_id: int, window_start: datetime):
    """Переходы задач по минутам: у задачи одно updated_at, поэтому считаем её один раз."""
    rows = conn.execute(
        """SELECT minute_floor AS ts, count(*) AS n FROM (
               SELECT date_trunc('minute', updated_at) AS minute_floor FROM crawl_tasks
               WHERE run_id=%(run)s AND status = ANY(%(fin)s) AND updated_at >= %(from)s) s
           GROUP BY 1""",
        {"run": run_id, "fin": list(FINISHED_STATUSES), "from": window_start},
    ).fetchall()
    return [{"ts": r["ts"], "n": r["n"]} for r in rows]


def card_transitions(conn, window_start: datetime):
    rows = conn.execute(
        """SELECT date_trunc('minute', detail_fetched_at) AS ts, count(*) AS n FROM games
           WHERE detail_fetched_at >= %(from)s GROUP BY 1""",
        {"from": window_start},
    ).fetchall()
    return [{"ts": r["ts"], "n": r["n"]} for r in rows]


def genre_series(conn, run_id: int, window_start: datetime) -> dict[str, list[dict]]:
    """Минуты активности по жанрам: переходы list-задач этого жанра."""
    rows = conn.execute(
        """SELECT split_part(key, ':', 1) AS category_id, date_trunc('minute', updated_at) AS ts, count(*) AS n
           FROM crawl_tasks
           WHERE run_id=%(run)s AND kind='list' AND key LIKE '%%:%%' AND status = ANY(%(fin)s)
             AND updated_at >= %(from)s
           GROUP BY 1, 2""",
        {"run": run_id, "fin": list(FINISHED_STATUSES), "from": window_start},
    ).fetchall()
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["category_id"], []).append({"ts": r["ts"], "n": r["n"]})
    return out


def current_pages(conn, run_id: int) -> dict[str, str]:
    """Что жанр собирает в эту секунду: страница списка, иначе карточка."""
    rows = conn.execute(
        """SELECT DISTINCT ON (split_part(key, ':', 1)) split_part(key, ':', 1) AS category_id, key
           FROM crawl_tasks
           WHERE run_id=%(run)s AND kind='list' AND status='running' AND key LIKE '%%:%%'
           ORDER BY 1, updated_at DESC""",
        {"run": run_id},
    ).fetchall()
    out = {r["category_id"]: f"стр. {r['key'].split(':', 1)[1]}" for r in rows}
    cards = conn.execute(
        """SELECT DISTINCT ON (r.category_id) r.category_id AS category_id, t.key AS key
           FROM crawl_tasks t
           JOIN (SELECT DISTINCT run_id, category_id, package_name FROM category_rankings) r
             ON r.run_id = t.run_id AND r.package_name = t.key
           WHERE t.run_id=%(run)s AND t.kind='detail' AND t.status='running'
           ORDER BY 1, t.updated_at DESC""",
        {"run": run_id},
    ).fetchall()
    for r in cards:
        out[r["category_id"]] = r["key"]
    return out


def recent_cards(conn, run_id: int) -> dict[str, str]:
    """Последняя тронутая карточка жанра: чем занял себя краулер совсем недавно."""
    rows = conn.execute(
        """SELECT DISTINCT ON (r.category_id) r.category_id AS category_id, t.key AS key
           FROM crawl_tasks t
           JOIN (SELECT DISTINCT run_id, category_id, package_name FROM category_rankings) r
             ON r.run_id = t.run_id AND r.package_name = t.key
           WHERE t.run_id=%(run)s AND t.kind='detail' AND t.status <> 'pending'
           ORDER BY 1, t.updated_at DESC""",
        {"run": run_id},
    ).fetchall()
    return {r["category_id"]: r["key"] for r in rows}


def genre_states(conn, run_id: int) -> dict[str, dict[str, int]]:
    """Состояния всех задач жанра: страницы списка + карточки, найденные в этом жанре."""
    rows = conn.execute(
        """SELECT split_part(key, ':', 1) AS category_id, status, count(*) AS n
           FROM crawl_tasks
           WHERE run_id=%(run)s AND kind='list' AND key LIKE '%%:%%'
           GROUP BY 1, 2""",
        {"run": run_id},
    ).fetchall()
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        bucket = out.setdefault(r["category_id"], {s: 0 for s in TASK_STATUSES})
        bucket[r["status"]] = r["n"]
    detail = conn.execute(
        """SELECT r.category_id, t.status, count(*) AS n
           FROM crawl_tasks t
           JOIN (SELECT DISTINCT run_id, category_id, package_name FROM category_rankings) r
             ON r.run_id = t.run_id AND r.package_name = t.key
           WHERE t.run_id=%(run)s AND t.kind='detail'
           GROUP BY 1, 2""",
        {"run": run_id},
    ).fetchall()
    for r in detail:
        bucket = out.setdefault(r["category_id"], {s: 0 for s in TASK_STATUSES})
        bucket[r["status"]] = bucket.get(r["status"], 0) + r["n"]
    return out


def genres(conn, run_id: int, window_start: datetime | None = None, now: datetime | None = None) -> list[dict]:
    series = genre_series(conn, run_id, window_start) if window_start else {}
    current = current_pages(conn, run_id)
    recent = recent_cards(conn, run_id)
    states = genre_states(conn, run_id)

    def spark(cid: str) -> list[dict]:
        if not (window_start and now):
            return []
        return to_per_minute(series.get(cid, []), now, RATE_WINDOW_MIN)
    pages = conn.execute(
        """SELECT split_part(key, ':', 1) AS category_id,
                  count(*) FILTER (WHERE status='done') AS pages_done,
                  count(*) FILTER (WHERE status='running') AS pages_running,
                  count(*) FILTER (WHERE status='pending') AS pages_pending,
                  count(*) FILTER (WHERE status='failed') AS pages_failed,
                  count(*) FILTER (WHERE status='gone') AS pages_gone,
                  max(nullif(split_part(key, ':', 2), '')::int) AS max_page
           FROM crawl_tasks WHERE run_id=%(run)s AND kind='list' AND key LIKE '%%:%%'
           GROUP BY 1""",
        {"run": run_id},
    ).fetchall()
    seen = conn.execute(
        """SELECT r.category_id, count(*) AS ranked, count(g.package_name) AS collected,
                  max(g.detail_fetched_at) AS last_card_at
           FROM category_rankings r
           LEFT JOIN games g ON g.package_name = r.package_name
           WHERE r.run_id=%(run)s GROUP BY 1""",
        {"run": run_id},
    ).fetchall()
    names = {r["id"]: r for r in conn.execute("SELECT id, name, source_id FROM categories").fetchall()}
    seen_by_cat = {r["category_id"]: r for r in seen}
    out = []
    for p in pages:
        cid = p["category_id"]
        s = seen_by_cat.get(cid, {})
        meta = names.get(cid, {})
        total_pages = p["max_page"] or 0
        out.append(
            {
                "category_id": cid,
                "name": meta.get("name") or cid,
                "pages_done": p["pages_done"],
                "pages_total": total_pages,
                "pages_running": p["pages_running"],
                "pages_pending": p["pages_pending"],
                "pages_failed": p["pages_failed"],
                "pages_gone": p["pages_gone"],
                "cards_seen": s.get("ranked") or 0,
                "cards_collected": s.get("collected") or 0,
                "last_card_at": s.get("last_card_at"),
                "current": current.get(cid),
                "recent": recent.get(cid),
                "series": spark(cid),
                "tasks": states.get(cid, {s: 0 for s in TASK_STATUSES}),
            }
        )
    for cid, s in seen_by_cat.items():
        if cid not in {o["category_id"] for o in out}:
            meta = names.get(cid, {})
            out.append(
                {
                    "category_id": cid,
                    "name": meta.get("name") or cid,
                    "pages_done": 0,
                    "pages_total": 0,
                    "pages_running": 0,
                    "pages_pending": 0,
                    "pages_failed": 0,
                    "pages_gone": 0,
                    "cards_seen": s.get("ranked") or 0,
                    "cards_collected": s.get("collected") or 0,
                    "last_card_at": s.get("last_card_at"),
                    "current": current.get(cid),
                "recent": recent.get(cid),
                    "series": spark(cid),
                    "tasks": states.get(cid, {s: 0 for s in TASK_STATUSES}),
                }
            )
    out.sort(key=lambda g: (-g["cards_collected"], g["name"]))
    return out


def errors(conn, run_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT split_part(coalesce(error,''), ':', 1) AS kind,
                  left(max(error), 240) AS sample,
                  count(*) AS n,
                  max(updated_at) AS last_at
           FROM crawl_tasks
           WHERE run_id=%(run)s AND status IN ('failed','gone') AND error IS NOT NULL
           GROUP BY 1 ORDER BY n DESC, last_at DESC LIMIT %(limit)s""",
        {"run": run_id, "limit": ERRORS_LIMIT},
    ).fetchall()
    return [dict(r) for r in rows]


def events(conn, run_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT t.kind, t.key, t.status, t.attempts, t.error, t.updated_at,
                  g.name, g.icon_url, g.main_category
           FROM crawl_tasks t
           LEFT JOIN games g ON t.kind='detail' AND g.package_name = t.key
           WHERE t.run_id=%(run)s AND t.status <> 'pending'
           ORDER BY t.updated_at DESC, t.id DESC LIMIT %(limit)s""",
        {"run": run_id, "limit": EVENTS_LIMIT},
    ).fetchall()
    return [dict(r) for r in rows]


def feed(conn, limit: int = FEED_LIMIT) -> list[dict]:
    rows = conn.execute(
        """SELECT g.package_name, g.name, g.icon_url, g.main_category, c.name AS category_name,
                  g.downloads_text, g.rating_avg, g.rating_votes, g.detail_fetched_at
           FROM games g LEFT JOIN categories c ON c.id = g.main_category
           WHERE g.detail_fetched_at IS NOT NULL
           ORDER BY g.detail_fetched_at DESC LIMIT %(limit)s""",
        {"limit": limit},
    ).fetchall()
    return [dict(r) for r in rows]


def totals(conn) -> dict:
    row = conn.execute(
        """SELECT (SELECT count(*) FROM games) AS games,
                  (SELECT count(*) FROM categories WHERE id IN (SELECT category_id FROM game_categories)) AS categories,
                  (SELECT count(*) FROM tags) AS tags,
                  (SELECT count(DISTINCT company_name) FROM games) AS companies,
                  (SELECT max(detail_fetched_at) FROM games) AS last_card_at,
                  (SELECT count(*) FROM game_snapshots) AS snapshots,
                  (SELECT count(*) FROM games WHERE monthly_downloads IS NOT NULL) AS with_monthly"""
    ).fetchone()
    return dict(row)


def build_snapshot(run_id: int | None = None, now: datetime | None = None) -> dict:
    now = now or utcnow()
    window_start = minute_floor(now) - timedelta(minutes=RATE_WINDOW_MIN - 1)
    with db.connection() as conn:
        run_id = run_id or latest_run(conn)
        run = conn.execute("SELECT * FROM crawl_runs WHERE id=%s", (run_id,)).fetchone() if run_id else None
        if run is None:
            return {
                "server_time": now.isoformat(),
                "max_attempts": settings.max_attempts,
                "run": None,
                "queue": {"by_kind": {k: {s: 0 for s in TASK_STATUSES} | {"total": 0} for k in TASK_KINDS},
                          "other_kinds": {}},
                "rate": {"tasks": [], "cards": [], "current": 0, "peak": 0, "avg": None, "avg15": None, "avg15_prev": None},
                "idle_seconds": None,
                "eta": {"tasks_left": 0, "rate_per_min": None, "seconds": None},
                "genres": [],
                "errors": [],
                "events": [],
                "feed": feed(conn),
                "totals": totals(conn),
                "analysis": analysis_live.badge(conn),
            }
        queue = queue_counts(conn, run_id)
        kinds = list(queue["by_kind"].values()) + list(queue["other_kinds"].values())
        pending = sum(k.get("pending", 0) for k in kinds)
        running = sum(k.get("running", 0) for k in kinds)
        finished = sum(k.get(s, 0) for k in kinds for s in FINISHED_STATUSES)
        task_series = to_per_minute(transitions(conn, run_id, window_start), now, RATE_WINDOW_MIN)
        card_series = to_per_minute(card_transitions(conn, window_start), now, RATE_WINDOW_MIN)
        rate_15, rate_15_prev = window_rates(task_series, ETA_WINDOW_MIN)
        active = last_activity(conn, run_id)
        return {
            "server_time": now.isoformat(),
            "max_attempts": settings.max_attempts,
            "run": dict(run),
            "queue": queue,
            "idle_seconds": round((now - active).total_seconds()) if active else None,
            "rate": {
                "tasks": task_series,
                "cards": card_series,
                "current": task_series[-1]["n"] if task_series else 0,
                "peak": max((s["n"] for s in task_series), default=0),
                "avg": avg_rate(task_series, RATE_WINDOW_MIN),
                "avg15": rate_15,
                "avg15_prev": rate_15_prev,
                "window_min": ETA_WINDOW_MIN,
            },
            "eta": {
                "tasks_left": pending + running,
                "pending": pending,
                "running": running,
                "finished": finished,
                "rate_per_min": rate_15,
                "seconds": compute_eta(pending, running, rate_15),
                "window_min": ETA_WINDOW_MIN,
            },
            "genres": genres(conn, run_id, window_start, now),
            "errors": errors(conn, run_id),
            "events": events(conn, run_id),
            "feed": feed(conn),
            "totals": totals(conn),
            # Компактный блок разбора: бейдж в шапке отвечает на «есть ли сейчас
            # живая работа» без второго EventSource. Полный снимок — в analysis/live.py.
            "analysis": analysis_live.badge(conn),
        }
