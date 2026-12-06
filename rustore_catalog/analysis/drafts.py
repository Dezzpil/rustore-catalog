"""Черновик очереди: пересчёт кандидатов и решение владельца.

Предикат и скоринг взяты из плана. `fit` и `studio` только ранжируют: размер
пакета и портфель издателя не отсекают игру, но видны в карточке кандидата.
Веса лежат в одном словаре и калибруются после первых десятков прогонов.
"""

from psycopg.types.json import Jsonb

from . import queue
from .gate import MP_SOFT, MultiplayerGameError, sql_not_multiplayer

CANDIDATE_WEIGHTS = {"demand": 0.45, "fit": 0.30, "proof": 0.10, "studio": -0.15}

# Коридор спроса: середина каталога, а не верх чарта
CORRIDOR_MAX_BUCKET = 5_000_000
CORRIDOR_MIN_MONTHLY = 1000
CORRIDOR_MAX_MONTHLY = 10000
MIN_RATING_VOTES = 50
# Штраф издателя: десять тайтлов у одного издателя — это уже портфель студии
STUDIO_TITLES_FULL_PENALTY = 10

_CANDIDATES_SQL = """
WITH pool AS (
    SELECT g.package_name, g.name, g.monthly_downloads, g.file_size, g.rating_votes, g.company_name,
           coalesce(p.titles, 0) AS titles_by_publisher,
           (SELECT count(*) FROM game_tags gt WHERE gt.package_name = g.package_name) AS tag_count,
           (SELECT coalesce(array_agg(t.label ORDER BY t.label), '{{}}')
              FROM game_tags gt JOIN tags t ON t.id = gt.tag_id
             WHERE gt.package_name = g.package_name AND gt.tag_id = ANY(%(soft)s)) AS soft_labels
    FROM games g
    LEFT JOIN (SELECT company_name, count(*) AS titles FROM games
               WHERE company_name IS NOT NULL GROUP BY company_name) p ON p.company_name = g.company_name
    WHERE g.downloads_bucket < %(bucket_max)s
      AND g.monthly_downloads BETWEEN %(monthly_min)s AND %(monthly_max)s
      AND coalesce(g.rating_votes, 0) >= %(min_votes)s
      AND {not_multiplayer}
      AND NOT EXISTS (SELECT 1 FROM analysis_results r WHERE r.package_name = g.package_name)
      AND NOT EXISTS (SELECT 1 FROM analysis_jobs j
                      WHERE j.package_name = g.package_name AND j.status IN ('pending', 'running'))
),
parts AS (
    SELECT package_name, name, monthly_downloads, file_size, rating_votes, company_name,
           titles_by_publisher, tag_count, soft_labels,
           ln(monthly_downloads::numeric / %(monthly_min)s)
               / ln(%(monthly_max)s::numeric / %(monthly_min)s) AS demand,
           1 - percent_rank() OVER (ORDER BY file_size) AS fit,
           ln(greatest(rating_votes, 1)::numeric)
               / ln(greatest(max(rating_votes) OVER (), 2)::numeric) AS proof,
           least(1.0, titles_by_publisher / %(studio_full)s::numeric) AS studio
    FROM pool
)
SELECT package_name, name, monthly_downloads, file_size, rating_votes, company_name, titles_by_publisher,
       tag_count, soft_labels, demand, fit, proof, studio,
       %(w_demand)s * demand + %(w_fit)s * fit + %(w_proof)s * proof + %(w_studio)s * studio AS score
FROM parts
ORDER BY score DESC, package_name
LIMIT %(limit)s
"""

_UPSERT_DRAFT_SQL = """
INSERT INTO analysis_drafts (package_name, mode, state, score, score_parts, reasons, computed_at)
VALUES (%(pkg)s, %(mode)s, 'suggested', %(score)s, %(parts)s, %(reasons)s, now())
ON CONFLICT (package_name, mode) DO UPDATE
   SET score = EXCLUDED.score, score_parts = EXCLUDED.score_parts, reasons = EXCLUDED.reasons,
       state = 'suggested', computed_at = now()
   WHERE analysis_drafts.state = 'suggested'
RETURNING id
"""


