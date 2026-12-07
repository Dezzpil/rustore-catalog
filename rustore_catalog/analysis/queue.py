"""Очередь разбора игр.

`enqueue` — единственная точка входа и для API, и для CLI: обойти её нельзя,
поэтому гейт мультиплеера и зависимость `deep_dive` от `scan` проверяются здесь.

Захват задачи устроен как в обходе каталога (`crawler.py`): одна строка
выбирается `FOR UPDATE SKIP LOCKED`, а после изменения делается явный `commit`.
Отличие в том, что перед захватом задача перепроверяется: игра могла получить
тег мультиплеера уже после постановки в очередь.
"""

from pathlib import Path

from ..config import settings
from . import taxonomy
from .gate import MultiplayerGameError, assert_enqueueable, classify

MODES = ("scan", "deep_dive")
ORIGINS = ("draft", "manual", "cli")
TERMINAL = ("done", "failed", "blocked", "skipped", "cancelled")
# Повторить можно только то, что остановил человек или сбой. skipped — вердикт гейта,
# done — уже полученный результат, их не перезапускают.
RETRYABLE = ("failed", "blocked", "cancelled")

__all__ = [
    "MODES",
    "ORIGINS",
    "TERMINAL",
    "RETRYABLE",
    "MultiplayerGameError",
    "UnknownGameError",
    "DuplicateJobError",
    "JobNotRetryableError",
    "enqueue",
    "claim",
    "finish",
    "cancel",
    "retry",
    "sweep_orphans",
    "is_paused",
    "halt_path",
    "list_jobs",
]


class UnknownGameError(LookupError):
    """Пакета нет в каталоге: в очередь можно попасть только по games.package_name."""

    def __init__(self, package_name: str):
        self.package_name = package_name
        super().__init__(f"{package_name}: игры нет в каталоге")


class DuplicateJobError(RuntimeError):
    """Открытая задача для этой игры и режима уже есть."""

    def __init__(self, package_name: str, mode: str, job_id: int | None):
        self.package_name = package_name
        self.mode = mode
        self.job_id = job_id
        super().__init__(f"{package_name} ({mode}): задача уже в очереди, id={job_id}")


class JobNotRetryableError(RuntimeError):
    """Задачу нельзя вернуть в очередь из её статуса."""

    def __init__(self, job_id: int, status: str):
        self.job_id = job_id
        self.status = status
        super().__init__(f"задача {job_id}: статус {status} не перезапускается")


def _budgets(mode: str) -> tuple[int, int]:
    if mode == "scan":
        return settings.analysis_scan_time_budget_sec, settings.analysis_scan_action_budget
    return settings.analysis_deep_dive_time_budget_sec, settings.analysis_deep_dive_action_budget


def _insert_job(conn, package_name: str, mode: str, origin: str, priority: int, earliest_at, depends_on,
                *, research_id: int | None = None) -> dict:
    time_budget, action_budget = _budgets(mode)
    row = conn.execute(
        """INSERT INTO analysis_jobs (package_name, mode, origin, priority, depends_on_job_id, earliest_at,
               time_budget_sec, action_budget, taxonomy_version, network_policy, research_id, target_ver_code)
           VALUES (%(pkg)s, %(mode)s, %(origin)s, %(priority)s, %(dep)s, %(earliest)s,
               %(time_budget)s, %(action_budget)s, %(taxonomy)s, %(network)s, %(research)s,
               (SELECT CASE WHEN g.raw->>'verCode' ~ '^[0-9]+$' THEN (g.raw->>'verCode')::bigint END
                  FROM games g WHERE g.package_name = %(pkg)s))
           ON CONFLICT DO NOTHING
           RETURNING *""",
        {
            "pkg": package_name,
            "mode": mode,
            "origin": origin,
            "priority": priority,
            "dep": depends_on,
            "research": research_id,
            "earliest": earliest_at,
            "time_budget": time_budget,
            "action_budget": action_budget,
            "taxonomy": taxonomy.latest_version(conn),
            "network": settings.analysis_network_policy,
        },
    ).fetchone()
    if row is None:
        existing = conn.execute(
            """SELECT id FROM analysis_jobs
               WHERE package_name = %(pkg)s AND mode = %(mode)s AND status IN ('pending','running')
               ORDER BY id DESC LIMIT 1""",
            {"pkg": package_name, "mode": mode},
        ).fetchone()
        raise DuplicateJobError(package_name, mode, existing["id"] if existing else None)
    return row


