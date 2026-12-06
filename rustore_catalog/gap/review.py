"""Ручные профили, решения по связям и подтверждённое объединение карточек."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from . import profiles, store
from .analogs import card_text, study_plan


class ReviewBase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    author: str = Field(min_length=1, max_length=200)
    basis: str = Field(min_length=1, max_length=4000)


class ProfileReview(ReviewBase):
    kind: Literal["profile"]
    observation_id: int = Field(gt=0)
    profile: dict


class LinkReview(ReviewBase):
    kind: Literal["link"]
    gp_app_id: str = Field(min_length=1, max_length=255)
    rustore_package: str = Field(min_length=1, max_length=255)
    verdict: Literal["confirmed", "rejected", "unsure"]
    evidence_hash: str = Field(min_length=64, max_length=64)


class ProductReview(ReviewBase):
    kind: Literal["same_product"]
    left: str = Field(min_length=1, max_length=255)
    right: str = Field(min_length=1, max_length=255)
    verdict: Literal["confirmed", "rejected", "unsure"]


REVIEW = TypeAdapter(Annotated[ProfileReview | LinkReview | ProductReview, Field(discriminator="kind")])


def validate_review(conn, run_id: int, payload: dict) -> dict:
    item = REVIEW.validate_python(payload).model_dump()
    run = conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run_id,)).fetchone()
    if run is None:
        raise ValueError(f"запуск гэпа {run_id} не найден")
    if item["kind"] == "profile":
        study = (run["scope"] or {}).get("analog_study") or study_plan(conn, run_id)
        obs = conn.execute("SELECT * FROM gap_observations WHERE id = %s", (item["observation_id"],)).fetchone()
        if obs is None or not obs["external_id"]:
            raise ValueError("нужно наблюдение конкретной карточки")
        belongs = conn.execute(
            """SELECT 1 FROM gap_candidates WHERE run_id = %(run)s AND observation_id = %(obs)s
               UNION ALL SELECT 1 FROM gap_tasks WHERE run_id = %(run)s AND id = %(task)s
               UNION ALL SELECT 1 FROM gap_observations WHERE id = %(obs)s AND fetch_key = %(local)s""",
            {"run": run_id, "obs": obs["id"], "task": obs["task_id"],
             "local": f"analog-local:{run_id}:{obs['external_id']}"},
        ).fetchone()
        if not belongs:
            raise ValueError("наблюдение не относится к запуску")
        item["profile"] = profiles.validate_profile(item["profile"], study["taxonomy"])
        version = (obs["normalized"] or {}).get("version") or (obs["raw"] or {}).get("versionName") or (obs["raw"] or {}).get("version")
        for field, claim in item["profile"].items():
            if not isinstance(claim, dict) or claim.get("value") is None:
                continue
            for evidence in claim.get("evidence", []):
                source = evidence.get("source")
                if source == "store":
                    if evidence["observation_id"] != obs["id"]:
                        raise ValueError("основание профиля должно ссылаться на выбранную карточку")
                    texts = [v for body in [obs["normalized"], obs["raw"]] if isinstance(body, dict)
                             for v in body.values() if isinstance(v, str)]
                    texts.extend(card_text(obs).get("themes", []))
                    if not any(evidence["quote"] in text for text in texts):
                        raise ValueError("цитата не найдена в карточке")
                elif source == "manual":
                    if version is None or evidence["version"] != version:
                        raise ValueError("версия ручного наблюдения не совпадает с карточкой")
                    checked_at = datetime.fromisoformat(evidence["checked_at"])
                    now = datetime.now(timezone.utc)
                    if checked_at > now or (now - checked_at).days > study["rules"]["max_age_days"]:
                        raise ValueError("ручное наблюдение устарело или датировано будущим")
                elif source == "analysis":
                    row = conn.execute(
                        """SELECT a.* FROM analysis_results a JOIN analysis_evidence e ON e.result_id = a.id
                           WHERE a.id = %s AND a.attempt = %s AND a.package_name = %s
                             AND e.evidence_id = %s AND NOT e.suppressed""",
                        (evidence["result_id"], evidence["attempt"], obs["external_id"], evidence["evidence_id"]),
                    ).fetchone()
                    if (obs["store"] != "rustore" or row is None or evidence["version"] != version
                            or datetime.fromisoformat(evidence["checked_at"]) != row["created_at"]):
                        raise ValueError("разбор не подтверждает актуальную версию карточки")
                    grounds = conn.execute(
                        "SELECT * FROM analysis_evidence WHERE result_id = %s AND NOT suppressed", (row["id"],)
                    ).fetchall()
                    imported = profiles.from_analysis(
                        row, grounds, taxonomy=study["taxonomy"], observation_id=obs["id"], version=version,
                        as_of=datetime.now(timezone.utc), max_age_days=study["rules"]["max_age_days"],
                    )
                    fact = (imported or {}).get(field) or {}
                    if (fact.get("value") != claim["value"]
                            or claim["status"] == "confirmed" and fact.get("status") != "confirmed"
                            or evidence["evidence_id"] not in {e["evidence_id"] for e in fact.get("evidence", [])}):
                        raise ValueError("разбор не содержит указанного факта с этим основанием")
        item["store"] = obs["store"]
        item["app_id"] = obs["external_id"]
    elif item["kind"] == "link":
        link = conn.execute(
            "SELECT * FROM gap_links WHERE run_id = %s AND gp_app_id = %s AND rustore_package = %s",
            (run_id, item["gp_app_id"], item["rustore_package"]),
        ).fetchone()
        if link is None:
            raise ValueError("связь не найдена; сначала выполните проверку")
        if item["evidence_hash"] != link["evidence_hash"]:
            raise ValueError("основания связи изменились; перечитайте досье")
    else:
        if item["left"] == item["right"]:
            raise ValueError("для объединения нужны две разные карточки")
        for pkg in (item["left"], item["right"]):
            if not conn.execute(
                """SELECT 1 FROM gap_links l JOIN gap_observations o ON o.id = l.observation_id
                   WHERE l.run_id = %s AND l.rustore_package = %s AND o.store = 'rustore'
                     AND o.external_id = l.rustore_package
                     AND o.raw->>'packageName' = l.rustore_package AND o.raw->>'appType' = 'GAMES'""",
                (run_id, pkg),
            ).fetchone():
                raise ValueError(f"нет проверенной карточки RuStore: {pkg}")
    return item


def apply_review(conn, run_id: int, payload: dict) -> dict:
    item = validate_review(conn, run_id, payload)
    common = {"author": item["author"], "basis": item["basis"]}
    if item["kind"] == "profile":
        decision = store.record_decision(
            conn, subject_kind="game", subject_key=f"{item['store']}:{item['app_id']}", kind="fact",
            verdict="confirmed", claim="mechanic_profile", evidence={"profile": item["profile"]},
            applies_to={"observation_id": item["observation_id"], "taxonomy_version": item["profile"]["taxonomy_version"]},
            versions={"taxonomy": item["profile"]["taxonomy_version"]}, **common,
        )
    elif item["kind"] == "link":
        decision = store.decide_link(conn, item["gp_app_id"], item["rustore_package"], item["verdict"],
                                     run_id=run_id, expected_hash=item["evidence_hash"], **common)
    else:
        left, right = sorted((item["left"], item["right"]))
        decision = store.record_decision(
            conn, subject_kind="pair", subject_key=f"rustore:{left}|rustore:{right}", kind="fact",
            verdict=item["verdict"], claim="same_product", evidence={"left": left, "right": right}, **common,
        )
    conn.execute(
        "UPDATE gap_tasks SET status = 'pending' WHERE run_id = %s AND kind = 'compute' AND key LIKE 'analogs:%%'",
        (run_id,),
    )
    store.set_run_status(conn, run_id, "partial")
    return decision