def _num(value) -> str:
    """Разряды через неразрывный пробел: 10 047, а не 10047."""
    return f"{int(value):,}".replace(",", "\u00a0")


def _plural(count: int, one: str, few: str, many: str) -> str:
    """Согласование существительного с числом: 1 тайтл, 3 тайтла, 13 тайтлов."""
    rest = abs(int(count)) % 100
    if 11 <= rest <= 14:
        return many
    rest %= 10
    if rest == 1:
        return one
    if 2 <= rest <= 4:
        return few
    return many


def _size_mb(file_size) -> str:
    mb = file_size / 1024 / 1024
    if mb >= 10:
        return f"{mb:.0f}"
    text = f"{mb:.1f}".replace(".", ",")
    return text[:-2] if text.endswith(",0") else text


def _reasons(row: dict) -> list[str]:
    """Человекочитаемые причины для карточки кандидата."""
    out = []
    monthly = int(row["monthly_downloads"])
    demand = float(row["demand"])
    if demand >= 0.66:
        level = "верх коридора спроса"
    elif demand >= 0.33:
        level = "середина коридора спроса"
    else:
        level = "низ коридора спроса"
    out.append(f"{_num(monthly)} {_plural(monthly, 'скачивание', 'скачивания', 'скачиваний')} в месяц — {level}")

    if row["file_size"] is None:
        out.append("размер пакета неизвестен — в ранжировании не участвует")
    else:
        fit = float(row["fit"])
        if fit >= 0.66:
            tail = "среди самых лёгких кандидатов"
        elif fit >= 0.33:
            tail = "средний размер"
        else:
            tail = "один из самых тяжёлых пакетов"
        out.append(f"{_size_mb(row['file_size'])} МБ — {tail}")

    votes = int(row["rating_votes"])
    out.append(
        f"{_num(votes)} {_plural(votes, 'голос', 'голоса', 'голосов')} — "
        + ("оценка подтверждена большой аудиторией" if float(row["proof"]) >= 0.66 else "оценка подтверждена")
    )

    titles = int(row["titles_by_publisher"])
    if row["company_name"] is None:
        out.append("издатель не указан — портфель неизвестен")
    elif titles <= 1:
        out.append("у издателя один тайтл")
    elif titles < STUDIO_TITLES_FULL_PENALTY:
        out.append(f"у издателя {_num(titles)} {_plural(titles, 'тайтл', 'тайтла', 'тайтлов')}")
    else:
        out.append(
            f"у издателя {_num(titles)} {_plural(titles, 'тайтл', 'тайтла', 'тайтлов')}"
            " — портфель студии, штраф в скоринге"
        )

    if int(row["tag_count"]) == 0:
        out.append("тегов нет — мультиплеер не исключён тегами, проверит агент")
    for label in row["soft_labels"] or []:
        out.append(f"тег «{label}» — возможен мультиплеер, проверит агент")
    return out


def _score_parts(row: dict) -> dict:
    return {
        "demand": round(float(row["demand"]), 4),
        "fit": round(float(row["fit"]), 4),
        "proof": round(float(row["proof"]), 4),
        "studio": round(float(row["studio"]), 4),
        "monthly_downloads": row["monthly_downloads"],
        "file_size": row["file_size"],
        "rating_votes": row["rating_votes"],
        "titles_by_publisher": int(row["titles_by_publisher"]),
    }


