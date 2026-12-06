from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from urllib.parse import quote

from . import store

LIMITATIONS = [
    "Это исследованная выборка, а не доли магазинов и не весь рынок.",
    "Установки Google Play накопительные; они не сопоставимы с месячными скачиваниями RuStore.",
    "Неизвестное и незавершённый поиск не означают отсутствие конкурентов.",
    "Наличие карточки не подтверждает установку, доступность и работоспособность игры.",
    "Одного среза недостаточно для вывода о тренде или временном отставании.",
]


def runs(conn) -> list[dict]:
    rows = conn.execute("""SELECT r.*,
        (SELECT count(*) FROM gap_candidates c WHERE c.run_id = r.id) AS candidates,
        (SELECT max(finished_at) FROM gap_tasks t WHERE t.run_id = r.id AND t.status = 'done') AS last_success
        FROM gap_runs r ORDER BY r.id DESC""").fetchall()
    counts = defaultdict(dict)
    active = set()
    for row in conn.execute("SELECT run_id, status, count(*) AS n FROM gap_tasks GROUP BY run_id, status").fetchall():
        counts[row["run_id"]][row["status"]] = row["n"]
    # Исчерпанный бюджет — не сбой проверки: такие отказы нельзя показывать вместе с ошибками.
    refused = defaultdict(int)
    for row in conn.execute("""SELECT run_id, count(*) AS n FROM gap_tasks
        WHERE status = 'failed' AND error LIKE '%%исчерпан бюджет%%' GROUP BY run_id""").fetchall():
        refused[row["run_id"]] = row["n"]
    for row in conn.execute("""SELECT DISTINCT run_id FROM gap_tasks
        WHERE key LIKE 'ui:%%' AND status = 'running'
        AND heartbeat_at > now() - interval '2 minutes'""").fetchall():
        active.add(row["run_id"])
    for row in rows:
        row["tasks"] = {**counts[row["id"]], "refused": refused[row["id"]]}
        row["active"] = row["id"] in active and row["status"] != "cancelled"
    return rows


def run(conn, run_id: int) -> dict:
    item = next((r for r in runs(conn) if r["id"] == run_id), None)
    if item is None:
        raise LookupError("Выборка не найдена")
    return item


def tasks(conn, run_id: int) -> list[dict]:
    return conn.execute("""SELECT id, kind, key, status, attempts, error, started_at, finished_at,
        heartbeat_at, input, CASE WHEN key LIKE 'ui:%%' THEN result ELSE NULL END AS result
        FROM gap_tasks WHERE run_id = %s ORDER BY id DESC""", (run_id,)).fetchall()


def links(conn, run_id: int) -> list[dict]:
    rows = conn.execute("""SELECT l.*, o.fetched_at, o.raw->>'appName' AS title,
        o.raw->'aggregatorInfo'->>'source' AS aggregator_source,
        COALESCE(o.store = 'rustore' AND o.raw->>'packageName' = l.rustore_package
            AND o.raw->>'appType' = 'GAMES', false) AS card_verified,
        EXISTS (SELECT 1 FROM games g WHERE g.package_name = l.rustore_package) AS in_catalog
        FROM v_gap_links l LEFT JOIN gap_observations o ON o.id = l.observation_id
        WHERE l.run_id = %s ORDER BY l.id""", (run_id,)).fetchall()
    for row in rows:
        row["title"] = row["title"] or row["evidence"].get("rs_name")
        row["profile"] = row["evidence"].get("profile") or {}
        row["url"] = "https://www.rustore.ru/catalog/app/" + quote(row["rustore_package"], safe="")
    return rows


def _age_stale(value, days: int, now: datetime) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return (now - value).total_seconds() > days * 86400 or value > now


def _link_revision(rows: list[dict]) -> list:
    return sorted((r["rustore_package"], r.get("evidence_hash"), r.get("decision_id"), r.get("effective_state")) for r in rows)


def _exact_complete(journal: dict) -> bool:
    queries = journal.get("queries") or []
    return (journal.get("absence_state") == "not_found_by_search" and bool(queries)
            and not journal.get("limits", {}).get("rs_cards_exhausted")
            and all(not q.get("error") and type(q.get("total_pages")) is int
                    and type(q.get("pages_viewed")) is int
                    and q["pages_viewed"] >= max(1, q["total_pages"]) for q in queries)
            and not any((s.get("result") or {}).get("error") for s in journal.get("steps", [])))


_CHECK_REASON = "проверка точной игры: "
_ABSENCE_REASONS = {
    "found": "в RuStore найдены подходящие пакеты",
    "not_found_by_search": "поиск выполнен, совпадений не найдено",
    "check_limited": "проверка не завершена — бюджет исчерпан, поиск не просмотрен до конца или источник недоступен",
    "not_found_in_local": "в локальном каталоге не найдено, поиск не выполнялся",
}


