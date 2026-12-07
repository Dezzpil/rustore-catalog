"""Research API shared by the catalog UI and research agents."""

import base64
import binascii
import hashlib
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import db, research as store
from .origin import same_origin

router = APIRouter(prefix="/api/researches", tags=["research"], dependencies=[Depends(same_origin)])

Package = Annotated[str, StringConstraints(max_length=255, pattern=store.PACKAGE)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10_000)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Create(Input):
    package: Package | None = None
    genres: list[str] = Field(default_factory=list, max_length=15)


class Candidate(Input):
    package: Package
    note: Note


class Shortlist(Input):
    candidates: list[Candidate] = Field(min_length=1, max_length=5)
    exclusions: list[Candidate] = Field(default_factory=list)


# Artwork embedded by the browser comes from the same public RuStore CDN as catalog cards.
ImageUrl = Annotated[str, StringConstraints(pattern=r"^https://static\.rustore\.ru/", max_length=2048)]


class Screenshot(Input):
    url: ImageUrl


class Preview(Input):
    icon_url: ImageUrl | None = None
    screenshots: list[Screenshot] = Field(default_factory=list, max_length=3)
    monthly_downloads: int | None = Field(default=None, ge=0)
    file_size: int | None = Field(default=None, ge=0)
    age_rating: str | None = Field(default=None, max_length=20)
    rating_avg: float | None = Field(default=None, ge=0, le=5)
    rating_votes: int | None = Field(default=None, ge=0)


class CardMedia(Input):
    package: Package
    preview: Preview


class MediaBatch(Input):
    items: list[CardMedia] = Field(min_length=1, max_length=500)


class Recommendation(Input):
    package: Package
    name: Note
    preview: Preview | None = None


class UnresolvedRecommendation(Input):
    position: int = Field(ge=1)
    name: Note
    note: Note


class Observation(Input):
    package: Package
    status: Literal["found", "empty", "no_section", "unavailable"]
    source: Literal["web", "android"]
    note: Note
    asset_id: int | None = None
    preview: Preview | None = None
    recommendations: list[Recommendation] = Field(default_factory=list, max_length=1000)
    unresolved: list[UnresolvedRecommendation] = Field(default_factory=list, max_length=1000)


class Relation(Input):
    candidate: Package
    package: Package
    relation: Literal["clone", "analog", "uncertain", "unrelated"]
    note: Note


class RelationReview(Relation):
    previous_relation: Literal["clone", "analog", "uncertain", "unrelated"]
    previous_note: Note


class Selection(Input):
    package: Package


class AnalysisScope(Input):
    analogs: list[Package] = Field(default_factory=list, max_length=10)
    limit: Literal[5, 10] = 5
    packages: list[Package] | None = None


class FinishDeep(Input):
    gaps: Note | None = None


class Upload(Input):
    mime: Literal["image/png", "image/jpeg", "image/webp"]
    tool: Literal["rustore", "comfyui", "model", "blender-foucalt", "blender-local"]
    caption: Note
    base64_data: str = Field(max_length=14_000_000)


class Concept(Input):
    title: Note
    description: Note
    asset_ids: list[int] = Field(min_length=1, max_length=12)


class Report(Input):
    overview: Note
    mechanics: Note
    mechanic_variations: Note
    common_mechanics: Note
    visuals: Note
    screens: Note
    ads: Note
    weaknesses: Note
    missing: Note
    differentiators: Note
    keep: Note
    improve: Note
    concepts: list[Concept] = Field(min_length=2, max_length=3)
    result_ids: list[int] = Field(default_factory=list)


