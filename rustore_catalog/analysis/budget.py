"""Бюджет разбора: счётчик действий и времени держит база, а не агент.

Агент не может обойти лимит, потому что каждое действие проходит через
`consume_action`, а отказ приходит кодом выхода, а не просьбой остановиться.
Время считается по `clock_timestamp()`, а не по `now()`: `now()` в PostgreSQL
равен началу транзакции и внутри длинной транзакции не двигается.
"""

from __future__ import annotations

from dataclasses import dataclass


class BudgetExhausted(Exception):
    """Бюджет исчерпан или задача больше не выполняется."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"budget_exhausted:{kind}" + (f" {detail}" if detail else ""))
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True)
class BudgetStatus:
    actions_used: int
    action_budget: int
    time_budget_sec: int
    seconds_left: int

    @property
    def actions_left(self) -> int:
        return max(0, self.action_budget - self.actions_used)


_ELAPSED = "EXTRACT(EPOCH FROM (clock_timestamp() - budget_started_at))"


def start_budget(conn, job_id: int, time_budget_sec: int, action_budget: int) -> None:
    conn.execute(
        f"""UPDATE analysis_jobs
            SET time_budget_sec = %(t)s, action_budget = %(a)s, actions_used = 0,
                budget_started_at = clock_timestamp(), heartbeat_at = clock_timestamp()
            WHERE id = %(job)s AND status = 'running'""",
        {"t": time_budget_sec, "a": action_budget, "job": job_id},
    )
    conn.commit()


def status(conn, job_id: int) -> BudgetStatus:
    row = conn.execute(
        f"""SELECT actions_used,
                   coalesce(action_budget, 0) AS action_budget,
                   coalesce(time_budget_sec, 0) AS time_budget_sec,
                   CASE WHEN budget_started_at IS NULL THEN coalesce(time_budget_sec, 0)
                        ELSE GREATEST(0, coalesce(time_budget_sec, 0) - {_ELAPSED})::int
                   END AS seconds_left
            FROM analysis_jobs WHERE id = %(job)s""",
        {"job": job_id},
    ).fetchone()
    if row is None:
        raise BudgetExhausted("missing", f"job {job_id}")
    return BudgetStatus(row["actions_used"], row["action_budget"], row["time_budget_sec"], row["seconds_left"])


def heartbeat(conn, job_id: int) -> None:
    """Сторож осиротевших задач: отмечает, что задача ещё жива."""
    conn.execute(
        "UPDATE analysis_jobs SET heartbeat_at = clock_timestamp() WHERE id = %(job)s AND status = 'running'",
        {"job": job_id},
    )
    conn.commit()


def consume_action(conn, job_id: int) -> BudgetStatus:
    """Списать одно действие. Отказ — исключение, а не тихий ноль."""
    row = conn.execute(
        f"""UPDATE analysis_jobs
            SET actions_used = actions_used + 1, heartbeat_at = clock_timestamp()
            WHERE id = %(job)s AND status = 'running'
              AND actions_used < action_budget
              AND {_ELAPSED} < time_budget_sec
            RETURNING actions_used, action_budget, time_budget_sec,
                      GREATEST(0, time_budget_sec - {_ELAPSED})::int AS seconds_left""",
        {"job": job_id},
    ).fetchone()
    conn.commit()
    if row is None:
        raise BudgetExhausted(*_why(conn, job_id))
    return BudgetStatus(row["actions_used"], row["action_budget"], row["time_budget_sec"], row["seconds_left"])


def _why(conn, job_id: int) -> tuple[str, str]:
    row = conn.execute(
        """SELECT status, actions_used, action_budget, time_budget_sec, budget_started_at
           FROM analysis_jobs WHERE id = %(job)s""",
        {"job": job_id},
    ).fetchone()
    if row is None:
        return "missing", f"job {job_id}"
    if row["status"] != "running":
        return "not_running", row["status"]
    if row["action_budget"] is None or row["time_budget_sec"] is None or row["budget_started_at"] is None:
        return "not_started", "бюджет не запущен"
    if row["actions_used"] >= row["action_budget"]:
        return "actions", f"{row['actions_used']}/{row['action_budget']}"
    return "time", f"{row['time_budget_sec']} с"
