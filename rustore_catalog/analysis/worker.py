"""Воркер разбора: один поток на слот, устройство привязано к потоку.

Поток сначала резервирует устройство обычным `UPDATE ... WHERE status='free'`,
и только потом берёт задачу — `FOR UPDATE SKIP LOCKED` нужен для задач, а не
для устройств. Так задача не оказывается в статусе `running` без телефона.

Остановка двухуровневая: первый SIGTERM перестаёт брать новые задачи и возвращает
текущую в `pending`, второй — убивает группы процессов агента и выходит сразу.
Файл `var/analysis/HALT` и строка `analysis_control.paused` останавливают захват
без сигналов, причём файл работает даже когда API лежит.
"""

from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import threading
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Callable

from .. import db
from ..config import settings
from ..device import store
from ..device.base import DeviceDriver
from . import budget, drafts, queue, results, runner, taxonomy
from .paths import NETWORK_INTENT_NAME, job_dir, session_root

log = logging.getLogger(__name__)

IDLE_SEC = 5.0
_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")

# Черновик кандидатов пересчитывает сам воркер: без него очередь кончается, и
# владельцу приходится жать кнопку. Проверка дешёвая, пересчёт — не чаще раза в
# `ANALYSIS_DRAFT_REBUILD_MIN`, а при пустом черновике — не чаще раза в 10 минут.
DRAFTS_RETRY_SEC = 600.0
_drafts_lock = threading.Lock()
_drafts_checked_at = 0.0

# Блокеры самого устройства или клиента RuStore: игра тут ни при чём.
DEVICE_BLOCKERS = frozenset({"device_locked", "store_client_missing", "store_client_crashed"})
QUARANTINE_AFTER = 3

# Агент получает соединение и драйвер: в прогоне без железа он дергает `playctl`
# в том же процессе, а настоящий агент эти аргументы просто не использует.
AgentFn = Callable[..., runner.AgentRun]


