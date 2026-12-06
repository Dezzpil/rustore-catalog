"""HTTP-раздел разбора игр: черновик, очередь, портфель, улики, устройства, таксономия, рубильник.

Роутер подключается в `api.py` ДО catch-all `spa()`: иначе `/{full_path:path}`
проглатывает весь раздел и отдаёт 404.

Гейт мультиплеера здесь не реализован: `analysis.gate` — единственный источник
правды, API только переводит его отказ в 409 со структурированным `detail`,
чтобы SPA показал русскую фразу без повторного разбора.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import db
from .analysis import drafts, queue, taxonomy
from .analysis import live as analysis_live
from .config import settings
from .sse import sse_frame

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/analysis", tags=["analysis"])

Mode = Literal["scan", "deep_dive"]
DraftState = Literal["suggested", "approved", "dismissed"]
JobStatus = Literal["pending", "running", "done", "failed", "blocked", "skipped", "cancelled"]
ResultSort = Literal["created", "mvp_days", "coverage", "duration", "evidence"]
TagStatus = Literal["approved", "proposed", "retired"]

# Куда смотреть при сортировке портфеля: направление задано вместе с ключом,
# чтобы «меньше дней» и «больше покрытие» не требовали второго параметра.
RESULT_SORTS = {
    "created": ("r.created_at", "DESC"),
    "mvp_days": ("r.mvp_person_days", "ASC"),
    "coverage": ("r.coverage_percent", "DESC"),
    "duration": ("r.duration_sec", "ASC"),
    "evidence": ("evidence_count", "DESC"),
}

_DRAFT_COLUMNS = """
    d.id, d.package_name, d.mode, d.state, d.score, d.score_parts, d.reasons,
    d.computed_at, d.decided_at,
    g.name, g.company_name, g.main_category, g.icon_url, g.downloads_text,
    g.monthly_downloads, g.file_size, g.rating_votes
"""

_JOB_COLUMNS = """
    j.id, j.package_name, j.mode, j.status, j.origin, j.priority, j.attempts, j.error,
    j.blocked_reason, j.depends_on_job_id, j.device_serial, j.claimed_at, j.started_at,
    j.finished_at, j.heartbeat_at, j.time_budget_sec, j.action_budget, j.actions_used,
    j.earliest_at, j.created_at, j.updated_at,
    -- Результат лежит в `analysis_results`: у задачи он есть и когда разбор
    -- частичный, поэтому кнопка «Разбор» в очереди открывает и его.
    (SELECT r.id FROM analysis_results r WHERE r.job_id = j.id
     ORDER BY r.created_at DESC, r.id DESC LIMIT 1) AS result_id,
    g.name, g.company_name
"""

# Писатель заполняет `evidence_count`, но строка, добавленная в обход писателя,
# может оставить его пустым — тогда портфель считает по фактическим уликам,
# иначе UI показал бы «—» при приложенных кадрах.
_RESULT_COLUMNS = """
    r.*, g.name, g.company_name, g.icon_url,
    coalesce(r.evidence_count, (SELECT count(*) FROM analysis_evidence e WHERE e.result_id = r.id)) AS evidence_count
"""

# Последний разбор игры в режиме: `DISTINCT ON` держит одну строку на пару, а
# фильтры портфеля применяются уже к ней — иначе отсеянный свежий разбор тихо
# подменялся бы более старым.
_LATEST_RESULT = """
    r.id IN (SELECT DISTINCT ON (package_name, mode) id FROM analysis_results
             ORDER BY package_name, mode, created_at DESC, id DESC)
"""

_DEVICE_COLUMNS = """
    serial, kind, status, job_id, android_release, screen, density, battery_pct, wifi, last_seen_at
