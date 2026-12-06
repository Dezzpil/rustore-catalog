from __future__ import annotations

import csv
import io
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from . import db
from .gap import review, store, views
from .origin import same_origin

router = APIRouter(prefix="/api/gap", dependencies=[Depends(same_origin)])


@contextmanager
def read_connection():
    with db.connection() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield conn


@contextmanager
def errors():
    try:
        yield
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn) as exc:
        # Раздел гэпа не должен ронять остальные страницы и не должен выглядеть как «нет данных».
        raise HTTPException(503, "Схема гэпа не применена: выполните миграцию 003_gap.sql и перезапустите API") from exc


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ImportInput(Input):
    text: str = Field(min_length=1, max_length=256_000)
    source: str = Field(default="", max_length=2000)
    country: str = Field(default="ru", pattern=r"^[a-z]{2}$")
    lang: str = Field(default="ru", pattern=r"^[a-z]{2}$")


class ImportCreate(ImportInput):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class TaskInput(Input):
    operation: Literal["check", "recompute", "manual_link"]
    app_ids: list[str] | None = Field(default=None, min_length=1, max_length=200)
    package: str | None = Field(default=None, max_length=255)
    relation: Literal["direct_analog", "related", "possible_match"] | None = None
    author: str | None = Field(default=None, max_length=200)
    basis: str | None = Field(default=None, max_length=4000)


class DecisionInput(Input):
    candidate_id: int = Field(gt=0)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    kind: Literal["candidate", "link"]
    verdict: Literal["confirmed", "rejected", "unsure"]
    author: str = Field(min_length=1, max_length=200)
    basis: str = Field(min_length=1, max_length=4000)
    rustore_package: str | None = Field(default=None, max_length=255)
    evidence_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class RefreshInput(Input):
    selected_only: bool = False


class BudgetInput(Input):
    rs_cards: int = Field(default=20, ge=0, le=300)
    search_pages: int = Field(default=1, ge=1, le=3)
    queries_per_candidate: int = Field(default=3, ge=1, le=3)


class StartInput(Input):
    operation: Literal["check", "recompute"] | None = None
    app_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    limit: int | None = Field(default=None, ge=1, le=1000)
    sort: Literal["ratings", "id"] = "ratings"
    order: Literal["asc", "desc"] = "desc"
    budget: BudgetInput | None = None


def filters(
    run_id: int = Query(gt=0), q: str = Query(default="", max_length=200),
    mechanic: str = Query(default="", max_length=100),
    flag: Literal["", "no_exact_match", "only_aggregator", "few_direct_analogs", "functional_difference", "availability_issue"] = "",
    state: Literal["", "found", "not_found_by_search", "unchecked", "complete", "limited", "stale"] = "",
    pick: Literal["", "confirmed", "rejected", "unsure", "unreviewed"] = "",
    sort: Literal["id", "title", "ratings", "score", "confirmed_analogs", "updated_at"] = "id",
    order: Literal["asc", "desc"] = "asc",
):
    return {"run_id": run_id, "q": q, "mechanic": mechanic, "flag": flag, "state": state,
            "pick": pick, "sort": sort, "order": order}


@router.get("/runs")
def list_runs():
    with errors(), read_connection() as conn:
        return {"items": views.runs(conn), "limitations": views.LIMITATIONS}


@router.post("/imports:preview")
def preview_import(payload: ImportInput):
    from .gap import jobs
    with errors():
        return jobs.preview_import(**payload.model_dump())


@router.post("/runs")
def create_run(payload: ImportCreate):
    from .gap import jobs
    with errors(), db.connection() as conn:
        result = jobs.create_import(conn, **payload.model_dump())
        return views.run(conn, result["id"])


@router.get("/candidates")
def list_candidates(params: dict = Depends(filters), limit: int = Query(default=50, ge=1, le=200),
                    offset: int = Query(default=0, ge=0)):
    with errors(), read_connection() as conn:
        run = views.run(conn, params["run_id"])
        rows = views.filtered(views.candidates(conn, params["run_id"]), params)
        taxonomy = run["scope"].get("analog_study", {}).get("taxonomy", {})
        return {"items": rows[offset:offset + limit], "total": len(rows), "summary": views.summary(rows, taxonomy)}


@router.get("/candidates/{candidate_id}")
def candidate(candidate_id: int):
    with errors(), read_connection() as conn:
        return views.dossier(conn, candidate_id)


@router.get("/runs/{run_id}/tasks")
def list_tasks(run_id: int):
    with errors(), read_connection() as conn:
        views.run(conn, run_id)
        return {"items": views.tasks(conn, run_id)}


@router.post("/runs/{run_id}/tasks")
def enqueue(run_id: int, payload: TaskInput):
    from .gap import jobs
    with errors(), db.connection() as conn:
        views.run(conn, run_id)
        return jobs.enqueue(conn, run_id, **payload.model_dump())


@router.get("/runs/{run_id}/progress")
def run_progress(run_id: int):
    with errors(), read_connection() as conn:
        return views.progress(conn, run_id)