class _Stopper:
    """Счётчик сигналов: первый — мягкая остановка, второй — жёсткая."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.count = 0
        self.lock = threading.Lock()


# ---------- устройства ----------


def discover_devices(driver_name: str) -> list[str]:
    """Что реально подключено. Пустой список означает «работать не над чем»."""
    if settings.analysis_devices:
        return [s for s in settings.analysis_devices if _SERIAL_RE.match(s)]
    if driver_name == "fake":
        return ["fake-1"]
    try:
        proc = subprocess.run(
            [settings.analysis_adb_path, "devices", "-l"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("не удалось опросить adb: %s", exc)
        return []
    serials = []
    for line in (proc.stdout or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device" and _SERIAL_RE.match(parts[0]):
            serials.append(parts[0])
    return serials


def _device_kind(serial: str) -> str:
    # В схеме два вида устройств; фейковое и эмулятор относятся к avd.
    return "avd" if serial.startswith("emulator-") or serial.startswith("fake") else "phone"


def register_devices(conn, serials: list[str]) -> None:
    """Записать найденные устройства в пул, не трогая карантин и занятые."""
    for serial in serials:
        conn.execute(
            """INSERT INTO analysis_devices(serial, kind, status, last_seen_at)
               VALUES (%(serial)s, %(kind)s, 'free', now())
               ON CONFLICT (serial) DO UPDATE
                  SET kind = EXCLUDED.kind, last_seen_at = now(),
                      status = CASE WHEN analysis_devices.status = 'offline' THEN 'free'
                                    ELSE analysis_devices.status END""",
            {"serial": serial, "kind": _device_kind(serial)},
        )
    conn.commit()


def _reserve_device(conn, driver_name: str = "adb") -> str | None:
    """Занять свободное устройство: обычный UPDATE с проверкой статуса.

    Эмулятор по умолчанию не берём: на AVD нет клиента RuStore с сессией владельца,
    поэтому `ANALYSIS_ALLOW_EMULATOR=false` держит его вне работы. Фейковый драйвер
    эмулятором не является — на него гейт не распространяется, иначе прогон без
    железа был бы невозможен.
    """
    kinds = ["phone", "avd"]
    if driver_name == "adb" and not settings.analysis_allow_emulator:
        kinds = ["phone"]
    order = "serial"
    if settings.analysis_device_policy == "phone_first":
        order = "(kind = 'phone') DESC, serial"
    candidate = conn.execute(
        f"""SELECT serial FROM analysis_devices
            WHERE status = 'free' AND kind = ANY(%(kinds)s)
            ORDER BY {order} LIMIT 1""",
        {"kinds": kinds},
    ).fetchone()
    if candidate is None:
        return None
    row = conn.execute(
        """UPDATE analysis_devices SET status = 'busy', last_seen_at = now()
           WHERE serial = %(serial)s AND status = 'free'
           RETURNING serial""",
        {"serial": candidate["serial"]},
    ).fetchone()
    conn.commit()
    return row["serial"] if row else None


def _release_device(conn, serial: str, job_id: int | None = None) -> None:
    conn.execute(
        """UPDATE analysis_devices SET status = 'free', job_id = %(job)s, last_seen_at = now()
           WHERE serial = %(serial)s AND status = 'busy'""",
        {"serial": serial, "job": job_id},
    )
    conn.commit()


def maybe_quarantine(conn, serial: str) -> bool:
    """Устройство, трижды подряд упёршееся в собственную стену, уходит в карантин.

    Снять карантин может только владелец через `POST /devices/{serial}:reset`: иначе воркер
    продолжит таскать игры на телефон, который не открывает магазин или не снимает блокировку.
    """
    rows = conn.execute(
        """SELECT blocked_reason FROM analysis_jobs
           WHERE device_serial = %(serial)s
             AND status IN ('blocked', 'failed', 'done', 'skipped', 'cancelled')
           ORDER BY finished_at DESC NULLS LAST, id DESC
           LIMIT %(n)s""",
        {"serial": serial, "n": QUARANTINE_AFTER},
    ).fetchall()
    if len(rows) < QUARANTINE_AFTER or not all(r["blocked_reason"] in DEVICE_BLOCKERS for r in rows):
        return False
    conn.execute(
        "UPDATE analysis_devices SET status = 'quarantine', job_id = NULL WHERE serial = %(serial)s",
        {"serial": serial},
    )
    conn.commit()
    log.warning("устройство %s в карантине: %s задач подряд о стену устройства", serial, QUARANTINE_AFTER)
    return True


def _attach_device(conn, serial: str, job_id: int) -> None:
    conn.execute(
        "UPDATE analysis_devices SET job_id = %(job)s WHERE serial = %(serial)s",
        {"job": job_id, "serial": serial},
    )
    conn.execute(
        "UPDATE analysis_jobs SET device_serial = %(serial)s WHERE id = %(job)s",
        {"serial": serial, "job": job_id},
    )
    conn.commit()


# ---------- кадры ----------


def prune_evidence(conn, job_id: int) -> list[str]:
    """Удалить кадры, на которые не ссылается `analysis_evidence`.

    Дамп `.xml` остаётся рядом с сохранённым кадром: у них общее имя без
    расширения, и по нему же идёт отбор.

    Попытка, не оставившая результата, свои кадры не теряет: нумерация кадров у
    задачи сквозная, поэтому следующий проход сошлётся ровно на них — иначе
    результат повисает на файлах, которых уже нет (в прогоне с
    `arrow.brain.guide` так пропали 49 кадров из 105).
    """
    directory = Path(settings.analysis_session_dir) / str(int(job_id)) / "evidence"
    if not directory.is_dir():
        return []
    keep = {
        Path(row["path"]).stem
        for row in conn.execute(
            """SELECT e.path FROM analysis_evidence e
                 JOIN analysis_results r ON r.id = e.result_id
                WHERE r.job_id = %(job)s AND e.path IS NOT NULL""",
            {"job": job_id},
        ).fetchall()
    }
    if not keep:
        return []
    removed = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.stem in keep:
            continue
        try:
            path.unlink()
            removed.append(path.name)
        except OSError as exc:
            log.warning("не удалось удалить %s: %s", path, exc)
    return removed


# ---------- агент ----------


def _jsonable(value):
    """`numeric` → int/float, `date`/`timestamptz` → ISO.

    Строка `games` приходит из psycopg числами `Decimal`, а бриф агента — JSON:
    с `rating_avg=4.92` в строке запуск падал до первого касания телефона.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def _catalog_snapshot(conn, package_name: str) -> dict:
    row = conn.execute(
        """SELECT package_name, name, url, company_name, main_category, file_size, version_name,
                  rating_avg, rating_votes, downloads_text, monthly_downloads, weekly_downloads,
                  downloads_bucket, age_rating, price, app_updated_at,
                  raw->>'verCode' AS ver_code
             FROM games WHERE package_name = %(pkg)s""",
        {"pkg": package_name},
    ).fetchone()
    if row is None:
        return {"package_name": package_name}
    return {key: _jsonable(value) for key, value in row.items() if value is not None}