def _reasons(rows: list[str] | None) -> list[str]:
    """Причины проверки пишутся кодами отсутствия; наружу отдаём понятный текст."""
    return [_CHECK_REASON + _ABSENCE_REASONS.get(r[len(_CHECK_REASON):], r[len(_CHECK_REASON):])
            if r.startswith(_CHECK_REASON) else r for r in (rows or [])]


_UNVERIFIED = re.compile(r"^карточка RuStore (\S+) не проверена: (?:[A-Za-z_]+(?:Error|Exception): )?(.*)$")


def _unknowns(rows: list[str] | None) -> list[str]:
    """Одинаковые отказы по карточкам схлопываем в одну строку: пакеты и так видны в связях."""
    items = list(rows or [])
    counts: dict[str, int] = {}
    first: dict[str, int] = {}
    for index, item in enumerate(items):
        match = _UNVERIFIED.match(item)
        if match is None:
            continue
        reason = match.group(2)
        counts[reason] = counts.get(reason, 0) + 1
        first.setdefault(reason, index)
    out: list[str] = []
    for index, item in enumerate(items):
        match = _UNVERIFIED.match(item)
        if match is None:
            out.append(item)
        elif first[match.group(2)] == index:
            reason = match.group(2)
            out.append(f"карточка RuStore {match.group(1)} не проверена: {reason}" if counts[reason] == 1
                       else f"карточки RuStore не проверены: {counts[reason]} шт. — {reason}")
    return out


def candidates(conn, run_id: int, *, link_rows: list[dict] | None = None) -> list[dict]:
    study = run(conn, run_id)
    max_age = study["scope"].get("analog_study", {}).get("rules", {}).get("max_age_days", 90)
    grouped = defaultdict(list)
    for item in (links(conn, run_id) if link_rows is None else link_rows):
        grouped[item["gp_app_id"]].append(item)
    rows = conn.execute("""SELECT c.*, o.normalized AS gp, o.fetched_at,
        a.status AS report_status, a.result AS report, a.finished_at AS report_finished_at,
        e.result AS exact, e.status AS exact_status
        FROM v_gap_candidates c LEFT JOIN gap_observations o ON o.id = c.observation_id
        LEFT JOIN gap_tasks a ON a.run_id = c.run_id AND a.kind = 'compute' AND a.key = 'analogs:' || c.gp_app_id
        LEFT JOIN gap_tasks e ON e.run_id = c.run_id AND e.kind = 'compute' AND e.key = 'match:' || c.gp_app_id
        WHERE c.run_id = %s ORDER BY c.id""", (run_id,)).fetchall()
    fact_time = conn.execute("SELECT max(decided_at) AS t FROM gap_decisions WHERE kind = 'fact'").fetchone()["t"]
    now = datetime.now(timezone.utc)
    for item in rows:
        gp = item.pop("gp") or {}
        report = item.pop("report") or {}
        exact = item.pop("exact") or {}
        finished = item.pop("report_finished_at")
        own_links = grouped[item["gp_app_id"]]
        report_valid = (item["report_status"] == "done"
                        and _link_revision(report.get("links", [])) == _link_revision(own_links)
                        and not (fact_time and finished and fact_time > finished))
        if item["report_status"] == "done" and not report_valid:
            item["report_status"] = "outdated"
        if not report_valid:
            item["gap_flags"] = []
        item.update({k: gp.get(k) for k in ("title", "developer", "ratings", "score", "installs_text")})
        item["country"], item["lang"] = study["country"], study["lang"]
        item["rs_fetched_at"] = max((r["fetched_at"] for r in own_links if r["fetched_at"]), default=None)
        item["checked_at"] = report.get("computed_at") or exact.get("checked_at")
        item["stale"] = (_age_stale(item["fetched_at"], max_age, now)
                         or (item["checked_at"] is not None and _age_stale(item["checked_at"], max_age, now))
                         or any(_age_stale(r["fetched_at"], max_age, now) for r in own_links))
        exact_links = [r for r in own_links if r["relation"] in ("same_package", "other_build", "possible_match")]
        found = any(r["card_verified"] and r["effective_state"] not in ("rejected", "needs_recheck", "unsure")
                    and (r["relation"] == "same_package" or r["effective_state"] == "confirmed") for r in exact_links)
        absent = (item["exact_status"] == "done" and _exact_complete(exact)
                  and not any(r["effective_state"] != "rejected" for r in exact_links))
        item["exact_state"] = "found" if found else "not_found_by_search" if absent and not item["stale"] else "unchecked"
        item["reasons"] = _reasons(item["reasons"])
        item["unknowns"] = _unknowns(item["unknowns"])
        direct = [r for r in own_links if r["relation"] == "direct_analog"]
        item["confirmed_analogs"] = sum(r["effective_state"] == "confirmed" and r["card_verified"] for r in direct)
        item["possible_analogs"] = sum(r["effective_state"] not in ("confirmed", "rejected") or
                                       (r["effective_state"] == "confirmed" and not r["card_verified"]) for r in direct)
        item["confirmed_products"] = report.get("supply", {}).get("confirmed_products") if report_valid else None
        item["research_complete"] = bool(report_valid and report.get("search", {}).get("complete")
                                            and not item["possible_analogs"] and not item["stale"]
                                            and not report.get("supply", {}).get("pending_candidates"))
        if item["stale"]:
            item["gap_flags"] = []
        item["revision"] = store.content_hash({"id": item["id"], "updated": item["updated_at"],
            "decision": item["decision_id"], "links": _link_revision(own_links), "report_status": item["report_status"],
            "fact_time": fact_time, "run_status": study["status"]})
    return rows