def _scan_dependency(conn, package_name: str, origin: str, priority: int, earliest_at) -> int | None:
    """Найти scan, от которого зависит deep_dive. Готовый scan зависимостью не считается."""
    done = conn.execute(
        """SELECT id FROM analysis_jobs
           WHERE package_name = %(pkg)s AND mode = 'scan' AND status = 'done'
           ORDER BY finished_at DESC NULLS LAST, id DESC LIMIT 1""",
        {"pkg": package_name},
    ).fetchone()
    if done:
        return None
    opened = conn.execute(
        """SELECT id FROM analysis_jobs
           WHERE package_name = %(pkg)s AND mode = 'scan' AND status IN ('pending','running')
           ORDER BY id DESC LIMIT 1""",
        {"pkg": package_name},
    ).fetchone()
    if opened:
        return opened["id"]
    # Разбора ещё не было: без scan глубокий разбор не имеет смысла, поэтому ставим его первым
    return _insert_job(conn, package_name, "scan", origin, priority, earliest_at, None)["id"]


def enqueue(conn, package_name: str, mode: str = "scan", origin: str = "manual", priority: int = 0,
            earliest_at=None) -> dict:
    """Поставить игру в очередь разбора. Единственная точка входа."""
    if mode not in MODES:
        raise ValueError(f"неизвестный режим: {mode}")
    if origin not in ORIGINS:
        raise ValueError(f"неизвестный источник: {origin}")
    if conn.execute("SELECT 1 FROM games WHERE package_name = %(pkg)s", {"pkg": package_name}).fetchone() is None:
        raise UnknownGameError(package_name)
    assert_enqueueable(conn, package_name)
    depends_on = _scan_dependency(conn, package_name, origin, priority, earliest_at) if mode == "deep_dive" else None
    return _insert_job(conn, package_name, mode, origin, priority, earliest_at, depends_on)


def enqueue_research(conn, research_id: int, package: str, position: int, mode: str = "deep_dive") -> dict:
    """Deep dive reserved for an explicitly started research worker."""
    return _insert_job(conn, package, mode, "cli", -position, None, None, research_id=research_id)


def halt_path() -> Path:
    """Файл рубильника: работает, даже когда API лежит."""
    return Path(settings.analysis_session_dir) / "HALT"


def is_paused(conn) -> bool:
    """Остановлена ли очередь: строка analysis_control или файл HALT."""
    if halt_path().exists():
        return True
    row = conn.execute("SELECT coalesce((SELECT paused FROM analysis_control LIMIT 1), false) AS paused").fetchone()
    return bool(row["paused"])


def claim(conn, *, research_id: int | None = None) -> dict | None:
    """Захватить следующую задачу. None — очередь пуста или остановлена.

    Задача, у которой не выполнена зависимость, в выборку не попадает. Перед
    захватом теги игры перепроверяются: если игра стала мультиплеерной, задача
    закрывается как skipped без ретрая, а воркер берёт следующую.
    """
    if is_paused(conn):
        return None
    while True:
        row = conn.execute(
            """SELECT j.id, j.package_name, j.attempts FROM analysis_jobs j
               WHERE j.status = 'pending' AND j.research_id IS NOT DISTINCT FROM %s::bigint
                 AND (j.research_id IS NULL OR EXISTS (
                     SELECT 1 FROM research_targets t JOIN researches r ON r.id=t.research_id
                     WHERE t.job_id=j.id AND r.stage='deep' AND r.analysis_scope_confirmed
                 ))
                 AND (j.earliest_at IS NULL OR j.earliest_at <= now())
                 AND (j.depends_on_job_id IS NULL
                      OR EXISTS (SELECT 1 FROM analysis_jobs d
                                 WHERE d.id = j.depends_on_job_id AND d.status = 'done'))
               ORDER BY j.priority DESC, j.id
               FOR UPDATE SKIP LOCKED LIMIT 1""", (research_id,),
        ).fetchone()
        if row is None:
            return None
        if research_id is None and not classify(conn, row["package_name"]).allowed:
            conn.execute(
                """UPDATE analysis_jobs
                   SET status = 'skipped', blocked_reason = 'multiplayer_discovered',
                       finished_at = now(), updated_at = now()
                   WHERE id = %(id)s""",
                {"id": row["id"]},
            )
            conn.commit()
            continue
        if row["attempts"] >= settings.analysis_max_attempts:
            conn.execute(
                """UPDATE analysis_jobs
                   SET status = 'failed', error = coalesce(error, 'попытки исчерпаны'),
                       finished_at = now(), updated_at = now()
                   WHERE id = %(id)s""",
                {"id": row["id"]},
            )
            conn.commit()
            continue
        job = conn.execute(
            """UPDATE analysis_jobs
               SET status = 'running', attempts = attempts + 1, claimed_at = now(),
                   started_at = coalesce(started_at, now()), heartbeat_at = now(), updated_at = now()
               WHERE id = %(id)s
               RETURNING *""",
            {"id": row["id"]},
        ).fetchone()
        conn.commit()
        return job