def _pinned_taxonomy(conn, version: str | None) -> dict:
    rows = conn.execute(
        """SELECT m.id, m.name, m.definition FROM mechanic_tags m
            WHERE m.status = 'approved'
              AND m.id = ANY(coalesce((SELECT tag_ids FROM taxonomy_releases WHERE version = %(v)s),
                                      ARRAY[]::text[]))
            ORDER BY m.id""",
        {"v": version},
    ).fetchall()
    return {"version": version, "tags": [dict(r) for r in rows]}


def _scan_result(conn, job: dict) -> dict | None:
    """Результат scan, на который опирается deep_dive.

    Готовый scan зависимостью не считается — ждать нечего, поэтому `enqueue` не
    ставит `depends_on_job_id`, — но глубокий разбор обязан на него опираться:
    иначе он заново открывает уже известное и не видит кадров scan. Режим `scan`
    прошлый разбор не получает: он должен быть независимым, а `reference_pack`
    в нём запрещён схемой.
    """
    dependency = job.get("depends_on_job_id")
    if not dependency and job.get("mode") == "deep_dive":
        row = conn.execute(
            """SELECT r.job_id FROM analysis_results r
               JOIN analysis_jobs j ON j.id = r.job_id
               WHERE r.package_name = %(pkg)s AND r.mode = 'scan' AND j.status = 'done'
               ORDER BY r.created_at DESC, r.id DESC LIMIT 1""",
            {"pkg": job["package_name"]},
        ).fetchone()
        dependency = row["job_id"] if row else None
    if not dependency:
        return None
    row = conn.execute(
        """SELECT id, job_id, package_name, mode, status, core_loop, primary_mechanic, mechanic_tags,
                  unmapped_tags, monetization, ad_formats, offline_playable, mvp_size_class,
                  mvp_person_days, mvp_confidence, coverage_percent, warnings, raw
             FROM analysis_results WHERE job_id = %(job)s ORDER BY id DESC LIMIT 1""",
        {"job": dependency},
    ).fetchone()
    if row is None:
        return None
    out = dict(row)
    for key in ("id",):
        out.pop(key, None)
    return out


def default_agent(conn, job: dict, driver: DeviceDriver) -> runner.AgentRun:
    """Настоящий запуск: `qodercli` с промптом владельца и брифом задачи."""
    session_id = runner.session_uuid(job["id"], job.get("attempts"), job.get("claimed_at"))
    transcript = Path(settings.analysis_session_dir) / runner.transcript_relative(job["id"])
    taxonomy = _pinned_taxonomy(conn, job.get("taxonomy_version"))
    scan = _scan_result(conn, job)
    brief = runner.build_brief(
        job, catalog=_catalog_snapshot(conn, job["package_name"]), taxonomy=taxonomy, scan_result=scan
    )
    add_dirs = []
    if scan is not None:
        add_dirs.append(Path(settings.analysis_session_dir) / str(scan["job_id"]))
    return runner.run_agent(
        job,
        brief=brief,
        transcript_path=transcript,
        session_id=session_id,
        add_dirs=add_dirs,
        heartbeat=lambda: budget.heartbeat(conn, job["id"]),
    )


# ---------- задача ----------


def _make_driver(driver_name: str, serial: str, package_name: str, job_id: int):
    if driver_name == "fake":
        from ..device.fake import FakeDriver, resolve_catalog_dir, resolve_log_path

        return FakeDriver(
            serial,
            package_name,
            catalog_dir=resolve_catalog_dir(job_id),
            log_path=resolve_log_path(job_id),
        )
    from ..device.adb import AdbDriver

    # Журнал argv установки лежит в каталоге задачи, а не в `adhoc`: без этого
    # девятый прогон оставил тапы в сторе за пределами разбора и аудит их не видел.
    return AdbDriver(serial, package_name, log_path=job_dir(job_id) / "adb.log")


def _budgets(job: dict) -> tuple[int, int]:
    """Бюджет из задачи; если колонки пусты, берём настройки по режиму."""
    time_budget = job.get("time_budget_sec")
    action_budget = job.get("action_budget")
    if time_budget is None or action_budget is None:
        if job.get("mode") == "scan":
            return settings.analysis_scan_time_budget_sec, settings.analysis_scan_action_budget
        return settings.analysis_deep_dive_time_budget_sec, settings.analysis_deep_dive_action_budget
    return int(time_budget), int(action_budget)


