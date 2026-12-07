"""Пересчёт колонок результата из сохранённого `raw`.

Колонки заполнялись только из канонических полей, а живые прогоны называли их иначе
(`primary_tag`, `observed_formats`, `run.actions_count`, `run.version_name_catalog`),
поэтому `primary_mechanic`, `ad_formats`, число жестов и версия пустели при полных
данных в `raw`. Ответ агента лежит в `raw` целиком, значит колонки пересчитываются без
повторного прохождения игры. Без `--apply` команда только показывает, что изменится:
запись в живую базу остаётся за владельцем.
"""

from __future__ import annotations

from . import schema

# Только выводимые колонки: `warnings` сюда не входит — в них живут и предупреждения
# о снятых кадрах, которых в `raw` нет, а `core_loop` и `raw` — дословный ответ.
COLUMNS = (
    "primary_mechanic", "mechanic_tags", "unmapped_tags", "ad_formats",
    "duration_sec", "actions_used", "app_version_name", "app_ver_code",
    "coverage_percent", "mvp_person_days",
)


def _new_values(payload: schema.AnalysisPayload, approved: set[str]) -> dict:
    fields = schema.summary_fields(payload)
    known, unmapped = schema.split_tags(payload, approved)
    return {
        "primary_mechanic": fields["primary_mechanic"],
        "mechanic_tags": known,
        "unmapped_tags": unmapped,
        "ad_formats": fields["ad_formats"],
        "duration_sec": fields["duration_sec"],
        "actions_used": fields["actions_used"],
        "app_version_name": fields["app_version_name"],
        "app_ver_code": fields["app_ver_code"],
        "coverage_percent": fields["coverage_percent"],
        "mvp_person_days": fields["mvp_person_days"],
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
    assignments = ", ".join(f"{column} = %({column})s" for column in COLUMNS)
    for change in changes:
        conn.execute(
            f"UPDATE analysis_results SET {assignments} WHERE id = %(id)s",
            {**change["new"], "id": change["id"]},
        )
    conn.commit()
    return len(changes)