def finish(conn, job_id: int, status: str, error: str | None = None, blocked_reason: str | None = None) -> dict | None:
    """Закрыть задачу терминальным статусом."""
    if status not in TERMINAL:
        raise ValueError(f"не терминальный статус: {status}")
    return conn.execute(
        """UPDATE analysis_jobs
           SET status = %(status)s, error = %(error)s, blocked_reason = %(reason)s,
               finished_at = now(), heartbeat_at = now(), updated_at = now()
           WHERE id = %(id)s
           RETURNING *""",
        {"id": job_id, "status": status, "error": error, "reason": blocked_reason},
    ).fetchone()


def cancel(conn, job_id: int) -> dict | None:
    """Отменить задачу из очереди или из работы. None — отменять нечего."""
    return conn.execute(
        """UPDATE analysis_jobs
           SET status = 'cancelled', finished_at = now(), updated_at = now()
           WHERE id = %(id)s AND status IN ('pending','running')
           RETURNING *""",
        {"id": job_id},
    ).fetchone()


RETRY_BACKOFF_MIN = (15, 90)  # после 1-й и 2-й попытки; дальше — максимум ниже


def attempts_left(conn, job_id: int) -> int:
    """Сколько прогонов ещё разрешено задачей при текущем лимите попыток."""
    row = conn.execute("SELECT attempts FROM analysis_jobs WHERE id = %(id)s", {"id": job_id}).fetchone()
    if row is None:
        return 0
    return max(0, settings.analysis_max_attempts - int(row["attempts"] or 0))


def _retry_delay_min(conn, job_id: int) -> int:
    """Пауза перед следующим прогоном: её выбирают по номеру попытки, которая была.

    Первый повтор — через 15 минут (хозяин убрал магазин с экрана), второй — через
    полтора часа (телефон успели перезарядить и вернуть на стол).
    """
    row = conn.execute("SELECT attempts FROM analysis_jobs WHERE id = %(id)s", {"id": job_id}).fetchone()
    attempts = max(1, int((row or {}).get("attempts") or 1))
    return RETRY_BACKOFF_MIN[min(attempts - 1, len(RETRY_BACKOFF_MIN) - 1)]


def defer_retry(conn, job_id: int, error: str) -> dict | None:
    """Отложить повтор вместо терминального сбоя: телефон вернут, очередь подождёт.

    Разбор живёт на одном личном телефоне: хозяин взял трубку, вышел магазин,
    пропал `adbd` — всё это чинится за минуту и не должно требовать кнопки.
    Задача возвращается в `pending` с `earliest_at`: `claim` её до срока не берёт,
    а очередь за это время успевает пройти остальные игры. Повтор считается новой
    попыткой, поэтому зацикливания нет: после `ANALYSIS_MAX_ATTEMPTS` остаётся
    терминальный сбой.

    `blocked` с `blocked_reason` не откладывается: это исход установки («нет Wi-Fi»,
    «клиент стора упал»), который ждёт решения владельца, а не минутной паузы.
    """
    if attempts_left(conn, job_id) <= 0:
        return None
    return conn.execute(
        """UPDATE analysis_jobs
           SET status = 'pending', error = %(error)s, finished_at = NULL, claimed_at = NULL,
               started_at = NULL, heartbeat_at = NULL, device_serial = NULL, budget_started_at = NULL,
               actions_used = 0,
               earliest_at = now() + make_interval(mins => %(delay)s), updated_at = now()
           WHERE id = %(id)s
             AND (status = 'failed' OR (status = 'blocked' AND blocked_reason IS NULL))
           RETURNING *""",
        {"id": job_id, "error": error, "delay": _retry_delay_min(conn, job_id)},
    ).fetchone()