def _refresh_drafts(conn) -> None:
    """Пересчитать черновик кандидатов, когда он пуст или устарел.

    Очередь обязана пополняться сама: иначе после нескольких прогонов она
    кончается, и владельцу приходится вручную жать пересчёт. Решения владельца
    пересчёт не трогает — `drafts.rebuild` меняет только предложенные строки.
    """
    global _drafts_checked_at
    with _drafts_lock:
        if time.monotonic() - _drafts_checked_at < DRAFTS_RETRY_SEC:
            return
        _drafts_checked_at = time.monotonic()
        row = conn.execute(
            """SELECT count(*) FILTER (WHERE state = 'suggested') AS suggested,
                      EXTRACT(EPOCH FROM (now() - max(computed_at))) AS age_sec
                 FROM analysis_drafts"""
        ).fetchone()
        stale = not row["suggested"] or row["age_sec"] is None or (
            row["age_sec"] > settings.analysis_draft_rebuild_min * 60
        )
        if not stale:
            return
        written = drafts.rebuild(conn)
        conn.commit()
        log.info("черновик очереди пересчитан: кандидатов %s", written)


def _release_taxonomy(conn) -> None:
    """Выпустить релиз таксономии, если слаг подтверждён двумя играми.

    Сбой здесь не должен останавливать очередь: до следующего закрытого задания
    подтверждённый слаг подождёт, а разбор продолжится.
    """
    try:
        released = taxonomy.auto_release(conn)
    except Exception as exc:
        log.warning("авто-релиз таксономии не выполнен: %s", exc)
        conn.rollback()
        return
    if released:
        log.info(
            "таксономия: релиз %s, теги %s, пересчитано разборов %s",
            released["version"],
            ", ".join(released["tags"]),
            released["recomputed"],
        )


def _return_to_pending(conn, job_id: int) -> None:
    conn.execute(
        """UPDATE analysis_jobs
              SET status = 'pending', device_serial = NULL, claimed_at = NULL, heartbeat_at = NULL,
                  budget_started_at = NULL, actions_used = 0, updated_at = now()
            WHERE id = %(id)s AND status = 'running'""",
        {"id": job_id},
    )
    conn.commit()


def _fail_or_defer(conn, job_id: int, error: str) -> str:
    """Сбой задачи с паузой: телефон вернут в руки, и очередь сама его подберёт.

    Без повтора каждый обрыв сеанса превращается в ручную работу владельца: девятый
    прогон оставил в `blocked` девять задач, которые было нечем снять с крючка.
    """
    queue.finish(conn, job_id, "failed", error=error)
    deferred = queue.defer_retry(conn, job_id, error)
    conn.commit()
    if deferred:
        log.warning("задача %s: сбой «%s», попытка %s вернётся в очередь к %s",
                    job_id, error, deferred["attempts"], deferred["earliest_at"])
        return deferred["status"]
    log.warning("задача %s: сбой «%s», повторов не осталось", job_id, error)
    return "failed"


