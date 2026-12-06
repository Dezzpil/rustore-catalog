"""Релизы таксономии: ручной и автоматический.

Агент называет механику slug'ом, которого в справочнике ещё нет, и разбор кладёт
его в `unmapped_tags`. Слаг, который подтверждён двумя разными играми, — уже не
догадка одного прогона: он утверждается сам, попадает в новый релиз, а колонки
живых разборов пересчитываются из `raw`. Ручной `POST /api/analysis/taxonomy:release`
остаётся: им владелец выпускает релиз, не дожидаясь подтверждений.
"""

from __future__ import annotations

import re

from ..config import settings
from . import recompute

CONFIRMATIONS_REQUIRED = 2
# Слаг — это ключ справочника, а не свободный текст: агент иногда пишет в теги
# русские фразы с наблюдениями, и в таксономию они попадать не должны.
SLUG_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_VERSION_RE = re.compile(r"^(?P<base>\d{4}\.\d{2})(?:\.(?P<patch>\d+))?$")


def next_version(conn) -> str:
    """Следующая версия релиза: 2026.12 → 2026.12.1 → 2026.12.2."""
    best = None
    for row in conn.execute("SELECT version FROM taxonomy_releases").fetchall():
        match = _VERSION_RE.match(row["version"])
        if not match:
            continue
        key = (match.group("base"), int(match.group("patch") or 0))
        if best is None or key > best:
            best = key
    if best is None:
        return settings.analysis_taxonomy_version
    return f"{best[0]}.{best[1] + 1}"


def latest_version(conn) -> str:
    """Версия, на которой считаются новые задачи: последний релиз или настройка."""
    row = conn.execute(
        "SELECT version FROM taxonomy_releases ORDER BY released_at DESC, version DESC LIMIT 1"
    ).fetchone()
    return row["version"] if row else settings.analysis_taxonomy_version


def confirmed(conn, minimum: int = CONFIRMATIONS_REQUIRED) -> list[dict]:
    """Slug'и из `unmapped_tags`, встреченные минимум в `minimum` разных играх."""
    return conn.execute(
        """SELECT tag AS id, count(DISTINCT r.package_name)::int AS games, min(r.id) AS first_result_id
           FROM analysis_results r, unnest(r.unmapped_tags) AS tag
           WHERE tag ~ %(slug)s
           GROUP BY tag
           HAVING count(DISTINCT r.package_name) >= %(minimum)s
           ORDER BY tag""",
        {"slug": SLUG_RE.pattern, "minimum": minimum},
    ).fetchall()


def auto_release(conn, minimum: int = CONFIRMATIONS_REQUIRED) -> dict | None:
    """Утвердить подтверждённые slug'и и выпустить релиз. `None` — подтверждений нет.

    Отклонённый владельцем (`retired`) слаг не воскрешается: его решение сильнее
    двух совпадений. Отсутствующую строку справочника создаём сами — имя берём из
    slug'а, как это уже делает агент в `proposed_tags`.
    """
    found = confirmed(conn, minimum)
    if not found:
        return None
    existing = {
        row["id"]: row["status"]
        for row in conn.execute(
            "SELECT id, status FROM mechanic_tags WHERE id = ANY(%(ids)s)",
            {"ids": [row["id"] for row in found]},
        ).fetchall()
    }
    approved, created = [], []
    for row in found:
        slug = row["id"]
        status = existing.get(slug)
        if status is None:
            conn.execute(
                """INSERT INTO mechanic_tags (id, name, status, proposed_by_result_id, approved_at)
                   VALUES (%(id)s, %(id)s, 'approved', %(result)s, now())""",
                {"id": slug, "result": row["first_result_id"]},
            )
            created.append(slug)
        elif status == "proposed":
            conn.execute(
                """UPDATE mechanic_tags SET status = 'approved', approved_at = coalesce(approved_at, now())
                   WHERE id = %(id)s""",
                {"id": slug},
            )
            approved.append(slug)
    released = approved + created
    if not released:
        return None
    version = next_version(conn)
    conn.execute(
        """INSERT INTO taxonomy_releases(version, note, tag_ids, tag_count)
           SELECT %(version)s, %(note)s,
                  coalesce(array_agg(id ORDER BY id) FILTER (WHERE status = 'approved'), '{}'),
                  (count(*) FILTER (WHERE status = 'approved'))::int
           FROM mechanic_tags
           ON CONFLICT (version) DO NOTHING""",
        {"version": version, "note": "авто-релиз: " + ", ".join(released)},
    )
    conn.commit()
    # Слаг переехал из `unmapped_tags` в `mechanic_tags` во всех разборах сразу.
    recomputed = recompute.apply(conn, recompute.plan(conn))
    return {"version": version, "tags": released, "recomputed": recomputed}