def filtered(rows: list[dict], filters: dict) -> list[dict]:
    q = (filters.get("q") or "").casefold().strip()
    selected = []
    for row in rows:
        primary = row["profile"].get("primary_mechanic") or {}
        if q and q not in " ".join(str(row.get(k) or "") for k in ("gp_app_id", "title", "developer")).casefold():
            continue
        if filters.get("mechanic") and (primary.get("value") or "unknown") != filters["mechanic"]:
            continue
        if filters.get("flag") and filters["flag"] not in row["gap_flags"]:
            continue
        if filters.get("pick") and (row["pick_verdict"] or "unreviewed") != filters["pick"]:
            continue
        state = filters.get("state")
        if state in ("found", "not_found_by_search", "unchecked") and row["exact_state"] != state:
            continue
        if state == "complete" and not row["research_complete"]:
            continue
        if state == "limited" and row["research_complete"]:
            continue
        if state == "stale" and not row["stale"]:
            continue
        selected.append(row)
    key = filters.get("sort") or "id"
    reverse = filters.get("order") == "desc"
    known = [r for r in selected if r.get(key) is not None]
    missing = [r for r in selected if r.get(key) is None]
    return sorted(known, key=lambda r: (str(r[key]).casefold() if isinstance(r[key], str) else r[key], r["id"]), reverse=reverse) + sorted(missing, key=lambda r: r["id"])


def summary(rows: list[dict], taxonomy: dict) -> dict:
    counts = Counter(r["exact_state"] for r in rows)
    names = {t["id"]: t["name"] for t in taxonomy.get("tags", [])}
    groups = defaultdict(Counter)
    for row in rows:
        key = (row["profile"].get("primary_mechanic") or {}).get("value") or "unknown"
        groups[key][row["exact_state"]] += 1
    points = [{"id": r["id"], "title": r["title"] or r["gp_app_id"], "x": r["confirmed_products"], "y": r["ratings"]}
              for r in rows if r["research_complete"] and r["confirmed_products"] is not None and r["ratings"] is not None and r["ratings"] > 0]
    return {"total": len(rows), "composition": [
        {"key": key, "label": label, "count": counts[key]} for key, label in
        (("found", "Соответствие найдено"), ("not_found_by_search", "Не найдено выполненным поиском"), ("unchecked", "Проверка не завершена"))],
        "mechanics": [{"key": key, "label": names.get(key, "Не определена" if key == "unknown" else key),
            "count": sum(c.values()), **{s: c[s] for s in ("found", "not_found_by_search", "unchecked")}} for key, c in sorted(groups.items())],
        "points": points, "unplotted": len(rows) - len(points)}