def _run_job(conn, driver_name: str, serial: str, job: dict, agent: AgentFn, stopper: _Stopper) -> None:
    job_id = job["id"]
    package_name = job["package_name"]
    driver = _make_driver(driver_name, serial, package_name, job_id)
    installed_ok = False
    installed_by_this_job = False
    try:
        game = conn.execute(
            "SELECT file_size, name FROM games WHERE package_name = %(pkg)s", {"pkg": package_name}
        ).fetchone()
        size_mb = float(game["file_size"] or 0) / 1024 / 1024 if game else 0.0
        app_name = (game or {}).get("name") or None
        if job.get("research_id") is None:
            outcome = store.install(driver, package_name, job.get("target_ver_code"), size_mb, app_name=app_name)
        else:
            # Исследовательская задача берёт игру с телефона; поставить её в стор
            # можно только по явному разрешению владельца.
            outcome = store.install(driver, package_name, job.get("target_ver_code"), size_mb,
                                    installed_only=not settings.analysis_allow_store_navigation,
                                    app_name=app_name)
        if outcome.status == "blocked":
            queue.finish(
                conn, job_id, "blocked", blocked_reason=outcome.blocked_reason, error=outcome.detail or None
            )
            conn.commit()
            log.info("задача %s заблокирована: %s", job_id, outcome.blocked_reason)
            return
        installed_ok = True

        conn.execute(
            "UPDATE analysis_jobs SET installed_by_job = %(installed)s WHERE id = %(id)s",
            {"installed": outcome.status == "installed", "id": job_id},
        )
        installed_by_this_job = outcome.status == "installed"
        version = job.get("taxonomy_version") or settings.analysis_taxonomy_version
        results.ensure_release(conn, version)
        time_budget, action_budget = _budgets(job)
        budget.start_budget(conn, job_id, time_budget, action_budget)

        try:
            run = agent(conn, job, driver)
        except Exception as exc:
            _fail_or_defer(conn, job_id, f"агент не запустился: {exc}")
            log.exception("задача %s: агент упал", job_id)
            return

        row = conn.execute("SELECT status FROM analysis_jobs WHERE id = %(id)s", {"id": job_id}).fetchone()
        status = row["status"] if row else "running"
        if status == "running":
            if stopper.event.is_set():
                _return_to_pending(conn, job_id)
                status = "pending"
                log.info("задача %s возвращена в очередь по SIGTERM", job_id)
            else:
                error = "агент завершился, не вызвав playctl done"
                if run.timed_out:
                    error = f"агент превысил {settings.analysis_agent_timeout_sec} с"
                elif run.returncode not in (0, None):
                    error = f"{error}; код возврата {run.returncode}"
                status = _fail_or_defer(conn, job_id, error)
        log.info("задача %s закрыта со статусом %s", job_id, status)
    finally:
        try:
            if installed_ok:
                if store.cleanup(driver, package_name, installed_by_this_job):
                    log.info("задача %s: игра удалена — её поставил этот разбор", job_id)
                prune_evidence(conn, job_id)
                conn.commit()
        except Exception as exc:  # уборка не должна ронять поток
            log.warning("уборка задачи %s не выполнена: %s", job_id, exc)
            try:
                conn.rollback()
            except Exception:
                pass
        try:
            # Сеть важнее уборки: агент мог выключить Wi-Fi для офлайн-проверки и
            # не успеть включить обратно — а телефон личный.
            restored = store.restore_network(driver, job_id)
            if restored:
                log.warning(
                    "задача %s: сеть поднял воркер, агент её выключил и не вернул: %s",
                    job_id,
                    restored.get("after") if isinstance(restored, dict) else restored,
                )
        except Exception as exc:
            log.warning("задача %s: сеть не вернуть (%s)", job_id, exc)
        driver.close()


def _slot(index: int, driver_name: str, agent: AgentFn, stopper: _Stopper, counter: list, counter_lock: threading.Lock,
          max_jobs: int | None, idle_sec: float, stop_event: threading.Event | None,
          research_id: int | None = None) -> None:
    conn = db.connect()
    try:
        while not stopper.event.is_set() and not (stop_event is not None and stop_event.is_set()):
            try:
                # Сторож до проверки паузы и до устройства: убитый воркер оставляет
                # задачу `running`, а устройство — `busy`, и без этого очередь
                # не разъезжается никогда.
                swept = queue.sweep_orphans(conn)
                if swept:
                    log.info(
                        "слот %s: сторож вернул в очередь без пульса: %s",
                        index,
                        ", ".join(str(r["id"]) for r in swept),
                    )
                if queue.is_paused(conn):
                    if research_id is not None:
                        return
                    time.sleep(idle_sec)
                    continue
                if research_id is None:
                    _refresh_drafts(conn)
                serial = _reserve_device(conn, driver_name)
                if serial is None:
                    if research_id is not None:
                        return
                    time.sleep(idle_sec)
                    continue
                try:
                    job = queue.claim(conn) if research_id is None else queue.claim(conn, research_id=research_id)
                    if job is None:
                        if research_id is not None:
                            return
                        time.sleep(idle_sec)
                        continue
                    _attach_device(conn, serial, job["id"])
                    log.info("слот %s: задача %s (%s) на %s", index, job["id"], job["mode"], serial)
                    _run_job(conn, driver_name, serial, job, agent, stopper)
                finally:
                    _release_device(conn, serial)
                    maybe_quarantine(conn, serial)
                if research_id is None:
                    _release_taxonomy(conn)
                with counter_lock:
                    counter[0] += 1
                    done = counter[0]
                if max_jobs is not None and done >= max_jobs:
                    stopper.event.set()
            except Exception as exc:
                log.exception("слот %s: %s", index, exc)
                try:
                    conn.rollback()
                except Exception:
                    pass
                if research_id is not None:
                    return
                time.sleep(idle_sec)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def sweep_network_intents(conn, driver_name: str, serial: str) -> list[int]:
    """Поднять сеть задачам, чей разбор умер вместе с воркером.

    Намерение лежит на диске и переживает процесс, а телефон — нет: без зачистки
    он остаётся без Wi-Fi до следующего прогона, и владелец узнаёт об этом по
    факту. Делать это в тихом месте нельзя — отсюда лог на каждый поднятый Wi-Fi.
    """
    root = session_root()
    if not root.is_dir():
        return []
    restored: list[int] = []
    for child in sorted(root.iterdir()):
        if not (child / NETWORK_INTENT_NAME).is_file():
            continue
        if not child.name.isdigit():
            continue
        job_id = int(child.name)
        row = conn.execute("SELECT package_name FROM analysis_jobs WHERE id = %(id)s", {"id": job_id}).fetchone()
        package = (row or {}).get("package_name")
        if not package:
            store.clear_network_intent(job_id)
            continue
        try:
            driver = _make_driver(driver_name, serial, package, job_id)
        except Exception as exc:
            log.warning("зачистка сети: устройство для задачи %s не готово (%s)", job_id, exc)
            continue
        try:
            if store.restore_network(driver, job_id) is not None:
                log.warning("зачистка сети: задача %s оставила телефон без сети — Wi-Fi поднят", job_id)
                restored.append(job_id)
        except Exception as exc:
            log.warning("зачистка сети: задачу %s не восстановить (%s)", job_id, exc)
        finally:
            driver.close()
    return restored