def _run(conn, research_id, *stages):
    row = conn.execute(
        "SELECT * FROM researches WHERE id=%s" + (" FOR UPDATE" if stages else ""), (research_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Исследование не найдено")
    if stages and row["stage"] not in stages:
        raise HTTPException(409, f"Действие недоступно на этапе {row['stage']}")
    return row


def _stage(conn, research_id, stage):
    conn.execute("UPDATE researches SET stage=%s WHERE id=%s", (stage, research_id))


def _asset(conn, research_id, asset_id, *, rustore):
    row = conn.execute(
        "SELECT id, tool FROM research_assets WHERE research_id=%s AND id=%s", (research_id, asset_id),
    ).fetchone()
    if not row or (row["tool"] == "rustore") != rustore:
        raise HTTPException(422, "Материал не найден в исследовании или не подходит для этапа")


def _detail(conn, run):
    research_id = run["id"]
    games, cards, candidates = store.get_graph(conn, research_id)
    by_package = {game["package"]: game["card"] for game in games}
    for candidate in candidates:
        candidate["ranked_analogs"] = store.ranked_analogs(candidate, by_package)
    targets = conn.execute(store.TARGETS, (research_id,)).fetchall()
    return {
        **store.summary(run, candidates, targets),
        "games": games, "cards": cards, "candidates": candidates, "targets": targets,
        "events": conn.execute(
            "SELECT id,kind,detail,created_at FROM research_events WHERE research_id=%s ORDER BY id", (research_id,),
        ).fetchall(),
        "assets": conn.execute(
            "SELECT id,caption,tool FROM research_assets WHERE research_id=%s ORDER BY id", (research_id,),
        ).fetchall(),
        "reports": conn.execute(
            "SELECT id,content,created_at FROM research_reports WHERE research_id=%s ORDER BY id DESC", (research_id,),
        ).fetchall(),
    }


@router.get("")
def list_researches():
    with db.connection() as conn:
        runs = conn.execute("SELECT * FROM researches ORDER BY updated_at DESC,id DESC").fetchall()
        rows = []
        for run in runs:
            _, _, candidates = store.get_graph(conn, run["id"], candidates_only=True)
            targets = conn.execute(store.TARGETS, (run["id"],)).fetchall()
            row = store.summary(run, candidates, targets)
            row["source_name"] = next((c["card"]["name"] for c in candidates if c["package"] == run["seed_package"]), None)
            rows.append(row)
        return sorted(rows, key=lambda row: (row["updated_at"], row["id"]), reverse=True)


@router.post("", status_code=201)
def create_research(body: Create):
    if body.package and body.genres:
        raise HTTPException(422, "Укажите игру или жанры")
    genres = [] if body.package else sorted(set(body.genres or ["puzzle"]))
    with db.connection() as conn:
        if body.package:
            card = store.catalog(conn, body.package)
            if not card:
                raise HTTPException(404, "Игры нет в каталоге")
            title, stage = card["name"], "collect"
        else:
            categories = conn.execute(
                "SELECT id,name FROM categories WHERE id=ANY(%s) ORDER BY name", (genres,),
            ).fetchall()
            if len(categories) != len(genres):
                raise HTTPException(422, "Неизвестный жанр")
            title, stage = " + ".join(row["name"] or row["id"] for row in categories), "shortlist"
        run = conn.execute(
            "INSERT INTO researches(title,genres,seed_package,stage) VALUES (%s,%s,%s,%s) RETURNING *",
            (title, genres, body.package, stage),
        ).fetchone()
        research_id = run["id"]
        if body.package:
            rows = [(card, "seed", [], "Исследование начато из карточки игры")]
        else:
            cards = conn.execute(
                store.CATALOG + """ WHERE NOT EXISTS (
                    SELECT 1 FROM unnest(%s::text[]) requested(id)
                    WHERE NOT EXISTS (
                        SELECT 1 FROM game_categories gc
                        WHERE gc.package_name=g.package_name AND gc.category_id=requested.id
                    ) AND g.main_category IS DISTINCT FROM requested.id
                ) ORDER BY g.monthly_downloads DESC NULLS LAST, g.package_name""",
                (genres,),
            ).fetchall()
            rows = [(card, *store.eligibility(card), None) for card in cards]
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO research_games(research_id,package,card,eligibility,reasons,candidate_note)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                [(research_id, card["package"], Jsonb(card), status, reasons, note)
                 for card, status, reasons, note in rows],
            )
        store.event(conn, research_id, "created", {"genres": genres, "package": body.package, "snapshot_size": len(rows)})
        return {"id": research_id}


@router.get("/{research_id}")
def get_research(research_id: int):
    with db.connection() as conn:
        return _detail(conn, _run(conn, research_id))


@router.post("/{research_id}/shortlist")
def save_shortlist(research_id: int, body: Shortlist):
    with db.connection() as conn:
        _run(conn, research_id, "shortlist")
        packages = [item.package for item in [*body.candidates, *body.exclusions]]
        if len(set(packages)) != len(packages):
            raise HTTPException(422, "Игра указана несколько раз")
        eligible = conn.execute(
            "SELECT package FROM research_games WHERE research_id=%s AND eligibility='eligible'", (research_id,),
        ).fetchall()
        if not set(packages) <= {r["package"] for r in eligible}:
            raise HTTPException(422, "Игра не прошла фильтры исходной выборки")
        for item in body.exclusions:
            conn.execute(
                "UPDATE research_games SET eligibility='excluded',reasons=%s WHERE research_id=%s AND package=%s",
                ([item.note], research_id, item.package),
            )
        for item in body.candidates:
            conn.execute(
                "UPDATE research_games SET candidate_note=%s WHERE research_id=%s AND package=%s",
                (item.note, research_id, item.package),
            )
        _stage(conn, research_id, "collect")
        store.event(conn, research_id, "shortlist", body.model_dump())
        return {"saved": True}


@router.post("/{research_id}/cards")
def save_card(research_id: int, body: Observation):
    with db.connection() as conn:
        _run(conn, research_id, "collect")
        _, _, candidates = store.get_graph(conn, research_id)
        scope = {pkg for c in candidates for pkg in c["checked"] + c["pending"]}
        if body.package not in scope:
            raise HTTPException(422, "Карточки нет в очереди обхода")
        packages = list(dict.fromkeys(r.package for r in body.recommendations if r.package != body.package))
        if bool(packages or body.unresolved) != (body.status == "found"):
            raise HTTPException(422, "Список рекомендаций не соответствует статусу")
        if body.asset_id:
            _asset(conn, research_id, body.asset_id, rustore=True)
        if body.preview:
            store.enrich_card(conn, research_id, body.package, body.preview.model_dump(exclude_unset=True))
        for row in body.recommendations:
            if row.package in packages:
                store.add_discovered(conn, research_id, row.package, row.name)
                if row.preview:
                    store.enrich_card(conn, research_id, row.package, row.preview.model_dump(exclude_unset=True))
        changed = conn.execute(
            """INSERT INTO research_cards AS c
               (research_id,package,status,source,note,asset_id,recommendations,unresolved)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (research_id,package) DO UPDATE SET status=EXCLUDED.status,
               source=EXCLUDED.source,note=EXCLUDED.note,asset_id=EXCLUDED.asset_id,
               recommendations=EXCLUDED.recommendations,unresolved=EXCLUDED.unresolved,observed_at=clock_timestamp()
               WHERE (c.status,c.source,c.note,c.asset_id,c.recommendations,c.unresolved) IS DISTINCT FROM
                     (EXCLUDED.status,EXCLUDED.source,EXCLUDED.note,EXCLUDED.asset_id,EXCLUDED.recommendations,EXCLUDED.unresolved)
               RETURNING package""",
            (research_id, body.package, body.status, body.source, body.note, body.asset_id, packages,
             Jsonb([entry.model_dump() for entry in body.unresolved])),
        ).fetchone()
        if changed:
            store.event(conn, research_id, "card", body.model_dump(exclude={"preview": True, "recommendations": {"__all__": {"preview"}}}))
        return {"saved": True}


@router.post("/{research_id}/media")
def save_media(research_id: int, body: MediaBatch):
    with db.connection() as conn:
        _run(conn, research_id, "collect", "choose", "deep", "idea", "complete")
        count = sum(store.enrich_card(conn, research_id, item.package, item.preview.model_dump(exclude_unset=True))
                    for item in body.items)
        if count:
            store.event(conn, research_id, "media", {"cards": count})
        return {"updated": count}


@router.post("/{research_id}/relations")
def save_relation(research_id: int, body: Relation):
    with db.connection() as conn:
        _run(conn, research_id, "collect")
        _, _, candidates = store.get_graph(conn, research_id)
        candidate = next((c for c in candidates if c["package"] == body.candidate), None)
        if not candidate or body.package not in candidate["unchecked"] + [r["package"] for r in candidate["classified"]]:
            raise HTTPException(422, "Игра не встречалась в рекомендациях кандидата")
        hand_review = conn.execute(
            """SELECT 1 FROM research_events WHERE research_id=%s AND kind='relation_reviewed'
               AND detail->>'candidate'=%s AND detail->>'package'=%s LIMIT 1""",
            (research_id, body.candidate, body.package),
        ).fetchone()
        if hand_review:
            return {"saved": False, "preserved_review": True}
        changed = conn.execute(
            """INSERT INTO research_relations AS r (research_id,candidate,package,relation,note)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (research_id,candidate,package) DO UPDATE SET relation=EXCLUDED.relation,note=EXCLUDED.note
               WHERE (r.relation,r.note) IS DISTINCT FROM (EXCLUDED.relation,EXCLUDED.note) RETURNING package""",
            (research_id, body.candidate, body.package, body.relation, body.note),
        ).fetchone()
        if changed:
            store.event(conn, research_id, "relation", body.model_dump())
        return {"saved": True}


def _require_analysis_idle(conn, research_id):
    if not store.lock_analysis_scope(conn, research_id) or conn.execute(
        "SELECT 1 FROM analysis_jobs WHERE research_id=%s AND status='running' LIMIT 1", (research_id,),
    ).fetchone():
        raise HTTPException(409, "Дождитесь завершения активного разбора")


@router.post("/{research_id}/review-relation")
def review_relation(research_id: int, body: RelationReview):
    with db.connection() as conn:
        run = _run(conn, research_id, "collect", "choose", "deep")
        if run["stage"] == "deep":
            _require_analysis_idle(conn, research_id)
            if run["analysis_scope_confirmed"] and any(t["job_id"] for t in conn.execute(store.TARGETS, (research_id,))):
                raise HTTPException(409, "Правка доступна до создания задач глубокого анализа")
        _, _, candidates = store.get_graph(conn, research_id)
        candidate = next((c for c in candidates if c["package"] == body.candidate), None)
        current = next((r for r in candidate["classified"] if r["package"] == body.package), None) if candidate else None
        if not current:
            raise HTTPException(404, "Оценка сходства не найдена")
        if (current["relation"], current["note"]) != (body.previous_relation, body.previous_note):
            raise HTTPException(409, "Оценка уже изменилась. Откройте её заново.")
        if (current["relation"], current["note"]) == (body.relation, body.note):
            return {"stage": run["stage"]}
        conn.execute(
            """UPDATE research_relations SET relation=%s,note=%s
               WHERE research_id=%s AND candidate=%s AND package=%s""",
            (body.relation, body.note, research_id, body.candidate, body.package),
        )
        _, _, updated = store.get_graph(conn, research_id)
        stage = run["stage"]
        reopened = stage != "collect" and any(c["pending"] or c["unchecked"] for c in updated)
        if reopened:
            stage = "collect"
            store.replace_targets(conn, research_id, [])
            conn.execute(
                "UPDATE researches SET stage=%s,selected_package=NULL,analysis_scope_confirmed=false WHERE id=%s",
                (stage, research_id),
            )
        elif stage == "deep" and current["relation"] != body.relation:
            selected = next(c for c in updated if c["package"] == run["selected_package"])
            store.replace_targets(conn, research_id, store.target_packages(selected))
            conn.execute("UPDATE researches SET analysis_scope_confirmed=false WHERE id=%s", (research_id,))
        store.event(conn, research_id, "relation_reviewed", {**body.model_dump(), "stage": stage})
        return {"stage": stage}


@router.post("/{research_id}/finish-collection")
def finish_collection(research_id: int):
    with db.connection() as conn:
        _run(conn, research_id, "collect")
        _, _, candidates = store.get_graph(conn, research_id)
        if not candidates or any(c["pending"] or c["unchecked"] for c in candidates):
            raise HTTPException(409, "Остались карточки для обхода или классификации")
        _stage(conn, research_id, "choose")
        store.event(conn, research_id, "collection_finished", {
            "ranking": [{"package": c["package"], "counts": c["counts"], "gaps": c["gaps"]} for c in candidates],
        })
        return {"saved": True}


@router.post("/{research_id}/select")
def select(research_id: int, body: Selection):
    with db.connection() as conn:
        _run(conn, research_id, "choose")
        _, _, candidates = store.get_graph(conn, research_id)
        selected = next((c for c in candidates if c["package"] == body.package), None)
        if not selected:
            raise HTTPException(422, "Игру можно выбрать только из списка кандидатов")
        conn.execute(
            "UPDATE researches SET selected_package=%s,stage='deep',analysis_scope_confirmed=false WHERE id=%s",
            (body.package, research_id),
        )
        store.event(conn, research_id, "selected", {"package": body.package})
        return {"saved": True}


@router.post("/{research_id}/analysis-scope")
def confirm_analysis_scope(research_id: int, body: AnalysisScope):
    with db.connection() as conn:
        run = _run(conn, research_id, "deep")
        _require_analysis_idle(conn, research_id)
        games, _, candidates = store.get_graph(conn, research_id)
        selected = next(c for c in candidates if c["package"] == run["selected_package"])
        eligible = store.ranked_analogs(selected, {game["package"]: game["card"] for game in games})
        clones = [row["package"] for row in selected["classified"] if row["relation"] == "clone"]
        if body.packages is not None:
            # Явный список игр в порядке анализа: клоны в нём разбираются сканом,
            # а не глубоким разбором, — но владелец решил, что они тоже нужны.
            allowed = {selected["package"], *clones, *eligible}
            unknown = [package for package in body.packages if package not in allowed]
            if unknown:
                raise HTTPException(
                    422, f"В списке есть игры вне исследованного набора: {', '.join(unknown)}"
                )
            packages = list(dict.fromkeys(body.packages))
        else:
            requested = set(body.analogs)
            if len(requested) > body.limit:
                raise HTTPException(422, f"Можно выбрать не более {body.limit} аналогов")
            if len(requested) != len(body.analogs) or not requested.issubset(eligible):
                raise HTTPException(422, "Можно выбрать только близкие аналоги из исследованного списка")
            packages = [selected["package"], *(pkg for pkg in eligible if pkg in requested)]
        current = conn.execute(store.TARGETS, (research_id,)).fetchall()
        if run["analysis_scope_confirmed"] and [t["package"] for t in current] == packages:
            return {"saved": True}
        store.replace_targets(conn, research_id, packages)
        conn.execute("UPDATE researches SET analysis_scope_confirmed=true WHERE id=%s", (research_id,))
        store.event(conn, research_id, "analysis_scope_confirmed", {
            "targets": packages, "analog_limit": body.limit,
            "excluded_analogs": sorted(set(eligible) - set(packages)),
            "excluded_clones": sorted(set(clones) - set(packages)),
        })
        return {"saved": True}


@router.post("/{research_id}/finish-deep")
def finish_deep(research_id: int, body: FinishDeep):
    with db.connection() as conn:
        run = _run(conn, research_id, "deep")
        if not run["analysis_scope_confirmed"]:
            raise HTTPException(409, "Подтвердите список игр для глубокого анализа")
        _require_analysis_idle(conn, research_id)
        targets = conn.execute(store.TARGETS, (research_id,)).fetchall()
        pending = [t["package"] for t in targets if not store.done(t)]
        if pending and not body.gaps:
            raise HTTPException(409, "Укажите причину завершения с пробелами")
        conn.execute(
            """UPDATE analysis_jobs SET status='cancelled',finished_at=now(),updated_at=now(),
                   error='Исследование завершено с пробелами'
               WHERE research_id=%s AND status='pending'""", (research_id,),
        )
        _stage(conn, research_id, "idea")
        store.event(conn, research_id, "deep_finished", {"gaps": body.gaps, "incomplete": pending})
        return {"saved": True}


@router.post("/{research_id}/assets", status_code=201)
def save_asset(research_id: int, body: Upload):
    try:
        data = base64.b64decode(body.base64_data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "Неверная кодировка изображения") from None
    valid = {
        "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": data.startswith(b"\xff\xd8\xff"),
        "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP",
    }
    if not valid[body.mime] or len(data) > 10 * 1024 * 1024:
        raise HTTPException(422, "Неверный формат или файл больше 10 МиБ")
    stages = ("collect",) if body.tool == "rustore" else ("idea", "complete")
    with db.connection() as conn:
        _run(conn, research_id, *stages)
        row = conn.execute(
            """INSERT INTO research_assets (research_id,mime,tool,caption,digest,data) VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT DO NOTHING RETURNING id""",
            (research_id, body.mime, body.tool, body.caption, hashlib.sha256(data).hexdigest(), data),
        ).fetchone()
        if row:
            store.event(conn, research_id, "asset", {"id": row["id"], "caption": body.caption, "tool": body.tool})
            return row
        return conn.execute(
            "SELECT id FROM research_assets WHERE research_id=%s AND digest=%s AND tool=%s AND caption=%s",
            (research_id, hashlib.sha256(data).hexdigest(), body.tool, body.caption),
        ).fetchone()


@router.get("/{research_id}/assets/{asset_id}")
def get_asset(research_id: int, asset_id: int):
    with db.connection() as conn:
        row = conn.execute(
            "SELECT mime,data FROM research_assets WHERE research_id=%s AND id=%s", (research_id, asset_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Изображение не найдено")
    return Response(bytes(row["data"]), media_type=row["mime"], headers={"X-Content-Type-Options": "nosniff"})


@router.post("/{research_id}/reports", status_code=201)
def save_report(research_id: int, body: Report):
    with db.connection() as conn:
        _run(conn, research_id, "idea", "complete")
        for asset_id in {asset for concept in body.concepts for asset in concept.asset_ids}:
            _asset(conn, research_id, asset_id, rustore=False)
        valid_results = conn.execute(
            """SELECT r.id FROM analysis_results r JOIN analysis_jobs j ON j.id=r.job_id
               WHERE j.research_id=%s""", (research_id,),
        ).fetchall()
        valid_ids = {row["id"] for row in valid_results}
        if not set(body.result_ids) <= valid_ids or (valid_ids and not body.result_ids):
            raise HTTPException(422, "Укажите результаты этого исследования, на которых основаны выводы")
        content = Jsonb(body.model_dump())
        previous = conn.execute(
            "SELECT id,content=%s AS same FROM research_reports WHERE research_id=%s ORDER BY id DESC LIMIT 1",
            (content, research_id),
        ).fetchone()
        if previous and previous["same"]:
            return {"id": previous["id"]}
        row = conn.execute(
            "INSERT INTO research_reports(research_id,content) VALUES (%s,%s) RETURNING id", (research_id, content),
        ).fetchone()
        _stage(conn, research_id, "complete")
        store.event(conn, research_id, "report", {"id": row["id"]})
        return row


@router.get("/{research_id}/prompts/{phase}", response_class=PlainTextResponse)
def prompt(research_id: int, phase: Literal["shortlist", "collection", "deep", "idea"],
           request: Request, download: bool = False):
    stages = {"shortlist": ("shortlist",), "collection": ("collect",), "deep": ("deep",),
              "idea": ("idea", "complete")}
    with db.connection() as conn:
        run = _run(conn, research_id, *stages[phase])
        if phase == "deep" and not run["analysis_scope_confirmed"]:
            raise HTTPException(409, "Подтвердите список игр для глубокого анализа")
        targets = conn.execute(store.TARGETS, (research_id,)).fetchall() if phase == "deep" else []
    root = request.url_for("get_research", research_id=research_id)
    docs = request.url_for("swagger_ui_html")
    lead = (
        f"Исследование RuStore №{research_id}. Открой {root} и сверяй состояние после каждого шага. "
        f"Схемы запросов: {docs}. Для POST передавай Content-Type: application/json.\n\n"
    )
    instructions = {
        "shortlist": "Из games выбери до пяти eligible с разными основными механиками. Проверь карточки на сервисы и агрегаторы. "
                     "Сохрани {candidates:[{package,note}], exclusions:[{package,note}]} в /shortlist. "
                     "В note объясни привлекательность кандидата либо причину исключения.",
        "collection": "По каждому кандидату обрабатывай pending (карточки) и unchecked (оценки). "
                      "Открой карточку командой python -m rustore_catalog research-card PACKAGE. Если блока «Похожие» нет в вебе, проверь RuStore на подключённом телефоне, в том числе карусель «Возможно, вам понравится» в конце карточки. "
                      "Сохрани все видимые рекомендации по порядку через /cards, исключив рекламные вставки. При использовании вывода команды исключи поле card из POST. "
                      "Используй found, empty, no_section либо unavailable. Добавь источник, пояснение и при наличии "
                      "скриншот блока через /assets (tool rustore). Если пакет не удалось определить, сохрани имя, позицию и причину в unresolved. Сохраняй сходство через /relations: clone — те же "
                      "основные действия, ограничения и условие победы; analog — близкий цикл с заметной вариацией; "
                      "uncertain — мало данных; unrelated — иной цикл. Обосновывай разметку по карточкам. "
                      "Продолжай обход по pending и unchecked до исчерпания, затем POST {} в /finish-collection. "
                      "Сообщи об охвате и остановись до выбора пользователя.",
        "deep": f"Игры в порядке анализа: {', '.join(t['package'] for t in targets)}. Выбрана {run['selected_package']}. Полные клоны исключены на этапе отбора.\n"
                "Владелец разрешает самостоятельно устанавливать на подключённый телефон игры из этого списка прямо из приложения RuStore. "
                "До запуска разбора установи недостающие игры, сверяя пакет по ссылке из исследования. "
                "Если установка требует покупки или входа в аккаунт, зафиксируй причину.\n"
                f"На хосте запусти ANALYSIS_ENABLED=true python -m rustore_catalog research-deep {research_id}. "
                "Команда запускает существующего агента разбора по одной игре на подключённом телефоне. "
                "Сверь targets и результаты: действия, ограничения, механики и вариации, визуальный стиль, "
                "экраны, реклама и связанные кадры. Если есть пропуски, сообщи пользователю причины. "
                "После полного разбора команда откроет этап продуктовой идеи.",
        "idea": "Открой результаты из targets по /api/analysis/results/{result_id}, включая скриншоты. "
                "Свяжи выводы с фактами и отметь пробелы. Подготовь отчёт по схеме Report "
                "и 2–3 оригинальных концепта. Зарисовки сделай через ComfyUI. При его недоступности "
                "используй встроенную генерацию изображений либо Blender на foucalt или локально. "
                "Загрузи картинки через /assets (comfyui, model, blender-foucalt или blender-local), "
                "затем отправь отчёт с result_ids и asset_ids через /reports. "
                "В механиках опиши суть и особенности, в visuals — палитру, стиль, 2D/3D, "
                "качество графики и композицию интерфейса. Фиксируй реально наблюдавшиеся форматы рекламы "
                "и условия показа. По каждому предложению объясни, какие наблюдения его поддерживают.",
    }
    headers = {"Content-Disposition": f'attachment; filename="research-{research_id}-{phase}.txt"'} if download else None
    return PlainTextResponse(lead + instructions[phase] + "\n", headers=headers)