def retry(conn, job_id: int) -> dict | None:
    """Вернуть задачу в очередь после сбоя или после того, как человек снял блокировку."""
    row = conn.execute(
        "SELECT id, package_name, mode, status, research_id FROM analysis_jobs WHERE id = %(id)s FOR UPDATE",
        {"id": job_id},
    ).fetchone()
    if row is None:
        return None
    if row["status"] not in RETRYABLE:
        raise JobNotRetryableError(job_id, row["status"])
    if row["research_id"] is not None and not conn.execute(
        """SELECT 1 FROM research_targets t JOIN researches r ON r.id=t.research_id
           WHERE t.job_id=%s AND r.stage='deep' AND r.analysis_scope_confirmed""", (job_id,),
    ).fetchone():
        raise JobNotRetryableError(job_id, "вне подтверждённого списка исследования")
    opened = conn.execute(
        """SELECT id FROM analysis_jobs
           WHERE package_name = %(pkg)s AND mode = %(mode)s AND status IN ('pending','running') AND id <> %(id)s""",
        {"pkg": row["package_name"], "mode": row["mode"], "id": job_id},
    ).fetchone()
    if opened:
        raise DuplicateJobError(row["package_name"], row["mode"], opened["id"])
    return conn.execute(
        """UPDATE analysis_jobs
           SET status = 'pending', attempts = 0, error = NULL, blocked_reason = NULL, finished_at = NULL,
               claimed_at = NULL, started_at = NULL, heartbeat_at = NULL, device_serial = NULL,
               budget_started_at = NULL, actions_used = 0, earliest_at = NULL, updated_at = now()
           WHERE id = %(id)s
           RETURNING *""",
        {"id": job_id},
    ).fetchone()


def sweep_orphans(conn) -> list[dict]:
    """Вернуть в очередь задачи, у которых пропал пульс: воркер упал или был убит.

    Вместе с задачами освобождаются устройства: убитый воркер не доходит до
    `_release_device`, и строка `analysis_devices` остаётся `busy` — с `job_id`
    на уже неживую задачу или без него. Без этого воркер никогда не увидит
    свободное устройство и сторож сам станет недостижим.
    """
    rows = conn.execute(
        """UPDATE analysis_jobs
           SET status = 'pending', device_serial = NULL, claimed_at = NULL, heartbeat_at = NULL,
               error = coalesce(error, 'осиротела: пульс пропал'), updated_at = now()
           WHERE status = 'running'
             AND coalesce(heartbeat_at, claimed_at, updated_at) < now() - make_interval(secs => %(stale)s)
           RETURNING id, package_name, mode, attempts""",
        {"stale": settings.analysis_stale_sec},
    ).fetchall()
    conn.execute(
        """UPDATE analysis_devices d
           SET status = 'free', job_id = NULL, last_seen_at = now()
           WHERE d.job_id IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM analysis_jobs j WHERE j.id = d.job_id AND j.status = 'running')""",
    )
    # `busy` без задачи бывает в узком окне между `_reserve_device` и
    # `_attach_device`, а ещё — после ручной правки очереди или воркера, убитого
    # в этом окне. Освобождаем только то, что не обновлялось дольше окна сторожа:
    # живой слот успевает повесить задачу до истечения срока.
    conn.execute(
        """UPDATE analysis_devices d
           SET status = 'free', last_seen_at = now()
           WHERE d.status = 'busy' AND d.job_id IS NULL
             AND coalesce(d.last_seen_at, to_timestamp(0)) < now() - make_interval(secs => %(stale)s)""",
        {"stale": settings.analysis_stale_sec},
    )
    conn.commit()
    return rows


def list_jobs(conn, status: str | None = None, mode: str | None = None, limit: int = 50) -> list[dict]:
    where, params = [], {"limit": limit}
    if status:
        where.append("status = %(status)s")
        params["status"] = status
    if mode:
        where.append("mode = %(mode)s")
        params["mode"] = mode
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return conn.execute(
        f"""SELECT id, package_name, mode, status, origin, priority, attempts, depends_on_job_id,
                   blocked_reason, error, device_serial, earliest_at, created_at, updated_at
            FROM analysis_jobs {clause}
            ORDER BY (status = 'running') DESC, priority DESC, id
            LIMIT %(limit)s""",
        params,
    ).fetchall()
