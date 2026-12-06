"""Агрегатор разбора игр: собственный тик и компактный блок для шапки.

Задача разбора идёт 5–25 минут, поэтому тик 5 с (`settings.analysis_tick_sec`),
а не 1,5 с монитора обхода: за час это 720 агрегат-запросов вместо 2400 на числа,
которые меняются дважды за задачу.

`badge()` — единственное, что попадает в общий снимок `live.build_snapshot()`:
шапка отвечает на «есть ли сейчас живая работа» без второго `EventSource`.
Схема разбора может быть ещё не применена, поэтому блок никогда не роняет
монитор обхода — при любой ошибке отдаются нули.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from .. import db
from ..config import settings
from . import queue

log = logging.getLogger(__name__)

QUEUE_STATUSES = ("pending", "running", "done", "failed", "blocked", "skipped", "cancelled")
DEVICE_STATUSES = ("free", "busy", "offline", "quarantine")
DRAFT_STATES = ("suggested", "approved", "dismissed")
DONE_WINDOW_HOURS = 24
RUNNING_LIMIT = 10


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _counts(conn, sql: str, keys: tuple[str, ...]) -> dict:
    """Счётчики по статусам с нулями в пропусках: UI рисует полный набор."""
    out = {key: 0 for key in keys}
    for row in conn.execute(sql).fetchall():
        out[row["status"]] = row["n"]
    out["total"] = sum(out[key] for key in keys)
    return out


def queue_counts(conn) -> dict:
    return _counts(conn, "SELECT status, count(*)::int AS n FROM analysis_jobs GROUP BY 1", QUEUE_STATUSES)


def device_counts(conn) -> dict:
    return _counts(conn, "SELECT status, count(*)::int AS n FROM analysis_devices GROUP BY 1", DEVICE_STATUSES)


def draft_counts(conn) -> dict:
    return _counts(conn, "SELECT state AS status, count(*)::int AS n FROM analysis_drafts GROUP BY 1", DRAFT_STATES)


def done_recent(conn, hours: int = DONE_WINDOW_HOURS) -> int:
    """Сколько задач закрыто за последние сутки."""
    return conn.execute(
        """SELECT count(*)::int AS n FROM analysis_jobs
           WHERE status = 'done' AND finished_at >= now() - make_interval(hours => %(hours)s)""",
        {"hours": hours},
    ).fetchone()["n"]


def avg_duration_sec(conn) -> int | None:
    """Средняя длительность по закрытым интервалам: у running интервал ещё не закрыт."""
    row = conn.execute(
        """SELECT avg(EXTRACT(EPOCH FROM (finished_at - started_at)))::int AS sec
           FROM analysis_jobs
           WHERE status = 'done' AND started_at IS NOT NULL AND finished_at IS NOT NULL"""
    ).fetchone()
    return row["sec"]


def last_done_at(conn) -> datetime | None:
    return conn.execute(
        "SELECT max(finished_at) AS at FROM analysis_jobs WHERE status = 'done'"
    ).fetchone()["at"]


def result_counts(conn) -> dict:
    row = conn.execute(
        """SELECT count(*)::int AS total,
                  (count(*) FILTER (WHERE status = 'ok'))::int AS ok,
                  (count(*) FILTER (WHERE is_multiplayer_observed))::int AS multiplayer
           FROM analysis_results"""
    ).fetchone()
    return dict(row)


def running_jobs(conn, limit: int = RUNNING_LIMIT) -> list[dict]:
    """Что разбирается прямо сейчас: устройство, бюджет и пульс."""
    return conn.execute(
        """SELECT j.id, j.package_name, j.mode, j.device_serial, j.started_at, j.heartbeat_at,
                  j.actions_used, j.action_budget, j.time_budget_sec,
                  EXTRACT(EPOCH FROM (now() - coalesce(j.budget_started_at, j.started_at)))::int AS elapsed_sec,
                  g.name
           FROM analysis_jobs j LEFT JOIN games g ON g.package_name = j.package_name
           WHERE j.status = 'running'
           ORDER BY j.claimed_at DESC NULLS LAST, j.id DESC
           LIMIT %(limit)s""",
        {"limit": limit},
    ).fetchall()


def control_state(conn) -> dict:
    """Рубильник: строка `analysis_control` плюс файл HALT, который работает и без API."""
    row = conn.execute("SELECT paused, note, updated_at FROM analysis_control LIMIT 1").fetchone()
    return {
        "paused": bool(row["paused"]) if row else False,
        "note": row["note"] if row else None,
        "updated_at": row["updated_at"] if row else None,
        "halt_file": queue.halt_path().exists(),
    }


def build_snapshot(now: datetime | None = None) -> dict:
    """Полный снимок разбора для потока событий `/api/analysis/stream`."""
    now = now or utcnow()
    with db.connection() as conn:
        return {
            "server_time": now.isoformat(),
            "tick_sec": settings.analysis_tick_sec,
            "control": control_state(conn),
            "queue": queue_counts(conn),
            "done_recent": done_recent(conn),
            "avg_duration_sec": avg_duration_sec(conn),
            "last_done_at": last_done_at(conn),
            "devices": device_counts(conn),
            "drafts": draft_counts(conn),
            "results": result_counts(conn),
            "running_jobs": running_jobs(conn),
        }


def badge(conn) -> dict:
    """Компактный блок для шапки монитора: есть ли сейчас живая работа.

    `latest_result_id` — самый свежий разбор: по нему шапка понимает, что
    появились новые игры, не запрашивая портфель целиком.

    Запрос идёт в savepoint: если схема разбора ещё не применена, монитор обхода
    продолжает работать, а блок отдаёт нули.
    """
    empty = {"running": 0, "pending": 0, "blocked": 0, "last_done_at": None, "latest_result_id": None}
    try:
        with conn.transaction():
            row = conn.execute(
                """SELECT (count(*) FILTER (WHERE status = 'running'))::int AS running,
                          (count(*) FILTER (WHERE status = 'pending'))::int AS pending,
                          (count(*) FILTER (WHERE status = 'blocked'))::int AS blocked,
                          max(finished_at) FILTER (WHERE status = 'done') AS last_done_at,
                          (SELECT max(id) FROM analysis_results) AS latest_result_id
                   FROM analysis_jobs"""
            ).fetchone()
        return dict(row)
    except Exception as exc:
        log.warning("разбор недоступен для шапки: %s", exc)
        return empty
