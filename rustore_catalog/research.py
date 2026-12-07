"""Product research state and recommendation traversal."""

import re
from collections import Counter, deque

from psycopg.types.json import Jsonb

MONTHLY_MIN, MONTHLY_MAX = 1_000, 100_000
MAX_SIZE = 200_000_000
ADVISORY_LOCK_NAMESPACE = 537342
PACKAGE = r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$"
EXPAND = {"clone", "analog", "uncertain"}

CATALOG = """
SELECT g.package_name AS package, g.name, g.url, g.short_description, g.company_name,
       g.monthly_downloads, g.file_size, g.age_rating, g.screenshots, g.icon_url, g.version_name,
       g.rating_avg::float AS rating_avg, g.rating_votes,
       g.raw->'aggregatorInfo' AS aggregator, g.raw->>'appType' AS app_type,
       g.detail_fetched_at::text AS fetched_at
FROM games g
"""

TARGETS = """
SELECT t.package, t.position, t.job_id, j.status AS job_status, j.error, j.blocked_reason,
       r.id AS result_id, r.status AS result_status, r.app_version_name, r.app_ver_code,
       r.evidence_count, r.coverage_percent, r.core_loop, r.ad_formats, j.updated_at
FROM research_targets t LEFT JOIN analysis_jobs j ON j.id=t.job_id
LEFT JOIN LATERAL (
    SELECT * FROM analysis_results WHERE job_id=j.id ORDER BY id DESC LIMIT 1
) r ON true WHERE t.research_id=%s ORDER BY t.position
"""


def eligibility(card):
    excluded, unknown = [], []
    monthly, size = card["monthly_downloads"], card["file_size"]
    age = re.fullmatch(r"\s*(\d+)\s*\+?\s*", card["age_rating"] or "")
    if monthly is None:
        unknown.append("Нет скачиваний за месяц")
    elif not MONTHLY_MIN <= monthly <= MONTHLY_MAX:
        excluded.append("Скачивания вне диапазона")
    if size is None:
        unknown.append("Неизвестен размер")
    elif size > MAX_SIZE:
        excluded.append("Больше 200 МБ")
    if age is None:
        unknown.append("Неизвестна возрастная маркировка")
    elif int(age[1]) >= 12:
        excluded.append("Маркировка 12+ или выше")
    if card["aggregator"]:
        excluded.append("Агрегатор")
    if (card["app_type"] or "").lower() in {"app", "apps", "application", "applications", "service", "main"}:
        excluded.append("Приложение или сервис")
    return ("excluded" if excluded else "unknown" if unknown else "eligible", excluded + unknown)


def catalog(conn, package):
    return conn.execute(CATALOG + " WHERE g.package_name=%s", (package,)).fetchone()


def add_discovered(conn, research_id, package, name):
    card = catalog(conn, package) or {
        "package": package, "name": name, "url": f"https://www.rustore.ru/catalog/app/{package}",
        "monthly_downloads": None,
    }
    conn.execute(
        """INSERT INTO research_games(research_id, package, card, eligibility)
           VALUES (%s,%s,%s,'discovered') ON CONFLICT DO NOTHING""",
        (research_id, package, Jsonb(card)),
    )


def enrich_card(conn, research_id, package, preview):
    row = conn.execute(
        "SELECT card FROM research_games WHERE research_id=%s AND package=%s", (research_id, package),
    ).fetchone()
    if row is None:
        return False
    additions = {key: value for key, value in preview.items() if (row["card"].get(key) is None or row["card"].get(key) == []) and value is not None}
    if not additions:
        return False
    conn.execute(
        "UPDATE research_games SET card=card||%s WHERE research_id=%s AND package=%s",
        (Jsonb(additions), research_id, package),
    )
    return True


def target_packages(candidate):
    return [candidate["package"], *sorted(
        row["package"] for row in candidate["classified"] if row["relation"] == "analog"
    )]


def ranked_analogs(candidate, cards):
    def rank(package):
        card = cards.get(package, {})
        rating = card.get("rating_avg")
        return (rating is None, -(rating or 0), -(card.get("rating_votes") or 0),
                -(card.get("monthly_downloads") or 0), package)

    return sorted(
        (row["package"] for row in candidate["classified"] if row["relation"] == "analog"),
        key=rank,
    )


def relations_of(conn, research_id: int, candidate: str) -> dict[str, str]:
    """Связь каждой игры с выбранной: `clone` — один в один, `analog` — похожа."""
    rows = conn.execute(
        "SELECT package, relation FROM research_relations WHERE research_id=%s AND candidate=%s",
        (research_id, candidate),
    ).fetchall()
    return {row["package"]: row["relation"] for row in rows}