@router.post("/runs/{run_id}:start")
def start(run_id: int, payload: StartInput):
    from .gap import jobs
    if payload.operation is None and any(v is not None for v in (payload.app_ids, payload.limit, payload.budget)):
        raise HTTPException(422, "Без операции запускается только обработчик: состав и бюджет не указываются")
    with errors(), db.connection() as conn:
        views.run(conn, run_id)
        launch = jobs.launch(conn, run_id, **payload.model_dump(exclude_none=True)) if payload.operation else None
    # Очередь уже зафиксирована, поэтому обработчик поднимается только после коммита.
    with errors(), db.connection() as conn:
        worker = jobs.spawn_worker(run_id, jobs.worker_state(conn, run_id))
    return {"launch": launch, "worker": worker}


@router.post("/runs/{run_id}:resume")
def resume(run_id: int):
    return _control(run_id, "resume")


@router.post("/runs/{run_id}:cancel")
def cancel(run_id: int):
    return _control(run_id, "cancel")


def _control(run_id, action):
    from .gap import jobs
    with errors(), db.connection() as conn:
        views.run(conn, run_id)
        jobs.control(conn, run_id, action)
        return views.run(conn, run_id)


@router.post("/runs/{run_id}/refresh:preview")
def refresh_preview(run_id: int, payload: RefreshInput):
    from .gap import jobs
    with errors(), read_connection() as conn:
        run = views.run(conn, run_id)
        rows = views.candidates(conn, run_id)
        if payload.selected_only:
            rows = [r for r in rows if r["pick_verdict"] == "confirmed"]
        if not rows:
            raise ValueError("В выбранном срезе нет кандидатов")
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["app_id", "source"])
        sources = {i["app_id"]: i.get("source", "") for i in run["scope"].get("imports", [])}
        source = f"Обновление выборки #{run_id}; исходный срез {run['started_at'].isoformat()}"
        for row in rows:
            writer.writerow([row["gp_app_id"], source + "; " + sources.get(row["gp_app_id"], str(run["sources"]))])
        data = {"text": buffer.getvalue(), "source": source, "country": run["country"], "lang": run["lang"]}
        return {**jobs.preview_import(**data), "input": data}


@router.post("/decisions")
def decision(payload: DecisionInput):
    with errors(), db.connection() as conn:
        row = conn.execute("SELECT run_id FROM gap_candidates WHERE id = %s", (payload.candidate_id,)).fetchone()
        if not row:
            raise LookupError("Кандидат не найден")
        run_id = row["run_id"]
        for key in (f"gap-ui:{run_id}", f"gap-analogs:{run_id}"):
            locked = conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(current_schema() || ':' || %s, 0)) AS ok", (key,)).fetchone()["ok"]
            if not locked:
                raise ValueError("Проверка выполняется; дождитесь результата и перечитайте досье")
        conn.execute("SELECT id FROM gap_candidates WHERE id = %s FOR UPDATE", (payload.candidate_id,))
        current = views.dossier(conn, payload.candidate_id)
        item = current["candidate"]
        if item["revision"] != payload.revision:
            raise ValueError("Досье изменилось; перечитайте его перед сохранением решения")
        if payload.kind == "candidate":
            return store.record_decision(conn, subject_kind="game", subject_key=item["gp_app_id"],
                kind="candidate", verdict=payload.verdict, author=payload.author, basis=payload.basis,
                applies_to={"candidate_id": item["id"], "revision": item["revision"], "observation_id": item["observation_id"]},
                versions=item["rule_versions"])
        if not payload.rustore_package or not payload.evidence_hash:
            raise ValueError("Нужны пакет RuStore и хеш прочитанных оснований")
        return review.apply_review(conn, run_id, {"kind": "link", "gp_app_id": item["gp_app_id"],
            "rustore_package": payload.rustore_package, "evidence_hash": payload.evidence_hash,
            "verdict": payload.verdict, "author": payload.author, "basis": payload.basis})


def _export(params: dict, format: str):
    from .gap import export
    with errors(), read_connection() as conn:
        run = views.run(conn, params["run_id"])
        rows = views.filtered(views.candidates(conn, params["run_id"]), params)
        if len(rows) > 2000:
            raise ValueError("В экспорте больше 2000 кандидатов; сузьте фильтры")
        snapshot = {"generated_at": datetime.now(timezone.utc).isoformat(), "run": run,
            "filters": params, "total": len(rows), "limitations": views.LIMITATIONS,
            "items": [views.dossier(conn, r["id"], rows=rows) for r in rows]}
    body = export.render_html(snapshot) if format == "html" else export.render_csv(snapshot)
    return Response(body, media_type="text/html" if format == "html" else "text/csv",
        headers={"Content-Disposition": f'attachment; filename="gap-{run["id"]}.{format}"',
                 "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/export.html")
def export_html(params: dict = Depends(filters)):
    return _export(params, "html")


@router.get("/export.csv")
def export_csv(params: dict = Depends(filters)):
    return _export(params, "csv")
