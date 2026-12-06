"""Хранилище модуля гэпа: запуск, задачи, наблюдения, кандидаты, связи и решения.

Правила, которые держит этот слой:

* наблюдения только добавляются, а повторная обработка того же получения не создаёт дубль;
* время события у источника остаётся неизвестным, если источник его не отдал;
* ошибка поиска не превращается в «не найдено»;
* пересчёт связи не стирает решение человека, а противоречие помечает связь к перепроверке.
"""

from __future__ import annotations

import hashlib
import json

from psycopg.types.json import Jsonb


def pair_key(gp_app_id: str, rustore_package: str) -> str:
    return f"{gp_app_id}|{rustore_package}"


def content_hash(payload) -> str | None:
    """Стабильный хеш содержимого: одинаковые данные дают одинаковый хеш независимо от порядка ключей."""
    if payload is None:
        return None
    dumped = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()


def absence_from_search(task_status: str, hits: int) -> str:
    """Статус отсутствия по итогам поиска. Незавершённая проверка — это «проверка ограничена»."""
    if task_status != "done":
        return "check_limited"
    return "found" if hits > 0 else "not_found_by_search"


def create_run(conn, *, scope: dict | None = None, lang: str = "ru", country: str = "ru",
               sources: dict | None = None, budget: dict | None = None,
               rule_versions: dict | None = None, taxonomy_version: str | None = None,
               note: str | None = None) -> dict:
    return conn.execute(
        """INSERT INTO gap_runs (scope, lang, country, sources, budget, rule_versions, taxonomy_version, note)
           VALUES (%(scope)s, %(lang)s, %(country)s, %(sources)s, %(budget)s, %(rule_versions)s,
                   %(taxonomy)s, %(note)s)
           RETURNING *""",
        {
            "scope": Jsonb(scope or {}),
            "lang": lang,
            "country": country,
            "sources": Jsonb(sources or {}),
            "budget": Jsonb(budget or {}),
            "rule_versions": Jsonb(rule_versions or {}),
            "taxonomy": taxonomy_version,
            "note": note,
        },
    ).fetchone()


def set_run_status(conn, run_id: int, status: str) -> dict:
    finished = status in ("finished", "failed", "cancelled", "partial")
    return conn.execute(
        """UPDATE gap_runs
           SET status = %(status)s,
               finished_at = CASE
                   WHEN %(status)s = 'running' THEN NULL
                   WHEN %(finished)s THEN COALESCE(finished_at, now())
                   ELSE finished_at
               END
           WHERE id = %(id)s
           RETURNING *""",
        {"status": status, "finished": finished, "id": run_id},
    ).fetchone()


def enqueue_task(conn, run_id: int, kind: str, key: str, input: dict | None = None) -> dict:
    """Постановка задачи. Повтор с тем же ключом возвращает ту же строку, а не создаёт дубль."""
    return conn.execute(
        """INSERT INTO gap_tasks (run_id, kind, key, input)
           VALUES (%(run_id)s, %(kind)s, %(key)s, %(input)s)
           ON CONFLICT (run_id, kind, key) DO UPDATE SET run_id = EXCLUDED.run_id
           RETURNING *""",
        {"run_id": run_id, "kind": kind, "key": key, "input": Jsonb(input or {})},
    ).fetchone()


def start_task(conn, task_id: int) -> dict:
    return conn.execute(
        """UPDATE gap_tasks
           SET status = 'running', attempts = attempts + 1, started_at = COALESCE(started_at, now()),
               heartbeat_at = now(), error = NULL
           WHERE id = %(id)s
           RETURNING *""",
        {"id": task_id},
    ).fetchone()


def finish_task(conn, task_id: int, result: dict | None = None) -> dict:
    return conn.execute(
        """UPDATE gap_tasks
           SET status = 'done', finished_at = now(), heartbeat_at = now(), result = %(result)s, error = NULL
           WHERE id = %(id)s
           RETURNING *""",
        {"id": task_id, "result": Jsonb(result) if result is not None else None},
    ).fetchone()


def fail_task(conn, task_id: int, error: str) -> dict:
    return conn.execute(
        """UPDATE gap_tasks
           SET status = 'failed', finished_at = now(), heartbeat_at = now(), error = %(error)s
           WHERE id = %(id)s
           RETURNING *""",
        {"id": task_id, "error": error},
    ).fetchone()