def lock_analysis_scope(conn, research_id):
    return conn.execute(
        "SELECT pg_try_advisory_xact_lock(%s,%s) AS locked", (ADVISORY_LOCK_NAMESPACE, research_id),
    ).fetchone()["locked"]


def replace_targets(conn, research_id, packages):
    """Update the queue selection while keeping jobs and their evidence for the audit."""
    current = {
        row["package"]: row["job_id"] for row in conn.execute(
            """SELECT t.package,j.id AS job_id FROM research_targets t
                LEFT JOIN analysis_jobs j ON j.id=t.job_id AND j.mode='deep_dive'
                WHERE t.research_id=%s""", (research_id,),
        )
    }
    conn.execute(
        """UPDATE analysis_jobs SET status='cancelled',finished_at=now(),updated_at=now(),
               error='Игра исключена при отборе для глубокого анализа'
           WHERE research_id=%s AND status='pending'
             AND (mode<>'deep_dive' OR NOT (package_name=ANY(%s::text[])))""",
        (research_id, packages),
    )
    conn.execute("DELETE FROM research_targets WHERE research_id=%s", (research_id,))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO research_targets(research_id,package,position,job_id) VALUES (%s,%s,%s,%s)",
            [(research_id, pkg, position, current.get(pkg)) for position, pkg in enumerate(packages)],
        )


def event(conn, research_id, kind, detail):
    conn.execute(
        "INSERT INTO research_events(research_id,kind,detail) VALUES (%s,%s,%s)",
        (research_id, kind, Jsonb(detail)),
    )
    conn.execute("UPDATE researches SET updated_at=clock_timestamp() WHERE id=%s", (research_id,))


def graph(games, cards, relations):
    by_package = {row["package"]: row for row in cards}
    by_relation = {(row["candidate"], row["package"]): row for row in relations}
    candidates = []
    for game in games:
        if game["candidate_note"] is None:
            continue
        root = game["package"]
        queue = deque([root])
        seen, pending, unchecked, gaps, classified, checked = set(), [], [], [], [], []
        while queue:
            package = queue.popleft()
            if package in seen:
                continue
            seen.add(package)
            observation = by_package.get(package)
            if observation is None:
                pending.append(package)
                continue
            checked.append(package)
            if observation["status"] in {"no_section", "unavailable"} or observation["unresolved"]:
                gaps.append(package)
            for match in observation["recommendations"]:
                if match == root or match in seen:
                    continue
                relation = by_relation.get((root, match))
                if relation is None:
                    unchecked.append(match)
                elif relation["relation"] in EXPAND:
                    queue.append(match)
                else:
                    seen.add(match)
                if relation:
                    classified.append(relation)
        unique = {row["package"]: row for row in classified}
        counts = Counter(row["relation"] for row in unique.values())
        candidates.append({
            **game, "counts": dict(counts), "classified": list(unique.values()), "checked": checked,
            "pending": pending, "unchecked": list(dict.fromkeys(unchecked)), "gaps": gaps,
        })
    return sorted(candidates, key=lambda row: (
        row["counts"].get("clone", 0), -(row["card"].get("monthly_downloads") or 0), row["package"],
    ))


def get_graph(conn, research_id, *, candidates_only=False):
    games = conn.execute(
        """SELECT * FROM research_games WHERE research_id=%s
           AND (NOT %s OR candidate_note IS NOT NULL) ORDER BY package""",
        (research_id, candidates_only),
    ).fetchall()
    cards = conn.execute("SELECT * FROM research_cards WHERE research_id=%s ORDER BY package", (research_id,)).fetchall()
    relations = conn.execute("SELECT * FROM research_relations WHERE research_id=%s", (research_id,)).fetchall()
    return games, cards, graph(games, cards, relations)


def done(target):
    return target["job_status"] == "done" and target["result_status"] == "ok"


def summary(run, candidates, targets):
    selected = next((row for row in candidates if row["package"] == run["selected_package"]), None)
    collection = run["stage"] != "shortlist"
    scope_pending = run["stage"] == "deep" and not run["analysis_scope_confirmed"]
    timestamps = [t["updated_at"] for t in targets if t["updated_at"]]
    return {
        **run, "updated_at": max([run["updated_at"], *timestamps]),
        "counts": {
            "candidates": len(candidates),
            "checked": len({pkg for row in candidates for pkg in row["checked"]}) if collection else None,
            "pending": len({pkg for row in candidates for pkg in row["pending"] + row["unchecked"]}) if collection else None,
            "clones": selected["counts"].get("clone", 0) if selected else None,
            "analogs": selected["counts"].get("analog", 0) if selected else None,
            "done": sum(map(done, targets)) if targets and not scope_pending else None,
            "total": len(targets) if targets and not scope_pending else None,
        },
    }