def rebuild(conn, mode: str = "scan", limit: int | None = None) -> int:
    """Пересчитать кандидатов и записать черновик. Возвращает число записанных строк.

    Решения владельца не трогаются: утверждённые и отклонённые строки остаются
    как есть, пересчитываются только предложенные.
    """
    if mode not in queue.MODES:
        raise ValueError(f"неизвестный режим: {mode}")
    params = {
        "bucket_max": CORRIDOR_MAX_BUCKET,
        "monthly_min": CORRIDOR_MIN_MONTHLY,
        "monthly_max": CORRIDOR_MAX_MONTHLY,
        "min_votes": MIN_RATING_VOTES,
        "studio_full": STUDIO_TITLES_FULL_PENALTY,
        "soft": list(MP_SOFT),
        "limit": limit,
        "mode": mode,
    }
    for part, weight in CANDIDATE_WEIGHTS.items():
        params[f"w_{part}"] = weight
    sql = _CANDIDATES_SQL.format(not_multiplayer=sql_not_multiplayer(params))

    written = 0
    for row in conn.execute(sql, params).fetchall():
        upsert = {
            "pkg": row["package_name"],
            "mode": mode,
            "score": round(float(row["score"]), 4),
            "parts": Jsonb(_score_parts(row)),
            "reasons": _reasons(row),
        }
        if conn.execute(_UPSERT_DRAFT_SQL, upsert).fetchone() is not None:
            written += 1
    return written


def list_drafts(conn, mode: str | None = None, state: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
    """Черновик, по убыванию скора."""
    where, params = [], {"limit": limit, "offset": offset}
    if mode:
        where.append("d.mode = %(mode)s")
        params["mode"] = mode
    if state:
        where.append("d.state = %(state)s")
        params["state"] = state
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return conn.execute(
        f"""SELECT d.id, d.package_name, d.mode, d.state, d.score, d.score_parts, d.reasons,
                   d.computed_at, d.decided_at, g.name, g.company_name, g.main_category,
                   g.monthly_downloads, g.file_size, g.rating_votes, g.downloads_text, g.icon_url
            FROM analysis_drafts d JOIN games g ON g.package_name = d.package_name
            {clause}
            ORDER BY d.score DESC NULLS LAST, d.package_name
            LIMIT %(limit)s OFFSET %(offset)s""",
        params,
    ).fetchall()


def approve(conn, packages: list[str], mode: str = "scan") -> list[dict]:
    """Утвердить черновик: создать задачу через очередь и перевести строку в approved.

    Игра, ставшая мультиплеерной после расчёта черновика, задачу не получает:
    гейт проверяется ещё раз внутри `queue.enqueue`.
    """
    out = []
    for package_name in packages:
        draft = conn.execute(
            "SELECT id, state FROM analysis_drafts WHERE package_name = %(pkg)s AND mode = %(mode)s",
            {"pkg": package_name, "mode": mode},
        ).fetchone()
        if draft is None or draft["state"] != "suggested":
            out.append({"package_name": package_name, "result": "no_draft", "job_id": None})
            continue
        try:
            job = queue.enqueue(conn, package_name, mode, origin="draft")
        except queue.DuplicateJobError as exc:
            job_id, result = exc.job_id, "duplicate"
        except MultiplayerGameError as exc:
            out.append({"package_name": package_name, "result": "multiplayer", "job_id": None, "tags": exc.tags})
            continue
        else:
            job_id, result = job["id"], "approved"
        conn.execute(
            "UPDATE analysis_drafts SET state = 'approved', decided_at = now() WHERE id = %(id)s",
            {"id": draft["id"]},
        )
        out.append({"package_name": package_name, "result": result, "job_id": job_id})
    return out


def dismiss(conn, package_name: str, mode: str = "scan", reason: str | None = None) -> dict | None:
    """Отклонить кандидата. Причина дописывается в reasons: отдельной колонки нет."""
    note = "отклонено владельцем" + (f": {reason}" if reason else "")
    return conn.execute(
        """UPDATE analysis_drafts
           SET state = 'dismissed', decided_at = now(), reasons = array_append(reasons, %(note)s)
           WHERE package_name = %(pkg)s AND mode = %(mode)s AND state = 'suggested'
           RETURNING id, package_name, mode, state, reasons""",
        {"pkg": package_name, "mode": mode, "note": note},
    ).fetchone()
