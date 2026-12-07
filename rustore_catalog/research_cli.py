"""Host-side commands for web evidence and phone analysis."""

import json
import logging
import re
import time
from datetime import datetime, timezone

from . import crawler, db, parser, research
from .analysis import queue, worker
from .fetcher import Fetcher, FetchError, NotFound

log = logging.getLogger(__name__)

# Долгий прогон исследования не должен вставать из-за одной отложенной задачи:
# сорванная сессия агента возвращает задачу в очередь с паузой, и прогон ждёт её.
RESUME_ROUNDS_MAX = 60
WAIT_MAX_SEC = 1800


def _waiting_targets(conn, research_id: int) -> list[dict]:
    """Цели, чьи задачи ждут очереди."""
    return conn.execute(
        """SELECT j.earliest_at FROM research_targets t JOIN analysis_jobs j ON j.id=t.job_id
           WHERE t.research_id=%s AND j.status='pending'""",
        (research_id,),
    ).fetchall()


def _wait_sec(waiting: list[dict]) -> float:
    """Сколько ждать до ближайшей отложенной задачи; без срока ждать нечего."""
    due = [row["earliest_at"] for row in waiting if row["earliest_at"]]
    if not due:
        return 0.0
    return max(0.0, (min(due) - datetime.now(timezone.utc)).total_seconds())


def web_card(package: str) -> int:
    if not re.fullmatch(research.PACKAGE, package):
        log.error("Неверный идентификатор пакета")
        return 2
    fetcher = Fetcher()
    try:
        html = fetcher.get(f"/catalog/app/{package}")
        card = parser.parse_app_page(html, package)
        matches = parser.parse_recommendations(html, previews=True)
    except (NotFound, FetchError, ValueError) as exc:
        print(json.dumps({"package": package, "status": "unavailable", "source": "web",
                          "note": str(exc), "recommendations": []}, ensure_ascii=False))
        return 1
    finally:
        fetcher.close()
    print(json.dumps({
        "package": package, "source": "web",
        "status": "found" if matches else "empty" if matches == [] else "no_section",
        "note": f"Карточка RuStore: https://www.rustore.ru/catalog/app/{package}",
        "recommendations": matches or [],
        "preview": parser.card_preview(card),
        "card": {key: card.get(key) for key in ("appName", "appType", "fullDescription", "monthlyDownloads")},
    }, ensure_ascii=False))
    return 0


def _import_missing_cards(conn, research_id, rows):
    fetcher = None
    try:
        for target in rows:
            package = target["package"]
            if research.catalog(conn, package):
                continue
            if fetcher is None:
                fetcher = Fetcher()
            try:
                html = fetcher.get(f"/catalog/app/{package}")
                card = parser.parse_app_page(html, package)
                crawler.save_game(conn, None, card)
            except (NotFound, FetchError, ValueError) as exc:
                log.warning("%s: карточка недоступна (%s), используем данные исследования", package, exc)
                conn.execute(
                    """INSERT INTO games(package_name,name,url)
                       SELECT package,card->>'name',card->>'url' FROM research_games
                       WHERE research_id=%s AND package=%s ON CONFLICT DO NOTHING""",
                    (research_id, package),
                )
    finally:
        if fetcher:
            fetcher.close()


def deep(research_id: int) -> int:
    from .config import settings

    if not settings.analysis_enabled:
        log.error("Включите ANALYSIS_ENABLED=true")
        return 2
    with db.connection() as conn:
        lock = conn.execute(
            "SELECT pg_try_advisory_lock(%s,%s) AS locked",
            (research.ADVISORY_LOCK_NAMESPACE, research_id),
        ).fetchone()
        if not lock["locked"]:
            log.error("Глубокий анализ этого исследования уже запущен")
            return 2
        run = conn.execute(
            "SELECT id,selected_package,analysis_scope_confirmed FROM researches WHERE id=%s AND stage='deep' FOR UPDATE",
            (research_id,),
        ).fetchone()
        if run is None:
            log.error("Сначала подтвердите выбор игры на странице исследования")
            return 2
        if not run["analysis_scope_confirmed"]:
            log.error("Подтвердите список игр для глубокого анализа на странице исследования")
            return 2
        relations = research.relations_of(conn, research_id, run["selected_package"])
        targets = conn.execute(research.TARGETS, (research_id,)).fetchall()
        remaining = [target for target in targets if not research.done(target)]
        _import_missing_cards(conn, research_id, remaining)
        for target in remaining:
            if target["job_status"] in {"pending", "running"}:
                continue
            # Клон игры один в один: подробный разбор ему не нужен, хватит скана.
            mode = "scan" if relations.get(target["package"]) == "clone" else "deep_dive"
            try:
                job = queue.enqueue_research(
                    conn, research_id, target["package"], target["position"], mode=mode
                )
            except queue.DuplicateJobError as exc:
                log.warning("%s: конфликт с открытой задачей #%s", target["package"], exc.job_id)
                research.event(conn, research_id, "analysis_conflict", {
                    "package": target["package"], "job_id": exc.job_id,
                })
                continue
            conn.execute(
                "UPDATE research_targets SET job_id=%s WHERE research_id=%s AND package=%s",
                (job["id"], research_id, target["package"]),
            )
            research.event(conn, research_id, "analysis_queued", {"package": target["package"], "job_id": job["id"]})
        conn.commit()
        code = 0
        rounds = range(RESUME_ROUNDS_MAX) if remaining else ()
        for _ in rounds:
            code = worker.run(max_parallel=1, research_id=research_id)
            waiting = _waiting_targets(conn, research_id)
            if not waiting:
                break
            delay = _wait_sec(waiting)
            if delay <= 0:
                break
            log.info("отложенные задачи вернутся через %d с — ждём", int(delay))
            time.sleep(min(delay, WAIT_MAX_SEC) + 5)
        targets = conn.execute(research.TARGETS, (research_id,)).fetchall()
        incomplete = [target["package"] for target in targets if not research.done(target)]
        for target in targets:
            research.event(conn, research_id, "analysis_status", {
                key: target[key] for key in ("package", "job_id", "job_status", "result_id", "result_status", "error")
            })
        if incomplete:
            log.warning("Остались игры для разбора: %s", ", ".join(incomplete))
            return code or 1
        conn.execute("UPDATE researches SET stage='idea' WHERE id=%s AND stage='deep'", (research_id,))
        research.event(conn, research_id, "deep_finished", {"gaps": None, "incomplete": []})
    return 0