def run(
    driver: str | None = None,
    *,
    agent: AgentFn | None = None,
    max_parallel: int | None = None,
    max_jobs: int | None = None,
    install_signals: bool = True,
    idle_sec: float = IDLE_SEC,
    stop_event: threading.Event | None = None,
    research_id: int | None = None,
) -> int:
    """Запустить воркер. Возвращает код возврата процесса.

    `stop_event` — внешний рубильник для прогонов в одном процессе: слот,
    которому нечего брать, иначе крутится до сигнала.
    """
    driver_name = driver or settings.analysis_device_driver
    if driver_name not in ("adb", "fake"):
        log.error("неизвестный драйвер: %s", driver_name)
        return 2
    if not settings.analysis_enabled:
        log.error("ANALYSIS_ENABLED=false: разбор выключен, воркер не запускается")
        return 2
    if agent is None:
        # Настоящий агент: без работающего playctl он не сыграет ни одного действия,
        # а телефон останется занят до таймаута. Проверяем до первого касания устройства.
        try:
            runner.preflight()
        except runner.AgentToolUnavailable as exc:
            log.error("%s", exc)
            return 2

    with db.connection() as conn:
        serials = discover_devices(driver_name)
        if not serials:
            log.error("устройств нет: воркеру нечего делать")
            return 1
        register_devices(conn, serials)
        sweep_network_intents(conn, driver_name, serials[0])

    slots = max(1, min(int(max_parallel or settings.analysis_max_parallel), len(serials)))
    stopper = _Stopper()
    counter = [0]
    counter_lock = threading.Lock()
    agent_fn = agent or default_agent

    def _on_signal(signum, frame):
        with stopper.lock:
            stopper.count += 1
            hard = stopper.count >= 2
        if hard:
            runner.kill_all()
            os._exit(128 + signum)
        stopper.event.set()
        runner.kill_all(signal.SIGTERM)

    previous = {}
    if install_signals:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, _on_signal)

    threads = [
        threading.Thread(
            target=_slot,
            args=(index, driver_name, agent_fn, stopper, counter, counter_lock, max_jobs, idle_sec, stop_event, research_id),
            name=f"analysis-slot-{index}",
            daemon=True,
        )
        for index in range(slots)
    ]
    for thread in threads:
        thread.start()
    try:
        while any(thread.is_alive() for thread in threads):
            if stop_event is not None and stop_event.is_set():
                stopper.event.set()
            time.sleep(0.2)
    except KeyboardInterrupt:
        stopper.event.set()
    finally:
        stopper.event.set()
        for thread in threads:
            thread.join(timeout=30)
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, TypeError):
                pass

    log.info("воркер остановлен, закрыто задач: %s", counter[0])
    return 0