"""


class RebuildBody(BaseModel):
    mode: Mode = "scan"
    limit: int | None = Field(None, ge=1, le=5000)


class ApproveBody(BaseModel):
    packages: list[str] = Field(min_length=1)
    mode: Mode = "scan"


class DismissBody(BaseModel):
    package: str
    reason: str | None = None
    mode: Mode = "scan"


class EnqueueBody(BaseModel):
    package_name: str
    mode: Mode = "scan"
    priority: int = 0


class ControlBody(BaseModel):
    paused: bool
    note: str | None = None


class ReleaseBody(BaseModel):
    include: list[str] = Field(default_factory=list)
    note: str | None = None
    version: str | None = None


def _strip_total(rows: list[dict]) -> int | None:
    total = rows[0]["_total"] if rows else None
    for row in rows:
        row.pop("_total", None)
    return total


def _job_row(conn, job_id: int) -> dict | None:
    return conn.execute(
        f"""SELECT {_JOB_COLUMNS} FROM analysis_jobs j
            LEFT JOIN games g ON g.package_name = j.package_name
            WHERE j.id = %(id)s""",
        {"id": job_id},
    ).fetchone()


def _device_row(conn, serial: str) -> dict | None:
    return conn.execute(
        f"SELECT {_DEVICE_COLUMNS} FROM analysis_devices WHERE serial = %(serial)s", {"serial": serial}
    ).fetchone()


def _evidence_file(job_id: int, relative: str) -> Path:
    """Собрать путь к улике из каталога сессии и id задачи.

    Писатель (`playctl`) кладёт путь относительно корня разбора вместе с каталогом
    задачи: `<id>/evidence/F-001.png`. Поэтому id задачи здесь — граница дозволенного:
    файл обязан лежать внутри `var/analysis/<id>`, иначе результат одной задачи
    отдал бы кадры чужой. Абсолютный путь и выход через `..` отвергаются.
    """
    root = Path(settings.analysis_session_dir).expanduser().resolve()
    job_root = (root / str(job_id)).resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(job_root):
        # Запасной вариант: путь, записанный относительно каталога задачи
        candidate = (job_root / relative).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_relative_to(job_root):
        raise HTTPException(403, "путь улики выходит за каталог сессии разбора")
    return candidate


@router.get("/drafts")
def list_drafts(
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    category: list[str] | None = Query(None, description="id жанра, можно несколько"),
    mode: Mode | None = None,
    state: DraftState | None = None,
):
    """Черновик очереди по убыванию скора: причины и части скоринга приходят вместе со строкой."""
    where, params = [], {"limit": limit, "offset": offset}
    if category:
        where.append(
            "EXISTS (SELECT 1 FROM game_categories gc WHERE gc.package_name = d.package_name"
            " AND gc.category_id = ANY(%(cats)s))"
        )
        params["cats"] = [c.lower() for c in category]
    if mode:
        where.append("d.mode = %(mode)s")
        params["mode"] = mode
    if state:
        where.append("d.state = %(state)s")
        params["state"] = state
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db.connection() as conn:
        rows = conn.execute(
            f"""SELECT {_DRAFT_COLUMNS}, count(*) OVER() AS _total
                FROM analysis_drafts d JOIN games g ON g.package_name = d.package_name
                {clause}
                ORDER BY d.score DESC NULLS LAST, d.package_name
                LIMIT %(limit)s OFFSET %(offset)s""",
            params,
        ).fetchall()
        total = _strip_total(rows)
        if total is None:
            total = (
                conn.execute(
                    f"SELECT count(*) AS n FROM analysis_drafts d JOIN games g ON g.package_name = d.package_name {clause}",
                    params,
                ).fetchone()["n"]
                if offset
                else 0
            )
    for row in rows:
        # Число тайтлов издателя живёт в частях скоринга: поднимаем его в строку,
        # чтобы карточка кандидата не разбирала json в браузере.
        row["titles_by_publisher"] = (row["score_parts"] or {}).get("titles_by_publisher")
    return {"total": total, "limit": limit, "offset": offset, "items": rows}


@router.post("/drafts:rebuild")
def rebuild_drafts(body: RebuildBody | None = Body(None)):
    """Пересчитать кандидатов. Решения владельца (approved/dismissed) не трогаются."""
    payload = body or RebuildBody()
    with db.connection() as conn:
        written = drafts.rebuild(conn, mode=payload.mode, limit=payload.limit)
    return {"rebuilt": written, "mode": payload.mode}


@router.post("/approve")
def approve_drafts(body: ApproveBody):
    """Утвердить кандидатов: строка черновика уходит в очередь через `queue.enqueue`."""
    with db.connection() as conn:
        items = drafts.approve(conn, body.packages, body.mode)
    created = sum(1 for item in items if item["result"] == "approved")
    return {"created": created, "mode": body.mode, "items": items}


@router.post("/dismiss")
def dismiss_draft(body: DismissBody):
    """Отклонить кандидата: причина дописывается в reasons, строка уходит из предложенных."""
    with db.connection() as conn:
        row = drafts.dismiss(conn, body.package, body.mode, body.reason)
    return {"dismissed": 1 if row else 0, "draft": row}


@router.post("/jobs", status_code=201)
def create_job(body: EnqueueBody):
    """Поставить игру в очередь разбора.

    404 — игры нет в каталоге, 409 — мультиплеер или уже открытая задача.
    """
    with db.connection() as conn:
        try:
            job = queue.enqueue(conn, body.package_name, body.mode, origin="manual", priority=body.priority)
        except queue.UnknownGameError as exc:
            raise HTTPException(404, f"игры нет в каталоге: {exc.package_name}") from None
        except queue.MultiplayerGameError as exc:
            raise HTTPException(
                409,
                {"code": "multiplayer_game", "package_name": exc.package_name, "tags": exc.tags},
            ) from None
        except queue.DuplicateJobError as exc:
            raise HTTPException(
                409,
                {
                    "code": "duplicate_job",
                    "package_name": exc.package_name,
                    "mode": exc.mode,
                    "job_id": exc.job_id,
                },
            ) from None
        row = _job_row(conn, job["id"])
    return row


@router.get("/jobs")
def list_jobs(
    status: JobStatus | None = None,
    mode: Mode | None = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """Очередь разбора: сначала то, что идёт сейчас, потом по приоритету."""
    where, params = [], {"limit": limit, "offset": offset}
    if status:
        where.append("j.status = %(status)s")
        params["status"] = status
    if mode:
        where.append("j.mode = %(mode)s")
        params["mode"] = mode
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db.connection() as conn:
        rows = conn.execute(
            f"""SELECT {_JOB_COLUMNS}, count(*) OVER() AS _total
                FROM analysis_jobs j LEFT JOIN games g ON g.package_name = j.package_name
                {clause}
                ORDER BY (j.status = 'running') DESC, j.priority DESC, j.id
                LIMIT %(limit)s OFFSET %(offset)s""",
            params,
        ).fetchall()
        total = _strip_total(rows)
        if total is None:
            total = (
                conn.execute(f"SELECT count(*) AS n FROM analysis_jobs j {clause}", params).fetchone()["n"]
                if offset
                else 0
            )
    return {"total": total, "limit": limit, "offset": offset, "items": rows}


@router.post("/jobs/{job_id}:cancel")
def cancel_job(job_id: int):
    """Снять задачу с очереди или с устройства."""
    with db.connection() as conn:
        job = queue.cancel(conn, job_id)
        if job is None:
            current = conn.execute(
                "SELECT id, status FROM analysis_jobs WHERE id = %(id)s", {"id": job_id}
            ).fetchone()
            if current is None:
                raise HTTPException(404, f"задача {job_id} не найдена")
            raise HTTPException(
                409, {"code": "job_not_cancellable", "job_id": job_id, "status": current["status"]}
            )
        row = _job_row(conn, job_id)
    return row


@router.post("/jobs/{job_id}:retry")
def retry_job(job_id: int):
    """Вернуть задачу в очередь. `skipped` (вердикт гейта) и `done` не перезапускаются."""
    with db.connection() as conn:
        try:
            job = queue.retry(conn, job_id)
        except queue.JobNotRetryableError as exc:
            raise HTTPException(
                409, {"code": "job_not_retryable", "job_id": exc.job_id, "status": exc.status}
            ) from None
        except queue.DuplicateJobError as exc:
            raise HTTPException(
                409,
                {
                    "code": "duplicate_job",
                    "package_name": exc.package_name,
                    "mode": exc.mode,
                    "job_id": exc.job_id,
                },
            ) from None
        if job is None:
            raise HTTPException(404, f"задача {job_id} не найдена")
        row = _job_row(conn, job_id)
    return row


@router.get("/results")
def list_results(
    mechanic: str | None = None,
    max_mvp_days: int | None = Query(None, ge=0),
    min_coverage: int | None = Query(None, ge=0, le=100),
    ad_format: str | None = None,
    taxonomy: str | None = None,
    since_id: int | None = Query(None, ge=0, description="только разборы с id больше этого"),
    sort: ResultSort = "created",
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """Портфель: последний разбор по игре и режиму, включая частичные.

    `v_analysis_latest` отдаёт только `ok`, поэтому последняя строка берётся из
    `analysis_results` напрямую: частичный разбор помечен своим `status` и виден
    в портфеле. `since_id` отдаёт ленту новых разборов для уведомлений.
    """
    where, params = [_LATEST_RESULT], {"limit": limit, "offset": offset}
    if mechanic:
        where.append("r.mechanic_tags @> ARRAY[%(mechanic)s]")
        params["mechanic"] = mechanic
    if max_mvp_days is not None:
        where.append("r.mvp_person_days IS NOT NULL AND r.mvp_person_days <= %(max_days)s")
        params["max_days"] = max_mvp_days
    if min_coverage is not None:
        where.append("r.coverage_percent >= %(min_coverage)s")
        params["min_coverage"] = min_coverage
    if ad_format:
        where.append("r.ad_formats @> ARRAY[%(ad_format)s]")
        params["ad_format"] = ad_format
    if taxonomy:
        # Разборы разных релизов таксономии сравнивать нельзя: набор slug'ов меняется.
        where.append("r.taxonomy_version = %(taxonomy)s")
        params["taxonomy"] = taxonomy
    if since_id is not None:
        where.append("r.id > %(since_id)s")
        params["since_id"] = since_id
    clause = "WHERE " + " AND ".join(where)
    column, direction = RESULT_SORTS[sort]
    with db.connection() as conn:
        rows = conn.execute(
            f"""SELECT {_RESULT_COLUMNS}, count(*) OVER() AS _total
                FROM analysis_results r JOIN games g ON g.package_name = r.package_name
                {clause}
                ORDER BY {column} {direction} NULLS LAST, r.id DESC
                LIMIT %(limit)s OFFSET %(offset)s""",
            params,
        ).fetchall()
        total = _strip_total(rows)
        if total is None:
            total = (
                conn.execute(
                    f"""SELECT count(*) AS n FROM analysis_results r
                        JOIN games g ON g.package_name = r.package_name {clause}""",
                    params,
                ).fetchone()["n"]
                if offset
                else 0
            )
    return {"total": total, "limit": limit, "offset": offset, "items": rows}


@router.get("/results/{result_id}")
def get_result(result_id: int):
    """Полный пакет разбора вместе со списком улик."""
    with db.connection() as conn:
        row = conn.execute(
            f"""SELECT {_RESULT_COLUMNS} FROM analysis_results r
                LEFT JOIN games g ON g.package_name = r.package_name
                WHERE r.id = %(id)s""",
            {"id": result_id},
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"разбор {result_id} не найден")
        row["evidence"] = conn.execute(
            """SELECT id, evidence_id, kind, ordinal, path, caption, claim_count, suppressed, suppress_reason
               FROM analysis_evidence WHERE result_id = %(id)s ORDER BY ordinal, id""",
            {"id": result_id},
        ).fetchall()
    return row


@router.get("/results/{result_id}/evidence/{evidence_id}")
def get_evidence(result_id: int, evidence_id: str):
    """Отдать файл улики из каталога сессии задачи.

    Подавленная улика — 410, а не 404: файл не записан намеренно (личные данные
    на экране), и UI показывает заглушку с причиной, а не «маршрут не найден».
    """
    with db.connection() as conn:
        row = conn.execute(
            """SELECT e.path, e.kind, e.suppressed, e.suppress_reason, r.job_id
               FROM analysis_evidence e JOIN analysis_results r ON r.id = e.result_id
               WHERE e.result_id = %(rid)s AND e.evidence_id = %(eid)s""",
            {"rid": result_id, "eid": evidence_id},
        ).fetchone()
    if row is None:
        raise HTTPException(404, f"улика {evidence_id} не найдена")
    if row["suppressed"]:
        reason = row["suppress_reason"] or "причина не записана"
        raise HTTPException(410, f"кадр скрыт: {reason}")
    if not row["path"]:
        raise HTTPException(404, f"у улики {evidence_id} нет файла")
    path = _evidence_file(row["job_id"], row["path"])
    if not path.is_file():
        raise HTTPException(404, f"файл улики {evidence_id} не найден")
    return FileResponse(path)


@router.get("/devices")
def list_devices():
    with db.connection() as conn:
        return conn.execute(
            f"""SELECT {_DEVICE_COLUMNS} FROM analysis_devices
                ORDER BY (status = 'busy') DESC, (status = 'quarantine') DESC, serial"""
        ).fetchall()


@router.post("/devices/{serial}:reset")
def reset_device(serial: str):
    """Освободить устройство: снимаем резерв и карантин, `last_seen_at` не трогаем."""
    with db.connection() as conn:
        row = conn.execute(
            f"""UPDATE analysis_devices SET status = 'free', job_id = NULL
                WHERE serial = %(serial)s RETURNING {_DEVICE_COLUMNS}""",
            {"serial": serial},
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"устройство {serial} не найдено")
    return row


@router.get("/taxonomy")
def list_taxonomy():
    """Релизы таксономии: портфель сравним только внутри одного релиза."""
    with db.connection() as conn:
        return conn.execute(
            """SELECT version, released_at, note, tag_ids, tag_count FROM taxonomy_releases
               ORDER BY released_at DESC, version DESC"""
        ).fetchall()


@router.get("/taxonomy/tags")
def list_taxonomy_tags(status: TagStatus | None = Query(None, description="approved | proposed | retired")):
    """Теги механик: без них `taxonomy:release {include[]}` нечем собрать.

    Предложенные агентом slug'и лежат здесь же со статусом `proposed` и в релиз не
    попадают, пока владелец не назовёт их в `include`.
    """
    with db.connection() as conn:
        return conn.execute(
            """SELECT id, name, definition, parent_id, aliases, status, proposed_by_result_id,
                      created_at, approved_at
               FROM mechanic_tags
               WHERE %(status)s::text IS NULL OR status = %(status)s
               ORDER BY CASE status WHEN 'proposed' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, id""",
            {"status": status},
        ).fetchall()


def _next_version(conn) -> str:
    """Следующая версия релиза: 2026.12 → 2026.12.1 → 2026.12.2."""
    return taxonomy.next_version(conn)


@router.post("/taxonomy:release")
def release_taxonomy(body: ReleaseBody):
    """Утвердить предложенные агентом slug'и и выпустить новый релиз таксономии.

    Живые задачи доигрывают на закреплённой `taxonomy_version`: иначе портфель
    перестаёт быть сравнимым.
    """
    with db.connection() as conn:
        if body.include:
            known = {
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM mechanic_tags WHERE id = ANY(%(ids)s)", {"ids": body.include}
                ).fetchall()
            }
            unknown = [slug for slug in body.include if slug not in known]
            if unknown:
                raise HTTPException(400, {"code": "unknown_tags", "tags": unknown})
            conn.execute(
                """UPDATE mechanic_tags SET status = 'approved', approved_at = coalesce(approved_at, now())
                   WHERE id = ANY(%(ids)s) AND status <> 'approved'""",
                {"ids": body.include},
            )
        version = body.version or _next_version(conn)
        row = conn.execute(
            """INSERT INTO taxonomy_releases(version, note, tag_ids, tag_count)
               SELECT %(version)s, %(note)s,
                      coalesce(array_agg(id ORDER BY id) FILTER (WHERE status = 'approved'), '{}'),
                      (count(*) FILTER (WHERE status = 'approved'))::int
               FROM mechanic_tags
               ON CONFLICT (version) DO NOTHING
               RETURNING version, released_at, note, tag_ids, tag_count""",
            {"version": version, "note": body.note},
        ).fetchone()
        if row is None:
            raise HTTPException(409, {"code": "taxonomy_release_exists", "version": version})
    return row


@router.get("/control")
def get_control():
    """Рубильник очереди: строка в БД плюс файл HALT, который работает и без API."""
    with db.connection() as conn:
        return analysis_live.control_state(conn)


@router.post("/control")
def set_control(body: ControlBody):
    with db.connection() as conn:
        conn.execute(
            """INSERT INTO analysis_control (id, paused, note, updated_at)
               VALUES (true, %(paused)s, %(note)s, now())
               ON CONFLICT (id) DO UPDATE
                  SET paused = EXCLUDED.paused,
                      note = coalesce(EXCLUDED.note, analysis_control.note),
                      updated_at = now()""",
            {"paused": body.paused, "note": body.note},
        )
        return analysis_live.control_state(conn)


@router.get("/stream")
def analysis_stream(frames: int | None = Query(None, ge=1, le=1000, description="ограничить число кадров")):
    """Поток событий разбора: событие `analysis`, тик `settings.analysis_tick_sec`.

    Тик 5 с, а не 1,5 с монитора обхода: задача идёт 5–25 минут, и полуторный
    тик — это сотни лишних агрегат-запросов в час на числа, меняющиеся дважды.
    """
    tick = settings.analysis_tick_sec

    def generate():
        left = frames
        while left is None or left > 0:
            try:
                yield sse_frame("analysis", analysis_live.build_snapshot())
            except Exception as exc:  # кадр не должен рвать соединение
                log.warning("analysis frame failed: %s", exc)
                yield sse_frame("error", {"error": f"{type(exc).__name__}: {exc}"})
            if left is not None:
                left -= 1
                if left <= 0:
                    return
            time.sleep(tick)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