def release_stale_tasks(conn, stale_sec: int) -> int:
    """Освобождает зависшее выполнение: задача без пульса дольше порога возвращается в ожидание."""
    rows = conn.execute(
        """UPDATE gap_tasks
           SET status = 'pending', error = 'stale heartbeat: выполнение освобождено'
           WHERE status = 'running'
             AND COALESCE(heartbeat_at, started_at) < now() - make_interval(secs => %(sec)s)
           RETURNING id""",
        {"sec": stale_sec},
    ).fetchall()
    return len(rows)


def add_observation(conn, *, store: str, fetch_key: str, external_id: str | None = None,
                    query: str | None = None, context: dict | None = None,
                    normalized: dict | None = None, raw: dict | None = None,
                    source_event_at=None, fetched_at=None, provenance: dict | None = None,
                    task_id: int | None = None) -> dict:
    """Записывает наблюдение. Возвращает строку и флаг `created`.

    Повтор с тем же `fetch_key` в том же магазине ничего не меняет: исходное наблюдение
    остаётся как есть, включая время получения и сырые данные.
    """
    row = conn.execute(
        """INSERT INTO gap_observations
               (store, external_id, query, context, fetch_key, content_hash, source_event_at,
                fetched_at, normalized, raw, provenance, task_id)
           VALUES (%(store)s, %(external_id)s, %(query)s, %(context)s, %(fetch_key)s, %(hash)s,
                   %(source_event_at)s, COALESCE(%(fetched_at)s, now()), %(normalized)s, %(raw)s,
                   %(provenance)s, %(task_id)s)
           ON CONFLICT (store, fetch_key) DO NOTHING
           RETURNING *, true AS created""",
        {
            "store": store,
            "external_id": external_id,
            "query": query,
            "context": Jsonb(context or {}),
            "fetch_key": fetch_key,
            "hash": content_hash(raw if raw is not None else normalized),
            "source_event_at": source_event_at,
            "fetched_at": fetched_at,
            "normalized": Jsonb(normalized) if normalized is not None else None,
            "raw": Jsonb(raw) if raw is not None else None,
            "provenance": Jsonb(provenance or {}),
            "task_id": task_id,
        },
    ).fetchone()
    if row is not None:
        return row
    return conn.execute(
        "SELECT *, false AS created FROM gap_observations WHERE store = %s AND fetch_key = %s",
        (store, fetch_key),
    ).fetchone()


def upsert_candidate(conn, run_id: int, gp_app_id: str, *, absence_state: str = "not_checked",
                     gap_flags=(), profile: dict | None = None, reasons=(), unknowns=(),
                     rule_versions: dict | None = None, observation_id: int | None = None) -> dict:
    return conn.execute(
        """INSERT INTO gap_candidates
               (run_id, gp_app_id, observation_id, absence_state, gap_flags, profile, reasons,
                unknowns, rule_versions)
           VALUES (%(run_id)s, %(app)s, %(obs)s, %(absence)s, %(flags)s, %(profile)s, %(reasons)s,
                   %(unknowns)s, %(versions)s)
           ON CONFLICT (run_id, gp_app_id) DO UPDATE SET
               observation_id = COALESCE(EXCLUDED.observation_id, gap_candidates.observation_id),
               absence_state = EXCLUDED.absence_state,
               gap_flags = EXCLUDED.gap_flags,
               profile = EXCLUDED.profile,
               reasons = EXCLUDED.reasons,
               unknowns = EXCLUDED.unknowns,
               rule_versions = EXCLUDED.rule_versions,
               updated_at = now()
           RETURNING *""",
        {
            "run_id": run_id,
            "app": gp_app_id,
            "obs": observation_id,
            "absence": absence_state,
            "flags": list(gap_flags),
            "profile": Jsonb(profile or {}),
            "reasons": list(reasons),
            "unknowns": list(unknowns),
            "versions": Jsonb(rule_versions or {}),
        },
    ).fetchone()


def set_absence(conn, run_id: int, gp_app_id: str, absence_state: str) -> dict:
    return conn.execute(
        """UPDATE gap_candidates SET absence_state = %(state)s, updated_at = now()
           WHERE run_id = %(run_id)s AND gp_app_id = %(app)s
           RETURNING *""",
        {"state": absence_state, "run_id": run_id, "app": gp_app_id},
    ).fetchone()


