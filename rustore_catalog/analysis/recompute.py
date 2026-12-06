"""Пересчёт колонок результата из сохранённого `raw`.

Колонки `primary_mechanic` и `ad_formats` заполнялись только из канонических полей,
а живые прогоны называли их иначе (`primary_tag`, `observed_formats`, `ads.rewarded`).
Ответ агента лежит в `raw` целиком, поэтому колонки пересчитываются без повторного
прохождения игры. Без `--apply` команда только показывает, что изменится: запись в
живую базу остаётся за владельцем.
"""

from __future__ import annotations

from . import schema

COLUMNS = ("primary_mechanic", "mechanic_tags", "unmapped_tags", "ad_formats")


def _new_values(payload: schema.AnalysisPayload, approved: set[str]) -> dict:
    fields = schema.summary_fields(payload)
    known, unmapped = schema.split_tags(payload, approved)
    return {
        "primary_mechanic": fields["primary_mechanic"],
        "mechanic_tags": known,
        "unmapped_tags": unmapped,
        "ad_formats": fields["ad_formats"],
    }


def plan(conn) -> list[dict]:
    """Строки, у которых колонки расходятся с `raw`, и новые значения."""
    approved = {row["id"] for row in conn.execute("SELECT id FROM mechanic_tags WHERE status='approved'")}
    changes: list[dict] = []
    rows = conn.execute(
        "SELECT id, job_id, mode, raw, " + ", ".join(COLUMNS)
        + " FROM analysis_results WHERE raw IS NOT NULL ORDER BY id"
    ).fetchall()
    for row in rows:
        payload, _ = schema.parse_payload(row["raw"], row["mode"])
        new = _new_values(payload, approved)
        old = {column: row[column] for column in COLUMNS}
        if old != new:
            changes.append({"id": row["id"], "job_id": row["job_id"], "old": old, "new": new})
    return changes


def apply(conn, changes: list[dict]) -> int:
    for change in changes:
        conn.execute(
            """UPDATE analysis_results
                  SET primary_mechanic = %(primary_mechanic)s,
                      mechanic_tags = %(mechanic_tags)s,
                      unmapped_tags = %(unmapped_tags)s,
                      ad_formats = %(ad_formats)s
                WHERE id = %(id)s""",
            {**change["new"], "id": change["id"]},
        )
    conn.commit()
    return len(changes)
