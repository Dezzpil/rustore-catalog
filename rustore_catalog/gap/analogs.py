"""Поиск аналогов с закреплёнными источниками, таксономией и границами проверки."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import explain, profiles, store
from .rustore import RuStoreClient

ALGORITHM_VERSION = "analogs-1"
OWNED_RELATIONS = ("direct_analog", "related")


class ResearchRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_budget: int = Field(default=20, ge=0, le=200)
    search_pages: int = Field(default=1, ge=1, le=10)
    card_budget: int = Field(default=40, ge=0, le=500)
    local_limit: int = Field(default=60, ge=1, le=500)
    few_analogs_max: int = Field(default=2, ge=0, le=20)
    max_age_days: int = Field(default=90, ge=1, le=365)
    categories: list[str] = Field(default_factory=list, max_length=25)


def _jsonable(value):
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def study_plan(conn, run_id: int, *, taxonomy_version: str | None = None,
               rules: dict | None = None) -> dict:
    run = conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run_id,)).fetchone()
    if run is None:
        raise ValueError(f"запуск гэпа {run_id} не найден")
    pinned = (run["scope"] or {}).get("analog_study")
    if pinned:
        if taxonomy_version and taxonomy_version != pinned["taxonomy"]["version"]:
            raise ValueError("таксономия уже закреплена; для другого релиза нужен новый запуск")
        if rules and ResearchRules.model_validate(rules).model_dump() != pinned["rules"]:
            raise ValueError("правила исследования уже закреплены; создайте новый запуск")
        return pinned
    version = taxonomy_version or run["taxonomy_version"]
    if version is None:
        row = conn.execute("SELECT version FROM taxonomy_releases ORDER BY released_at DESC, version DESC LIMIT 1").fetchone()
        version = row["version"] if row else None
    release = conn.execute("SELECT * FROM taxonomy_releases WHERE version = %s", (version,)).fetchone()
    if release is None:
        raise ValueError("нет релиза таксономии: сначала утвердите его в разделе разбора")
    tags = conn.execute(
        """SELECT id, name, definition, aliases FROM mechanic_tags
           WHERE id = ANY(%s) AND status = 'approved' ORDER BY id""", (release["tag_ids"],)
    ).fetchall()
    parsed_rules = ResearchRules.model_validate(rules or {}).model_dump()
    for category in parsed_rules["categories"]:
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", category):
            raise ValueError("недопустимый идентификатор жанра")
        if not conn.execute("SELECT 1 FROM categories WHERE source_id = %s OR id = %s", (category, category)).fetchone():
            raise ValueError(f"неизвестный жанр RuStore: {category}")
    return {"taxonomy": {"version": version, "tags": tags}, "rules": parsed_rules,
            "algorithm_version": ALGORITHM_VERSION}


def card_text(observation: dict) -> dict:
    raw = observation.get("raw") or {}
    norm = observation.get("normalized") or {}
    if observation["store"] == "google_play":
        return {"title": norm.get("title"), "summary": norm.get("summary"),
                "description": norm.get("description"), "version": norm.get("version"), "themes": []}
    return {"title": raw.get("appName") or norm.get("title"),
            "summary": raw.get("shortDescription") or norm.get("summary"),
            "description": raw.get("fullDescription") or norm.get("description"),
            "themes": [t.get("label", "") for t in raw.get("seoTags", []) if isinstance(t, dict)] or norm.get("themes", []),
            "version": raw.get("versionName") or norm.get("version")}


class AnalogMatcher:
    def __init__(self, conn, run_id: int, *, rs_client=None, taxonomy_version: str | None = None,
                 rules: dict | None = None):
        self.conn = conn
        self.run_id = run_id
        self._rs = rs_client
        self._own_client = rs_client is None
        self.study = study_plan(conn, run_id, taxonomy_version=taxonomy_version, rules=rules)
        self.taxonomy = self.study["taxonomy"]
        self.rules = self.study["rules"]

    @property
    def rs(self):
        if self._rs is None:
            self._rs = RuStoreClient()
        return self._rs

    def close(self):
        if self._own_client and self._rs is not None:
            self._rs.close()

    def _pin(self):
        study_plan(self.conn, self.run_id, taxonomy_version=self.taxonomy["version"], rules=self.rules)
        self.conn.execute(
            """UPDATE gap_runs SET scope = scope || %(scope)s, taxonomy_version = %(taxonomy)s,
                   rule_versions = rule_versions || %(versions)s WHERE id = %(id)s""",
            {"scope": Jsonb({"analog_study": self.study}), "taxonomy": self.taxonomy["version"],
             "versions": Jsonb({"analogs": ALGORITHM_VERSION}), "id": self.run_id},
        )
        self.conn.commit()

    def _observation(self, observation_id):
        return self.conn.execute("SELECT * FROM gap_observations WHERE id = %s", (observation_id,)).fetchone()

    def _profile(self, observation, *, as_of):
        text = card_text(observation)
        inferred = profiles.infer_profile(text, observation_id=observation["id"], taxonomy=self.taxonomy)
        analysis = (observation.get("context") or {}).get("analysis")
        if analysis:
            result = dict(analysis["result"])
            result["created_at"] = datetime.fromisoformat(result["created_at"])
            observed = profiles.from_analysis(
                result, analysis["evidence"], taxonomy=self.taxonomy, observation_id=observation["id"],
                version=text.get("version"), as_of=as_of, max_age_days=self.rules["max_age_days"],
            )
            if observed:
                for key, value in observed.items():
                    if isinstance(value, dict) and value.get("value") is not None:
                        inferred[key] = value
        decision = self.conn.execute(
            """SELECT * FROM gap_decisions WHERE subject_kind = 'game' AND subject_key = %s
               AND kind = 'fact' AND claim = 'mechanic_profile'
               AND applies_to @> %s ORDER BY decided_at DESC, id DESC LIMIT 1""",
            (f"{observation['store']}:{observation['external_id']}",
             Jsonb({"observation_id": observation["id"], "taxonomy_version": self.taxonomy["version"]})),
        ).fetchone()
        if decision and decision["verdict"] == "confirmed":
            applies = decision["applies_to"] or {}
            if applies.get("observation_id") == observation["id"] and applies.get("taxonomy_version") == self.taxonomy["version"]:
                inferred = profiles.validate_profile(decision["evidence"]["profile"], self.taxonomy)
        for claim in inferred.values():
            if not isinstance(claim, dict) or claim.get("status") != "confirmed":
                continue
            for evidence in claim.get("evidence", []):
                checked = evidence.get("checked_at")
                if checked:
                    checked_at = datetime.fromisoformat(checked)
                    if checked_at > as_of or (as_of - checked_at).days > self.rules["max_age_days"]:
                        claim.update(status="unknown", value=None, evidence=[])
                        break
        return inferred

    def _local_snapshot(self):
        task = store.enqueue_task(self.conn, self.run_id, "compute", "analog-local-catalog")
        if task["status"] == "done":
            return task["result"]
        store.start_task(self.conn, task["id"])
        rows = self.conn.execute(
            """SELECT g.package_name, g.name, g.short_description, g.full_description, g.version_name,
                      g.detail_fetched_at, g.raw,
                      ARRAY(SELECT t.label FROM game_tags gt JOIN tags t ON t.id = gt.tag_id
                            WHERE gt.package_name = g.package_name ORDER BY t.id) AS themes,
                      (SELECT row_to_json(a) FROM analysis_results a WHERE a.package_name = g.package_name
                         AND a.status = 'ok' AND a.taxonomy_version = %(taxonomy)s
                         ORDER BY a.created_at DESC, a.id DESC LIMIT 1) AS analysis
               FROM games g ORDER BY g.package_name""", {"taxonomy": self.taxonomy["version"]}
        ).fetchall()
        for row in rows:
            if row["analysis"]:
                row["analysis_evidence"] = self.conn.execute(
                    """SELECT result_id, evidence_id, kind, caption FROM analysis_evidence
                       WHERE result_id = %s AND NOT suppressed ORDER BY id""", (row["analysis"]["id"],)
                ).fetchall()
        obs = store.add_observation(
            self.conn, store="rustore", fetch_key=f"analog-local:{self.run_id}", raw=_jsonable(rows),
            provenance={"source": "local_catalog", "source_times": "detail_fetched_at каждого элемента; NULL означает неизвестно"},
            task_id=task["id"],
        )
        result = {"observation_id": obs["id"], "games": len(rows)}
        store.finish_task(self.conn, task["id"], result)
        self.conn.commit()
        return result

    def _local(self, profile, as_of):
        snapshot = self._local_snapshot()
        rows = self._observation(snapshot["observation_id"])["raw"]
        saved = self.conn.execute(
            """SELECT o.* FROM gap_observations o LEFT JOIN gap_tasks t ON t.id = o.task_id
               WHERE o.store = 'rustore' AND o.external_id IS NOT NULL
                 AND (t.run_id = %s OR o.fetch_key LIKE %s) ORDER BY o.id DESC""",
            (self.run_id, f"analog-local:{self.run_id}:%"),
        ).fetchall()
        by_package = {}
        for obs in saved:
            by_package.setdefault(obs["external_id"], []).append(obs)
        matches, unresolved = [], []
        for row in rows:
            text = {"title": row["name"], "summary": row["short_description"],
                    "description": row["full_description"], "themes": row["themes"]}
            inferred = profiles.infer_profile(text, observation_id=snapshot["observation_id"], taxonomy=self.taxonomy)
            if row.get("analysis"):
                observed = profiles.from_analysis(
                    row["analysis"], row.get("analysis_evidence", []), taxonomy=self.taxonomy,
                    observation_id=snapshot["observation_id"], version=row["version_name"],
                    as_of=as_of, max_age_days=self.rules["max_age_days"],
                )
                if observed:
                    for key, claim in observed.items():
                        if isinstance(claim, dict) and claim.get("value") is not None:
                            inferred[key] = claim
            for obs in by_package.get(row["package_name"], []):
                if row["version_name"] and card_text(obs).get("version") == row["version_name"]:
                    observed = self._profile(obs, as_of=as_of)
                    for key, claim in observed.items():
                        if isinstance(claim, dict) and claim.get("value") is not None:
                            if claim.get("status") == "confirmed" or inferred.get(key, {}).get("value") is None:
                                inferred[key] = claim
                    break
            if not inferred["primary_mechanic"].get("value"):
                unresolved.append({"package_name": row["package_name"], "reason": "локальная механика неизвестна"})
            if profiles.compare_profiles(profile, inferred)["relation"]:
                matches.append(row)
        selected = []
        for row in matches[:self.rules["local_limit"]]:
            analysis = None
            if row.get("analysis"):
                analysis = {"result": row["analysis"], "evidence": row.get("analysis_evidence", [])}
            obs = store.add_observation(
                self.conn, store="rustore", fetch_key=f"analog-local:{self.run_id}:{row['package_name']}",
                external_id=row["package_name"], source_event_at=row["detail_fetched_at"],
                normalized={"title": row["name"], "summary": row["short_description"],
                            "description": row["full_description"], "themes": row["themes"], "version": row["version_name"]},
                raw=row["raw"], context={"analysis": analysis},
                provenance={"source": "local_catalog", "snapshot_observation_id": snapshot["observation_id"],
                            "source_fetched_at": row["detail_fetched_at"]},
            )
            selected.append({"package_name": row["package_name"], "observation_id": obs["id"]})
        self.conn.commit()
        return {"candidates": selected, "matched": len(matches), "viewed": len(selected),
                "unresolved": unresolved, "complete": not unresolved and len(matches) <= self.rules["local_limit"],
                **snapshot}

    def _used(self, kind, prefix):
        return self.conn.execute(
            "SELECT COALESCE(sum(attempts), 0) AS n FROM gap_tasks WHERE run_id = %s AND kind = %s AND key LIKE %s",
            (self.run_id, kind, prefix + "%"),
        ).fetchone()["n"]

    def _search(self, kind, query):
        key = "analog-search:" + store.content_hash({"kind": kind, "query": query, "pages": self.rules["search_pages"]})
        task = store.enqueue_task(self.conn, self.run_id, "search", key, {"kind": kind, "query": query})
        if task["status"] == "done":
            return task["result"]
        result = {"kind": kind, "query": query, "pages_viewed": 0, "total_pages": None,
                  "candidates": [], "rejected": [], "observation_ids": [], "complete": False}
        if self._used("search", "analog-search:") >= self.rules["query_budget"]:
            return {**result, "error": "исчерпан бюджет запросов"}
        store.start_task(self.conn, task["id"])
        self.conn.commit()
        try:
            for page in range(1, self.rules["search_pages"] + 1):
                data = self.rs.category_page(query, page) if kind == "genre" else self.rs.search_page(query, page)
                if data.get("page") != page - 1:
                    raise ValueError("источник вернул другую страницу")
                if not isinstance(data.get("total_pages"), int) or data["total_pages"] < 0:
                    raise ValueError("источник не сообщил глубину выдачи")
                obs = store.add_observation(
                    self.conn, store="rustore", fetch_key=f"{task['id']}:{task['attempts'] + 1}:{page}",
                    query=query, context={"kind": kind, "page": page, "total_pages": data["total_pages"]},
                    raw=data, task_id=task["id"], provenance={"adapter": "rustore", "purpose": "analogs"},
                )
                result["observation_ids"].append(obs["id"])
                result["fetched_at"] = obs["fetched_at"].isoformat()
                result["pages_viewed"] += 1
                result["total_pages"] = data["total_pages"]
                for app in data["apps"]:
                    package = app.get("packageName")
                    if not package:
                        continue
                    item = {"package_name": package, "name": app.get("appName"), "page": page}
                    if app.get("appType") == "GAMES":
                        result["candidates"].append(item)
                    else:
                        result["rejected"].append({**item, "reason": "не игра"})
                self.conn.commit()
                if page >= data["total_pages"]:
                    result["complete"] = True
                    break
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
            store.fail_task(self.conn, task["id"], result["error"])
            self.conn.commit()
            return result
        store.finish_task(self.conn, task["id"], result)
        self.conn.commit()
        return result

    def _card(self, package):
        cached = self.conn.execute(
            """SELECT result FROM gap_tasks WHERE run_id = %s AND kind = 'card'
               AND key = %s AND status = 'done'""", (self.run_id, f"rs-card:{package}")
        ).fetchone()
        if cached:
            return cached["result"]
        task = store.enqueue_task(self.conn, self.run_id, "card", f"analog-card:{package}")
        if task["status"] == "done":
            return task["result"]
        if self._used("card", "analog-card:") >= self.rules["card_budget"]:
            return {"found": False, "error": "исчерпан бюджет карточек"}
        store.start_task(self.conn, task["id"])
        self.conn.commit()
        try:
            raw = self.rs.card(package)
            result = {"found": False}
            if raw is not None:
                if raw.get("packageName") != package or raw.get("appType") != "GAMES":
                    raise ValueError("карточка не соответствует пакету игры")
                obs = store.add_observation(
                    self.conn, store="rustore", fetch_key=f"analog-card:{task['id']}:{task['attempts'] + 1}",
                    external_id=package, raw=raw, task_id=task["id"], provenance={"adapter": "rustore.card"},
                )
                result = {"found": True, "observation_id": obs["id"]}
        except Exception as exc:
            store.fail_task(self.conn, task["id"], f"{type(exc).__name__}: {exc}")
            self.conn.commit()
            return {"found": False, "error": f"{type(exc).__name__}: {exc}"}
        store.finish_task(self.conn, task["id"], result)
        self.conn.commit()
        return result

    def match(self, gp_app_id: str, *, force=False):
        lock = f"gap-analogs:{self.run_id}"
        if not self.conn.execute("SELECT pg_try_advisory_lock(hashtextextended(current_schema() || ':' || %s, 0)) AS locked", (lock,)).fetchone()["locked"]:
            raise ValueError("проверка аналогов этого запуска уже выполняется")
        try:
            return self._match(gp_app_id, force=force)
        finally:
            self.conn.execute("SELECT pg_advisory_unlock(hashtextextended(current_schema() || ':' || %s, 0))", (lock,))

    def _match(self, gp_app_id, *, force):
        candidate = self.conn.execute(
            "SELECT * FROM gap_candidates WHERE run_id = %s AND gp_app_id = %s", (self.run_id, gp_app_id)
        ).fetchone()
        if candidate is None:
            raise ValueError(f"кандидата {gp_app_id} нет в запуске {self.run_id}")
        self._pin()
        task = store.enqueue_task(self.conn, self.run_id, "compute", f"analogs:{gp_app_id}")
        if task["status"] == "done" and not force:
            return task["result"]
        store.start_task(self.conn, task["id"])
        store.set_run_status(self.conn, self.run_id, "running")
        self.conn.commit()
        try:
            result = self._compute(candidate)
            self.conn.execute(
                """UPDATE gap_candidates SET profile = %(profile)s, gap_flags = %(flags)s,
                       reasons = %(reasons)s, unknowns = %(unknowns)s,
                       rule_versions = rule_versions || %(versions)s, updated_at = now()
                   WHERE id = %(id)s""",
                {"profile": Jsonb(result["profile"]), "flags": result["gap_flags"],
                 "reasons": result["reasons"], "unknowns": result["unknowns"],
                 "versions": Jsonb({"analogs": ALGORITHM_VERSION}), "id": candidate["id"]},
            )
            store.finish_task(self.conn, task["id"], result)
            incomplete = self.conn.execute(
                """SELECT count(*) AS n FROM gap_candidates c LEFT JOIN gap_tasks t
                       ON t.run_id = c.run_id AND t.kind = 'compute' AND t.key = 'analogs:' || c.gp_app_id
                   WHERE c.run_id = %s AND (t.status IS DISTINCT FROM 'done'
                       OR t.result->'search'->>'complete' IS DISTINCT FROM 'true')""", (self.run_id,)
            ).fetchone()["n"]
            store.set_run_status(self.conn, self.run_id, "partial" if incomplete else "finished")
            self.conn.commit()
            return result
        except Exception as exc:
            self.conn.rollback()
            store.fail_task(self.conn, task["id"], f"{type(exc).__name__}: {exc}")
            store.set_run_status(self.conn, self.run_id, "partial")
            self.conn.commit()
            raise

    def _compute(self, candidate):
        app_id = candidate["gp_app_id"]
        now = datetime.now(timezone.utc)
        observation = self._observation(candidate["observation_id"]) if candidate["observation_id"] else None
        profile = self._profile(observation, as_of=now) if observation else profiles.infer_profile(
            {}, observation_id=0, taxonomy=self.taxonomy
        )
        primary = profile["primary_mechanic"].get("value")
        search = {"complete": False, "state": "check_limited", "queries": [], "limits": self.rules,
                  "unknowns": [], "reviewed_candidates": 0}
        local = {"candidates": [], "complete": False}
        found = {}
        if primary:
            local = self._local(profile, now)
            found = {item["package_name"]: item for item in local["candidates"]}
            tag = next(t for t in self.taxonomy["tags"] if t["id"] == primary)
            queries = list(dict.fromkeys([tag["name"], tag["id"].replace("_", " "), *tag["aliases"]]))
            for kind, query in [("mechanic", q) for q in queries] + [("genre", c) for c in self.rules["categories"]]:
                result = self._search(kind, query)
                search["queries"].append(result)
                for item in result["candidates"]:
                    found.setdefault(item["package_name"], item)
            search["complete"] = all(q["complete"] for q in search["queries"])
            for query in search["queries"]:
                fetched = query.get("fetched_at")
                if fetched and (now - datetime.fromisoformat(fetched)).days > self.rules["max_age_days"]:
                    search["complete"] = False
                    search["unknowns"].append(f"выдача запроса «{query['query']}» устарела; нужен новый запуск")
            if observation and (now - observation["fetched_at"]).days > self.rules["max_age_days"]:
                search["complete"] = False
                search["unknowns"].append("карточка Google Play устарела; нужен новый запуск")
        else:
            search["unknowns"].append("основная механика не определена в закреплённом релизе таксономии")
        links = self.conn.execute("SELECT * FROM v_gap_links WHERE run_id = %s AND gp_app_id = %s", (self.run_id, app_id)).fetchall()
        exact_packages = {l["rustore_package"]: l for l in links if l["relation"] not in OWNED_RELATIONS}
        accepted, rejected, unresolved = [], [], []
        resolved_local = set()
        for package, hit in found.items():
            if package == app_id or package in exact_packages:
                exact_link = exact_packages.get(package)
                if not exact_link or (exact_link["relation"] != "same_package" and exact_link["effective_state"] != "confirmed"):
                    unresolved.append({**hit, "reason": "точное совпадение не подтверждено; аналог требует отдельной проверки"})
                    search["complete"] = False
                continue
            card = self._card(package)
            if not card.get("found"):
                unresolved.append({**hit, "reason": card.get("error", "карточка не найдена, кандидат требует проверки")})
                search["complete"] = False
                continue
            obs = self._observation(card["observation_id"])
            if (now - obs["fetched_at"]).days > self.rules["max_age_days"]:
                search["complete"] = False
                search["unknowns"].append(f"карточка {package} устарела; нужен новый запуск")
            # Профиль разбора привязан к локальному снимку, а не к вновь полученной версии карточки.
            other_profile = self._profile(obs, as_of=now)
            if hit.get("observation_id"):
                local_obs = self._observation(hit["observation_id"])
                local_version = card_text(local_obs).get("version")
                if local_version and local_version == card_text(obs).get("version"):
                    local_profile = self._profile(local_obs, as_of=now)
                    for key, claim in local_profile.items():
                        if isinstance(claim, dict) and claim.get("value") is not None:
                            if claim.get("status") == "confirmed" or other_profile.get(key, {}).get("value") is None:
                                other_profile[key] = claim
            comparison = profiles.compare_profiles(profile, other_profile)
            if other_profile["primary_mechanic"].get("value"):
                resolved_local.add(package)
            search["reviewed_candidates"] += 1
            relation = comparison["relation"]
            if relation is None:
                # Неопределённая механика в проверенной карточке не означает отсутствие аналога.
                if not other_profile["primary_mechanic"].get("value"):
                    unresolved.append({**hit, "observation_id": obs["id"], "reason": "механика карточки неизвестна"})
                    search["complete"] = False
                else:
                    rejected.append({**hit, "observation_id": obs["id"], "reason": "нет совпадения механики и цикла", "comparison": comparison})
                continue
            raw = obs["raw"] or {}
            aggregator = raw.get("aggregatorInfo")
            evidence = {"comparison": comparison, "profile": other_profile, "gp_profile": profile,
                        "card_verified": True, "source_known": not isinstance(aggregator, dict) or bool(aggregator.get("source")),
                        "aggregator_source": aggregator.get("source") if isinstance(aggregator, dict) else None,
                        "rs_name": raw.get("appName"), "gp_observation_id": candidate["observation_id"],
                        "rs_observation_id": obs["id"], "local_observation_id": hit.get("observation_id")}
            link = store.upsert_link(self.conn, self.run_id, app_id, package, relation,
                                     confidence="medium" if relation == "direct_analog" else "low", evidence=evidence,
                                     algorithm_version=ALGORITHM_VERSION, observation_id=obs["id"],
                                     replace_relations=OWNED_RELATIONS)
            if link is None:
                unresolved.append({**hit, "reason": "параллельная проверка изменила вид связи; нужен пересчёт"})
                search["complete"] = False
            else:
                accepted.append({"package_name": package, "relation": relation, "evidence": evidence})
            self.conn.execute("UPDATE gap_tasks SET heartbeat_at = now() WHERE run_id = %s AND key = %s",
                              (self.run_id, f"analogs:{app_id}"))
            self.conn.commit()
        if primary:
            local["unresolved"] = [item for item in local["unresolved"] if item["package_name"] not in resolved_local]
            local["complete"] = not local["unresolved"] and local["viewed"] == local["matched"]
            search["complete"] = search["complete"] and local["complete"]
        search["local"] = local
        search["unresolved"] = unresolved
        if unresolved:
            search["unknowns"].append(f"кандидатов без завершённой проверки: {len(unresolved)}")
        if not search["complete"]:
            search["unknowns"].append("поиск ограничен: см. глубину, бюджет и непроверенные карточки")
        search["state"] = "found" if accepted else "not_found_by_search" if search["complete"] else "check_limited"
        reconciled = store.reconcile_links(
            self.conn, self.run_id, app_id,
            {a["package_name"] for a in accepted} | {u["package_name"] for u in unresolved},
            relations=OWNED_RELATIONS,
        ) if search["complete"] else {"removed": [], "flagged": []}
        links = self.conn.execute("SELECT * FROM v_gap_links WHERE run_id = %s AND gp_app_id = %s ORDER BY id", (self.run_id, app_id)).fetchall()
        for link in links:
            if link["relation"] not in OWNED_RELATIONS and link["observation_id"]:
                raw = self._observation(link["observation_id"])["raw"] or {}
                aggregator = raw.get("aggregatorInfo")
                link["evidence"] = {**link["evidence"], "card_verified": raw.get("appType") == "GAMES",
                                    "source_known": bool(raw) and (not isinstance(aggregator, dict) or bool(aggregator.get("source"))),
                                    "aggregator_source": aggregator.get("source") if isinstance(aggregator, dict) else None}
        exact_task = self.conn.execute(
            "SELECT result FROM gap_tasks WHERE run_id = %s AND key = %s AND status = 'done'",
            (self.run_id, f"match:{app_id}"),
        ).fetchone()
        identities = self.conn.execute(
            """SELECT DISTINCT ON (subject_key) id, verdict, evidence FROM gap_decisions
               WHERE subject_kind = 'pair' AND kind = 'fact' AND claim = 'same_product'
               ORDER BY subject_key, decided_at DESC, id DESC"""
        ).fetchall()
        identities = [{**i["evidence"], "decision_id": i["id"], "verdict": i["verdict"]} for i in identities]
        explanation = explain.explain(profile, links=links, search=search,
                                      exact=exact_task["result"] if exact_task else None,
                                      rules=self.rules, identities=identities)
        return _jsonable({**explanation, "gp_app_id": app_id, "profile": profile, "links": links,
                          "accepted": accepted, "rejected": rejected, "reconciled": reconciled,
                          "taxonomy": self.taxonomy, "algorithm_version": ALGORITHM_VERSION,
                          "computed_at": now.isoformat()})