def set_candidate_observation(conn, run_id: int, gp_app_id: str, observation_id: int) -> dict | None:
    """Привязывает карточку к кандидату, не трогая накопленные reasons/unknowns."""
    return conn.execute(
        """UPDATE gap_candidates SET observation_id = %(obs)s, updated_at = now()
           WHERE run_id = %(run_id)s AND gp_app_id = %(app)s
           RETURNING *""",
        {"obs": observation_id, "run_id": run_id, "app": gp_app_id},
    ).fetchone()


def record_check(conn, run_id: int, gp_app_id: str, *, absence_state: str, reasons=(),
                 unknowns=()) -> dict | None:
    """Дописывает итог проверки. Прежние reasons/unknowns сохраняются, дубли не добавляются."""
    return conn.execute(
        """UPDATE gap_candidates
           SET absence_state = %(state)s,
               reasons = reasons || (
                   SELECT COALESCE(array_agg(x), '{}') FROM unnest(%(reasons)s::text[]) AS x
                   WHERE NOT (x = ANY(reasons))),
               unknowns = unknowns || (
                   SELECT COALESCE(array_agg(x), '{}') FROM unnest(%(unknowns)s::text[]) AS x
                   WHERE NOT (x = ANY(unknowns))),
               updated_at = now()
           WHERE run_id = %(run_id)s AND gp_app_id = %(app)s
           RETURNING *""",
        {
            "state": absence_state,
            "reasons": list(reasons),
            "unknowns": list(unknowns),
            "run_id": run_id,
            "app": gp_app_id,
        },
    ).fetchone()


def upsert_link(conn, run_id: int, gp_app_id: str, rustore_package: str, relation: str, *,
                confidence: str | None = None, evidence: dict | None = None,
                algorithm_version: str | None = None, observation_id: int | None = None,
                replace_relations: tuple[str, ...] | None = None) -> dict | None:
    """Предложение связи. Решение человека не трогается: противоречие только ставит флаг."""
    evidence = evidence or {}
    ev_hash = content_hash({"relation": relation, "confidence": confidence, "evidence": evidence})
    conn.execute(
        "SELECT id FROM gap_links WHERE run_id = %s AND gp_app_id = %s AND rustore_package = %s FOR UPDATE",
        (run_id, gp_app_id, rustore_package),
    ).fetchone()
    decision = latest_decision(conn, "pair", pair_key(gp_app_id, rustore_package), "link")
    needs_recheck = False
    if decision is not None:
        applies_to = decision["applies_to"] or {}
        decided_hash = applies_to.get("evidence_hash")
        decided_relation = applies_to.get("relation")
        needs_recheck = (decided_hash is not None and decided_hash != ev_hash) or (
            decided_relation is not None and decided_relation != relation
        )
    return conn.execute(
        """INSERT INTO gap_links
               (run_id, gp_app_id, rustore_package, relation, confidence, evidence, evidence_hash,
                algorithm_version, observation_id, needs_recheck)
           VALUES (%(run_id)s, %(app)s, %(pkg)s, %(relation)s, %(confidence)s, %(evidence)s, %(hash)s,
                   %(algo)s, %(obs)s, %(recheck)s)
           ON CONFLICT (run_id, gp_app_id, rustore_package) DO UPDATE SET
               relation = EXCLUDED.relation,
               confidence = EXCLUDED.confidence,
               evidence = EXCLUDED.evidence,
               evidence_hash = EXCLUDED.evidence_hash,
               algorithm_version = EXCLUDED.algorithm_version,
               observation_id = COALESCE(EXCLUDED.observation_id, gap_links.observation_id),
               needs_recheck = EXCLUDED.needs_recheck,
               updated_at = now()
           WHERE %(replace_relations)s::text[] IS NULL OR gap_links.relation = ANY(%(replace_relations)s)
           RETURNING *""",
        {
            "run_id": run_id,
            "app": gp_app_id,
            "pkg": rustore_package,
            "relation": relation,
            "confidence": confidence,
            "evidence": Jsonb(evidence),
            "hash": ev_hash,
            "algo": algorithm_version,
            "obs": observation_id,
            "recheck": needs_recheck,
            "replace_relations": list(replace_relations) if replace_relations is not None else None,
        },
    ).fetchone()