def progress(conn, run_id: int) -> dict:
    """Лёгкий срез для опроса: что делает обработчик, сколько кандидатов уже проверено и что получилось."""
    from .jobs import worker_registry, worker_state  # локально: jobs поднимает сетевые клиенты, а views используется в CLI

    study = run(conn, run_id)
    launches: dict[str, dict] = {}
    for row in conn.execute(
        """SELECT id, status, heartbeat_at, input, result FROM gap_tasks
           WHERE run_id = %(run)s AND key LIKE 'ui:request:%%' ORDER BY id""", {"run": run_id},
    ).fetchall():
        data = row["input"] or {}
        result = row["result"] or {}
        key = data.get("launch_id") or f"task-{row['id']}"
        item = launches.setdefault(key, {
            "launch_id": data.get("launch_id"), "operation": data.get("operation"),
            "budget": data.get("budget"), "total": 0, "done": 0, "failed": 0, "errors": 0,
            "last_error": None, "partial": False, "heartbeat_at": None, "statuses": set(),
            "spent": {"card": 0, "search": 0},
        })
        item["total"] += result.get("total") or len(data.get("app_ids") or [])
        item["done"] += len(result.get("items") or {})
        item["failed"] += len(result.get("failed") or {})
        errors = result.get("errors") or []
        item["errors"] += len(errors)
        if errors:
            item["last_error"] = errors[-1].get("message")
        item["partial"] = item["partial"] or bool(result.get("partial"))
        if row["heartbeat_at"] and (item["heartbeat_at"] is None or row["heartbeat_at"] > item["heartbeat_at"]):
            item["heartbeat_at"] = row["heartbeat_at"]
        item["statuses"].add(row["status"])
    spent = {"card": 0, "search": 0}
    for row in conn.execute(
        """SELECT input->>'launch_id' AS launch_id, kind, COALESCE(sum(attempts), 0) AS n
           FROM gap_tasks WHERE run_id = %(run)s AND key LIKE 'ui-network:%%' GROUP BY 1, 2""",
        {"run": run_id},
    ).fetchall():
        if row["kind"] in spent:
            spent[row["kind"]] += row["n"]
        item = launches.get(row["launch_id"] or "")
        if item is not None and row["kind"] in item["spent"]:
            item["spent"][row["kind"]] = row["n"]
    for item in launches.values():
        statuses = item.pop("statuses")
        item["status"] = ("running" if "running" in statuses else "pending" if "pending" in statuses
                          else "failed" if "failed" in statuses else "cancelled" if "cancelled" in statuses else "done")

    link_rows = links(conn, run_id)
    rows = candidates(conn, run_id, link_rows=link_rows)
    return {
        "run": study,
        "worker": {**worker_state(conn, run_id), "registry": worker_registry(run_id)},
        "spent": spent,
        "launches": list(reversed(list(launches.values()))),
        "result": {
            "candidates": len(rows),
            "checked": sum(1 for r in rows if r["exact_status"] == "done"),
            "stale": sum(1 for r in rows if r["stale"]),
            "exact_state": dict(Counter(r["exact_state"] for r in rows)),
            "absence_state": dict(Counter(r["absence_state"] for r in rows)),
            "links": dict(Counter(r["relation"] for r in link_rows)),
            "links_total": len(link_rows),
        },
    }


def dossier(conn, candidate_id: int, *, rows: list[dict] | None = None) -> dict:
    row = conn.execute("SELECT run_id FROM gap_candidates WHERE id = %s", (candidate_id,)).fetchone()
    if row is None:
        raise LookupError("Кандидат не найден")
    run_id = row["run_id"]
    candidate = next(c for c in (rows if rows is not None else candidates(conn, run_id)) if c["id"] == candidate_id)
    study = run(conn, run_id)
    own_links = [r for r in links(conn, run_id) if r["gp_app_id"] == candidate["gp_app_id"]]
    observation_ids = [i for i in [candidate["observation_id"], *(r["observation_id"] for r in own_links)] if i]
    observations = conn.execute("""SELECT o.id, o.store, o.external_id, o.query, o.fetched_at,
        o.source_event_at, o.content_hash, o.context, o.normalized, o.provenance
        FROM gap_observations o LEFT JOIN gap_tasks t ON t.id = o.task_id
        WHERE o.id = ANY(%s) OR (o.query IS NOT NULL AND t.run_id = %s)
        ORDER BY o.id""", (observation_ids, run_id)).fetchall()
    public_fields = {"app_id", "title", "developer", "genre", "genre_id", "ratings", "reviews", "score", "installs_text",
                     "installs_min", "price", "free", "currency", "summary", "description", "version", "url"}
    for obs in observations:
        obs["normalized"] = {k: v for k, v in (obs["normalized"] or {}).items() if k in public_fields}
    keys = [candidate["gp_app_id"], f"google_play:{candidate['gp_app_id']}"]
    keys += [store.pair_key(candidate["gp_app_id"], l["rustore_package"]) for l in own_links]
    keys += [f"rustore:{l['rustore_package']}" for l in own_links]
    history = conn.execute("""SELECT id, kind, verdict, subject_key, author, basis, decided_at, claim
        FROM gap_decisions WHERE subject_key = ANY(%s) ORDER BY decided_at DESC, id DESC""", (keys,)).fetchall()
    report = conn.execute("SELECT result FROM gap_tasks WHERE run_id = %s AND key = %s AND kind = 'compute'",
                          (run_id, f"analogs:{candidate['gp_app_id']}")).fetchone()
    own_tasks = [t for t in tasks(conn, run_id) if candidate["gp_app_id"] in t["key"]
                 or t["key"].startswith("ui:") or t["kind"] == "search"]
    return {"candidate": candidate, "run": study, "links": own_links, "observations": observations,
            "history": history, "tasks": own_tasks, "report": report["result"] if report else None,
            "taxonomy": study["scope"].get("analog_study", {}).get("taxonomy", {"version": study["taxonomy_version"], "tags": []})}
