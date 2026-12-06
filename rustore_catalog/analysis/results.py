"""Запись результата разбора в БД.

Порядок важен: сначала выясняем, какие кадры у нас вообще есть, потом понижаем
неподтверждённые наблюдения, и только затем пишем строки. Иначе в базе окажется
утверждение со статусом `observed`, которое нечем показать.
"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg.types.json import Jsonb

from .schema import (
    AnalysisPayload,
    check_evidence,
    collect_warnings,
    declared_evidence_ids,
    observed_evidence_ids,
    split_tags,
    summary_fields,
)


class UnknownTaxonomyRelease(Exception):
    pass


@dataclass(frozen=True)
class CapturedEvidence:
    """Улика, которую раннер действительно снял."""

    path: str | None
    kind: str = "frame"
    caption: str | None = None
    suppressed: bool = False
    suppress_reason: str | None = None


def ensure_release(conn, version: str, note: str | None = None) -> None:
    """Закрепить релиз таксономии, если его ещё нет."""
    conn.execute(
        """INSERT INTO taxonomy_releases(version, note, tag_ids, tag_count)
           SELECT %(v)s, %(note)s,
                  coalesce(array_agg(id ORDER BY id) FILTER (WHERE status = 'approved'), '{}'),
                  count(*) FILTER (WHERE status = 'approved')
           FROM mechanic_tags
           ON CONFLICT (version) DO NOTHING""",
        {"v": version, "note": note},
    )


def _observed_references(payload: AnalysisPayload) -> dict[str, int]:
    """Какие кадры хранить и сколько раз на них сослались.

    Кроме ссылок из утверждений берётся и список `evidence[]`: агент назвал эти
    кадры уликами, и при обрыве устройства это единственное доказательство того,
    что игра запускалась. Число ссылок у такого кадра — 0, и UI честно покажет
    «утверждений нет» вместо выдуманного подтверждения.
    """
    references = observed_evidence_ids(payload)
    for evidence_id in declared_evidence_ids(payload):
        references.setdefault(evidence_id, 0)
    return references


def save_result(
    conn,
    job: dict,
    payload: AnalysisPayload,
    captured: dict[str, CapturedEvidence],
    *,
    attempt: int = 1,
    session_id: str | None = None,
    transcript_path: str | None = None,
    warnings: tuple[str, ...] = (),
) -> int:
    """Сохранить результат и его улики. Возвращает id строки `analysis_results`."""
    all_warnings = list(warnings) + collect_warnings(payload)
    all_warnings += check_evidence(payload, set(captured))

    approved = {r["id"] for r in conn.execute("SELECT id FROM mechanic_tags WHERE status='approved'")}
    known, unmapped = split_tags(payload, approved)
    all_warnings += [f"неизвестный тег механики: {s}" for s in unmapped]

    version = job.get("taxonomy_version")
    if version and not conn.execute(
        "SELECT 1 FROM taxonomy_releases WHERE version=%(v)s", {"v": version}
    ).fetchone():
        raise UnknownTaxonomyRelease(version)

    fields = summary_fields(payload)
    references = _observed_references(payload)
    if job.get("research_id") is not None:
        for eid, item in captured.items():
            if item.kind == "frame" and not item.suppressed:
                references.setdefault(eid, 0)
    stored = [eid for eid in references if eid in captured]
    row = conn.execute(
        """
        INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, taxonomy_version,
            core_loop, primary_mechanic, mechanic_tags, unmapped_tags, monetization, ad_formats,
            offline_playable, is_multiplayer_observed, mvp_size_class, mvp_person_days, mvp_confidence,
            coverage_percent, evidence_count, duration_sec, actions_used, app_version_name, app_ver_code,
            device_serial, session_id, transcript_path, warnings, raw)
        VALUES (%(job_id)s, %(attempt)s, %(pkg)s, %(mode)s, %(status)s, %(taxonomy)s,
            %(core_loop)s, %(primary)s, %(tags)s, %(unmapped)s, %(monetization)s, %(ad_formats)s,
            %(offline)s, %(mp)s, %(size)s, %(days)s, %(confidence)s,
            %(coverage)s, %(evidence_count)s, %(duration)s, %(actions)s, %(ver)s, %(ver_code)s, %(serial)s,
            %(session)s, %(transcript)s, %(warnings)s, %(raw)s)
        RETURNING id
        """,
        {
            "job_id": job["id"],
            "attempt": attempt,
            "pkg": job["package_name"],
            "mode": job["mode"],
            "taxonomy": version,
            "tags": known,
            "unmapped": unmapped,
            "mp": fields["is_multiplayer_observed"],
            "size": fields["mvp_size_class"],
            "days": fields["mvp_person_days"],
            "confidence": fields["mvp_confidence"],
            "coverage": fields["coverage_percent"],
            "evidence_count": len(stored),
            "duration": fields["duration_sec"],
            "actions": fields["actions_used"],
            "ver": fields["app_version_name"],
            "ver_code": fields["app_ver_code"],
            "serial": job.get("device_serial"),
            "session": session_id,
            "transcript": transcript_path,
            "warnings": all_warnings,
            "raw": Jsonb(payload.model_dump(mode="json")),
            "status": fields["status"],
            "core_loop": fields["core_loop"],
            "primary": fields["primary_mechanic"],
            "monetization": fields["monetization"],
            "ad_formats": fields["ad_formats"],
            "offline": fields["offline_playable"],
        },
    ).fetchone()
    result_id = row["id"]

    for ordinal, (evidence_id, count) in enumerate(sorted(references.items())):
        if evidence_id not in captured:
            continue
        item = captured[evidence_id]
        conn.execute(
            """INSERT INTO analysis_evidence(result_id, evidence_id, kind, ordinal, path, caption,
                   claim_count, suppressed, suppress_reason)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (result_id, evidence_id) DO NOTHING""",
            (result_id, evidence_id, item.kind, ordinal, item.path, item.caption, count,
             item.suppressed, item.suppress_reason),
        )

    for tag in payload.mechanics.proposed_tags:
        conn.execute(
            """INSERT INTO mechanic_tags(id, name, definition, status, proposed_by_result_id)
               VALUES (%s,%s,%s,'proposed',%s)
               ON CONFLICT (id) DO NOTHING""",
            (tag.slug, tag.name, tag.definition, result_id),
        )
    conn.commit()
    return result_id