def reconcile_links(conn, run_id: int, gp_app_id: str, proposed: set[str], *, relations=()) -> dict:
    """Убирает связи, которые текущая проверка больше не предлагает.

    Чужие связи (другие виды отношения) не трогаются: сверка касается только тех видов,
    которые порождает вызвавший её шаг. Связь без решения человека удаляется, связь с решением
    помечается к перепроверке — пересчёт не стирает вывод, который человек уже сделал.
    """
    rows = conn.execute(
        """SELECT id, rustore_package FROM gap_links
           WHERE run_id = %(run)s AND gp_app_id = %(app)s AND relation = ANY(%(relations)s) FOR UPDATE""",
        {"run": run_id, "app": gp_app_id, "relations": list(relations)},
    ).fetchall()
    removed: list[str] = []
    flagged: list[str] = []
    for row in rows:
        if row["rustore_package"] in proposed:
            continue
        decision = latest_decision(conn, "pair", pair_key(gp_app_id, row["rustore_package"]), "link")
        if decision is None:
            conn.execute("DELETE FROM gap_links WHERE id = %(id)s", {"id": row["id"]})
            removed.append(row["rustore_package"])
        else:
            conn.execute(
                "UPDATE gap_links SET needs_recheck = true, updated_at = now() WHERE id = %(id)s",
                {"id": row["id"]},
            )
            flagged.append(row["rustore_package"])
    return {"removed": removed, "flagged": flagged}


def record_decision(conn, *, subject_kind: str, subject_key: str, kind: str, verdict: str,
                    claim: str | None = None, basis: str | None = None, note: str | None = None,
                    author: str | None = None, evidence: dict | None = None,
                    applies_to: dict | None = None, versions: dict | None = None) -> dict:
    """Запись решения. Журнал только добавляется: новое решение не правит прежнее."""
    return conn.execute(
        """INSERT INTO gap_decisions
               (subject_kind, subject_key, kind, verdict, claim, basis, note, author, evidence,
                applies_to, versions)
           VALUES (%(sk)s, %(key)s, %(kind)s, %(verdict)s, %(claim)s, %(basis)s, %(note)s, %(author)s,
                   %(evidence)s, %(applies_to)s, %(versions)s)
           RETURNING *""",
        {
            "sk": subject_kind,
            "key": subject_key,
            "kind": kind,
            "verdict": verdict,
            "claim": claim,
            "basis": basis,
            "note": note,
            "author": author,
            "evidence": Jsonb(evidence or {}),
            "applies_to": Jsonb(applies_to or {}),
            "versions": Jsonb(versions or {}),
        },
    ).fetchone()


def latest_decision(conn, subject_kind: str, subject_key: str, kind: str) -> dict | None:
    return conn.execute(
        """SELECT * FROM gap_decisions
           WHERE subject_kind = %(sk)s AND subject_key = %(key)s AND kind = %(kind)s
           ORDER BY decided_at DESC, id DESC
           LIMIT 1""",
        {"sk": subject_kind, "key": subject_key, "kind": kind},
    ).fetchone()


def decide_link(conn, gp_app_id: str, rustore_package: str, verdict: str, *, run_id: int | None = None,
                basis: str | None = None, note: str | None = None, author: str | None = None,
                evidence: dict | None = None, versions: dict | None = None,
                expected_hash: str | None = None) -> dict:
    """Решение по паре карточек. В `applies_to` попадает то, на каких данных оно принято."""
    applies_to: dict = {}
    if run_id is not None:
        link = conn.execute(
            """SELECT relation, evidence_hash FROM gap_links
               WHERE run_id = %(run_id)s AND gp_app_id = %(app)s AND rustore_package = %(pkg)s FOR UPDATE""",
            {"run_id": run_id, "app": gp_app_id, "pkg": rustore_package},
        ).fetchone()
        if expected_hash is not None and (link is None or link["evidence_hash"] != expected_hash):
            raise ValueError("основания связи изменились; перечитайте досье")
        if link is not None:
            applies_to = {"relation": link["relation"], "evidence_hash": link["evidence_hash"]}
    decision = record_decision(
        conn,
        subject_kind="pair",
        subject_key=pair_key(gp_app_id, rustore_package),
        kind="link",
        verdict=verdict,
        basis=basis,
        note=note,
        author=author,
        evidence=evidence,
        applies_to=applies_to,
        versions=versions,
    )
    if applies_to:
        conn.execute(
            """UPDATE gap_links SET needs_recheck = false, updated_at = now()
               WHERE gp_app_id = %(app)s AND rustore_package = %(pkg)s
                 AND evidence_hash = %(hash)s AND relation = %(relation)s""",
            {"app": gp_app_id, "pkg": rustore_package, "hash": applies_to["evidence_hash"],
             "relation": applies_to["relation"]},
        )
    return decision
