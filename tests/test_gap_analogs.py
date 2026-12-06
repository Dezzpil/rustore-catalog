"""Этап 3: границы поиска, неизменяемый снимок и контракты runner.

Используется rollback-safe conn из conftest: commit/rollback runner не могут
сохранить тестовую схему. Сеть всегда заменена FakeRS.
"""

from copy import deepcopy
from datetime import datetime, timezone

import pytest
from psycopg.types.json import Jsonb

from rustore_catalog.gap import analogs, review, store


DESCRIPTION = "Три в ряд. Собирайте три в ряд. Собирайте ресурсы."
CORE_LOOP = ["составлять ряды из трех", "собирать ресурсы"]
QUERIES = ["Три в ряд", "match3", "match-3"]


@pytest.fixture
def conn(conn):
    """Дополнить изолированную транзакцию своей, а не public-таксономией."""
    assert conn.info.host == "localhost" and conn.info.port == 5439
    assert conn.info.dbname == "gap"
    assert conn.execute("SELECT current_schema() AS name").fetchone()["name"].startswith("analysis_test_")
    conn.execute(
        """INSERT INTO mechanic_tags (id, name, definition, aliases, status)
           VALUES ('match3', 'Три в ряд', 'Составлять ряды одинаковых фишек', ARRAY['match-3'], 'approved')"""
    )
    conn.execute(
        """INSERT INTO taxonomy_releases (version, tag_ids, tag_count)
           VALUES ('test-1', ARRAY['match3'], 1)"""
    )
    yield conn


@pytest.fixture(autouse=True)
def no_real_rustore(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("тест попытался создать настоящий RuStoreClient")

    monkeypatch.setattr(analogs, "RuStoreClient", forbidden)


@pytest.fixture
def run(conn):
    return store.create_run(conn, taxonomy_version="test-1")


def add_candidate(conn, run, app_id="com.gp.puzzle", *, description=DESCRIPTION):
    obs = store.add_observation(
        conn, store="google_play", fetch_key=f"gp-card:{run['id']}:{app_id}", external_id=app_id,
        normalized={"app_id": app_id, "title": "Garden Puzzle", "description": description, "version": "1.0"},
        raw={"appId": app_id, "title": "Garden Puzzle", "description": description, "version": "1.0"},
    )
    return store.upsert_candidate(conn, run["id"], app_id, observation_id=obs["id"])


def manual_profile_payload(observation_id):
    evidence = {"source": "manual", "version": "1.0", "checked_at": datetime.now(timezone.utc).isoformat(),
                "note": "На версии 1.0 вручную проверены ряды фишек и сбор ресурсов."}
    return {
        "kind": "profile", "author": "QA", "basis": "Ручное наблюдение версии 1.0",
        "observation_id": observation_id,
        "profile": {
            "taxonomy_version": "test-1",
            "primary_mechanic": {"status": "confirmed", "value": "match3", "evidence": [deepcopy(evidence)]},
            "core_loop": {"status": "confirmed", "value": list(CORE_LOOP), "evidence": [deepcopy(evidence)]},
        },
    }


def rs_card(package, *, name="Other Puzzle", description=DESCRIPTION):
    return {"appType": "GAMES", "packageName": package, "appName": name,
            "fullDescription": description, "versionName": "1.0"}


def add_local(conn, package="com.rs.local", *, description=DESCRIPTION):
    # Механики находятся по description, а не по общему жанру или названию.
    conn.execute(
        """INSERT INTO games (package_name, name, url, full_description, version_name, raw)
           VALUES (%s, 'Local Garden', %s, %s, '1.0', %s)""",
        (package, f"https://www.rustore.ru/catalog/app/{package}", description, Jsonb({})),
    )
    return package


class FakeRS:
    """Ровно контракт адаптера: нулевая page в dictionary и отдельная карточка."""

    def __init__(self, *, cards=None, apps=(), total_pages=1, search_error=None, card_error=None):
        self.cards = cards or {}
        self.apps = list(apps)
        self.total_pages = total_pages
        self.search_error = search_error
        self.card_error = card_error
        self.search_calls = []
        self.card_calls = []

    def search_page(self, query, page=1):
        self.search_calls.append((query, page))
        if self.search_error:
            raise self.search_error
        return {"page": page - 1, "total_pages": self.total_pages, "apps": deepcopy(self.apps)}

    def card(self, package):
        self.card_calls.append(package)
        if self.card_error:
            raise self.card_error
        return deepcopy(self.cards.get(package))


def test_gp_only_candidate_never_writes_games(conn, run):
    candidate = add_candidate(conn, run)
    rs = FakeRS()

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])

    assert report["profile"]["primary_mechanic"]["value"] == "match3"
    assert report["profile"]["core_loop"]["value"] == CORE_LOOP
    assert report["accepted"] == []
    assert rs.search_calls == [(q, 1) for q in QUERIES]
    assert rs.card_calls == []
    assert conn.execute("SELECT package_name FROM games").fetchall() == []
    assert conn.execute("SELECT gp_app_id FROM gap_candidates").fetchone()["gp_app_id"] == candidate["gp_app_id"]


def test_local_description_and_external_game_found_without_catalog_writes(conn, run):
    local = add_local(conn)
    external = "com.rs.external"
    candidate = add_candidate(conn, run)
    cards = {pkg: rs_card(pkg) for pkg in (local, external)}
    rs = FakeRS(cards=cards, apps=[cards[external]])
    before = conn.execute("SELECT * FROM games ORDER BY package_name").fetchall()

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])

    assert {a["package_name"]: a["relation"] for a in report["accepted"]} == {
        local: "direct_analog", external: "direct_analog",
    }
    links = conn.execute("SELECT * FROM v_gap_links ORDER BY rustore_package").fetchall()
    assert {link["effective_state"] for link in links} == {"proposed"}
    for link in links:
        assert link["evidence"]["card_verified"] is True
        assert link["evidence"]["comparison"]["shared_loop"] == sorted(CORE_LOOP)
        assert link["observation_id"] == link["evidence"]["rs_observation_id"]
        assert link["evidence"]["gp_observation_id"] == candidate["observation_id"]
    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    assert conn.execute("SELECT * FROM games ORDER BY package_name").fetchall() == before
    assert set(rs.card_calls) == {local, external}


def test_two_gp_candidates_share_mechanic_search_and_card_cache(conn, run):
    first = add_candidate(conn, run, "com.gp.first")
    second = add_candidate(conn, run, "com.gp.second")
    card = rs_card("com.rs.shared")
    rs = FakeRS(cards={card["packageName"]: card}, apps=[card])
    matcher = analogs.AnalogMatcher(conn, run["id"], rs_client=rs)

    for candidate in (first, second):
        report = matcher.match(candidate["gp_app_id"])
        assert [a["package_name"] for a in report["accepted"]] == [card["packageName"]]

    assert rs.search_calls == [(q, 1) for q in QUERIES]
    assert rs.card_calls == [card["packageName"]]
    assert {r["gp_app_id"] for r in conn.execute("SELECT gp_app_id FROM gap_links").fetchall()} == {
        first["gp_app_id"], second["gp_app_id"],
    }


def test_repeat_and_force_reuse_network_and_original_local_snapshot(conn, run):
    local = add_local(conn)
    candidate = add_candidate(conn, run)
    rs = FakeRS(cards={local: rs_card(local)})
    matcher = analogs.AnalogMatcher(conn, run["id"], rs_client=rs)
    first = matcher.match(candidate["gp_app_id"])
    observations = conn.execute("SELECT * FROM gap_observations ORDER BY id").fetchall()
    calls = (list(rs.search_calls), list(rs.card_calls))

    conn.execute("UPDATE games SET name = 'Changed', full_description = 'Гонки', raw = '{}'::jsonb")
    add_local(conn, "com.rs.added.later")
    rs.cards[local] = rs_card(local, description="Гонки")

    assert matcher.match(candidate["gp_app_id"]) == first
    forced = matcher.match(candidate["gp_app_id"], force=True)
    assert {k: v for k, v in forced.items() if k != "computed_at"} == {
        k: v for k, v in first.items() if k != "computed_at"
    }
    assert (rs.search_calls, rs.card_calls) == calls
    assert conn.execute("SELECT * FROM gap_observations ORDER BY id").fetchall() == observations
    assert [a["package_name"] for a in forced["accepted"]] == [local]


@pytest.mark.parametrize("failure", [
    "card_budget", "card_error", "search_error", "truncated_page", "query_budget", "unknown_card",
])
def test_incomplete_search_keeps_unknowns_and_never_claims_few_analogs(conn, run, failure):
    candidate = add_candidate(conn, run)
    review.apply_review(conn, run["id"], manual_profile_payload(candidate["observation_id"]))
    card = rs_card("com.rs.unresolved")
    rules = {}
    options = {}
    if failure in {"card_budget", "card_error", "unknown_card"}:
        options = {"cards": {card["packageName"]: card}, "apps": [card]}
    if failure == "card_budget":
        rules["card_budget"] = 0
    elif failure == "card_error":
        options["card_error"] = RuntimeError("503 card unavailable")
    elif failure == "search_error":
        options["search_error"] = RuntimeError("429 search throttled")
    elif failure == "truncated_page":
        options["total_pages"] = 2
    elif failure == "query_budget":
        rules["query_budget"] = 1
    else:
        card["fullDescription"] = "Красивый сад и приключения."
    rs = FakeRS(**options)

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs, rules=rules).match(candidate["gp_app_id"])

    assert report["profile"]["primary_mechanic"]["status"] == "confirmed"
    assert report["profile"]["core_loop"]["status"] == "confirmed"
    assert report["search"]["complete"] is False
    assert report["search"]["state"] == "check_limited"
    assert "few_direct_analogs" not in report["gap_flags"]
    assert report["search"]["unknowns"] and report["unknowns"]
    assert report["profile"]["offline"]["status"] == "unknown"
    assert report["profile"]["offline"]["value"] is None
    assert report["accepted"] == []
    if failure in {"card_budget", "card_error", "unknown_card"}:
        unresolved = report["search"]["unresolved"]
        assert [item["package_name"] for item in unresolved] == [card["packageName"]]
        reason = {"card_budget": "бюджет карточек", "card_error": "503", "unknown_card": "механика карточки неизвестна"}
        assert reason[failure] in unresolved[0]["reason"]
        assert rs.card_calls == ([] if failure == "card_budget" else [card["packageName"]])
    elif failure == "search_error":
        assert all("429" in q["error"] for q in report["search"]["queries"])
        assert {row["status"] for row in conn.execute("SELECT status FROM gap_tasks WHERE kind = 'search'").fetchall()} == {"failed"}
    elif failure == "truncated_page":
        assert all(q["pages_viewed"] == 1 and q["total_pages"] == 2 for q in report["search"]["queries"])
    else:
        assert rs.search_calls == [(QUERIES[0], 1)]
        assert any("бюджет запросов" in q.get("error", "") for q in report["search"]["queries"])


def test_completed_empty_search_can_report_few_analogs_only_with_confirmed_profile(conn, run):
    candidate = add_candidate(conn, run)
    matcher = analogs.AnalogMatcher(conn, run["id"], rs_client=FakeRS())
    inferred = matcher.match(candidate["gp_app_id"])
    assert inferred["search"]["complete"] is True
    assert "few_direct_analogs" not in inferred["gap_flags"]

    review.apply_review(conn, run["id"], manual_profile_payload(candidate["observation_id"]))
    confirmed = matcher.match(candidate["gp_app_id"])

    assert confirmed["search"]["complete"] is True
    assert "few_direct_analogs" in confirmed["gap_flags"]
    assert confirmed["supply"]["confirmed_products"] == 0


def test_mechanic_outside_taxonomy_is_unknown_without_network(conn, run):
    candidate = add_candidate(conn, run, description="Merge. Объединяйте одинаковые предметы.")
    rs = FakeRS()

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])

    assert report["profile"]["primary_mechanic"]["status"] == "unknown"
    assert report["profile"]["primary_mechanic"]["value"] is None
    assert report["search"]["state"] == "check_limited"
    assert report["search"]["complete"] is False
    assert report["search"]["queries"] == []
    assert report["unknowns"]
    assert "few_direct_analogs" not in report["gap_flags"]
    assert rs.search_calls == rs.card_calls == []
    assert conn.execute("SELECT * FROM gap_tasks WHERE kind IN ('search', 'card')").fetchall() == []


def test_missing_taxonomy_release_rejects_plan_without_network_or_writes(conn, run):
    add_candidate(conn, run)
    conn.execute("DELETE FROM taxonomy_releases WHERE version = 'test-1'")
    before = conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run["id"],)).fetchone()
    rs = FakeRS()

    with pytest.raises(ValueError, match="нет релиза таксономии"):
        analogs.AnalogMatcher(conn, run["id"], rs_client=rs)

    assert rs.search_calls == rs.card_calls == []
    assert conn.execute("SELECT * FROM gap_tasks").fetchall() == []
    assert conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run["id"],)).fetchone() == before


def test_pinned_rules_and_taxonomy_cannot_be_replaced(conn, run):
    candidate = add_candidate(conn, run)
    rs = FakeRS()
    analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])
    before = conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run["id"],)).fetchone()

    with pytest.raises(ValueError, match="правила.*закреплены"):
        analogs.AnalogMatcher(conn, run["id"], rs_client=rs, rules={"query_budget": 1})
    with pytest.raises(ValueError, match="таксономия.*закреплена"):
        analogs.AnalogMatcher(conn, run["id"], rs_client=rs, taxonomy_version="different-release")

    assert conn.execute("SELECT * FROM gap_runs WHERE id = %s", (run["id"],)).fetchone() == before
    assert rs.search_calls == [(q, 1) for q in QUERIES]


@pytest.mark.parametrize("relation", ["same_package", "possible_match", "other_build"])
def test_analogs_does_not_overwrite_or_reconcile_exact_links(conn, run, relation):
    candidate = add_candidate(conn, run)
    package = candidate["gp_app_id"] if relation == "same_package" else "com.rs.exact"
    card = rs_card(package)
    observation = store.add_observation(
        conn, store="rustore", fetch_key=f"exact:{package}", external_id=package, raw=card,
    )
    store.upsert_link(conn, run["id"], candidate["gp_app_id"], package, relation,
                      confidence="high", evidence={"exact": True}, algorithm_version="exact-test",
                      observation_id=observation["id"])
    before = conn.execute("SELECT * FROM gap_links").fetchone()
    rs = FakeRS(cards={package: card}, apps=[card])
    matcher = analogs.AnalogMatcher(conn, run["id"], rs_client=rs)

    matcher.match(candidate["gp_app_id"])
    matcher.match(candidate["gp_app_id"], force=True)

    assert conn.execute("SELECT * FROM gap_links").fetchone() == before
    assert rs.card_calls == []
    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []


@pytest.mark.parametrize("kind", ["search", "card"])
def test_failed_retries_consume_attempt_budget(conn, run, monkeypatch, kind):
    rs = FakeRS(total_pages=3, card_error=RuntimeError("503 card unavailable"))
    search_page = rs.search_page

    def fail_second_page(query, page=1):
        result = search_page(query, page)
        if page == 2:
            raise RuntimeError("503 second page unavailable")
        return result

    monkeypatch.setattr(rs, "search_page", fail_second_page)
    matcher = analogs.AnalogMatcher(
        conn, run["id"], rs_client=rs,
        rules={"query_budget": 2, "card_budget": 2, "search_pages": 2},
    )

    def attempt(subject):
        return matcher._search("mechanic", subject) if kind == "search" else matcher._card(subject)

    subject = QUERIES[0] if kind == "search" else "com.rs.retry"
    for _ in range(2):
        assert "503" in attempt(subject)["error"]
    # И повтор той же задачи, и новая задача должны остановиться без сети.
    blocked = [attempt(subject), attempt("another" if kind == "search" else "com.rs.another")]

    if kind == "search":
        # Бюджет — две попытки задач, не два HTTP-запроса; максимум две страницы на попытку.
        assert rs.search_calls == [(subject, 1), (subject, 2)] * 2
        assert rs.card_calls == []
    else:
        assert rs.card_calls == [subject, subject]
        assert rs.search_calls == []
    assert all("бюджет" in result["error"] for result in blocked)
    assert matcher._used(kind, f"analog-{kind}:") == 2
    tasks = conn.execute("SELECT attempts, status FROM gap_tasks WHERE kind = %s ORDER BY id", (kind,)).fetchall()
    assert tasks[0] == {"attempts": 2, "status": "failed"}
    assert sum(task["attempts"] for task in tasks) == 2


@pytest.mark.parametrize("resolved_by_search", [False, True], ids=["unknown-local", "resolved-card"])
def test_unknown_local_mechanic_blocks_few_until_search_resolves_it(conn, run, resolved_by_search):
    package = add_local(conn, description="Красивый сад и приключения.")
    candidate = add_candidate(conn, run)
    review.apply_review(conn, run["id"], manual_profile_payload(candidate["observation_id"]))
    card = rs_card(package)
    rs = FakeRS(cards={package: card}, apps=[card] if resolved_by_search else [])

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])

    local = report["search"]["local"]
    assert local["games"] == 1
    if resolved_by_search:
        assert local["unresolved"] == []
        assert report["search"]["complete"] is True
        assert report["search"]["unresolved"] == []
        assert [item["package_name"] for item in report["accepted"]] == [package]
        assert rs.card_calls == [package]
    else:
        assert [item["package_name"] for item in local["unresolved"]] == [package]
        assert local["unresolved"][0]["reason"]
        assert local["complete"] is False
        assert report["search"]["complete"] is False
        assert report["search"]["state"] == "check_limited"
        assert report["accepted"] == []
        assert report["unknowns"]
        assert "few_direct_analogs" not in report["gap_flags"]


@pytest.mark.parametrize("local_version", ["1.0", "2.0", None], ids=["same-version", "different-version", "unknown-version"])
def test_external_manual_profile_selects_local_card_only_at_same_known_version(conn, run, local_version):
    description = "Красивый сад и приключения."
    package = add_local(conn, description=description)
    conn.execute("UPDATE games SET version_name = %s WHERE package_name = %s", (local_version, package))
    candidate = add_candidate(conn, run)
    card = rs_card(package, description=description)
    rs = FakeRS(cards={package: card}, apps=[card])
    matcher = analogs.AnalogMatcher(conn, run["id"], rs_client=rs)
    first = matcher.match(candidate["gp_app_id"])
    assert first["accepted"] == []
    assert first["search"]["local"]["candidates"] == []
    observation_id = conn.execute(
        "SELECT result FROM gap_tasks WHERE run_id = %s AND key = %s",
        (run["id"], f"analog-card:{package}"),
    ).fetchone()["result"]["observation_id"]
    review.apply_review(conn, run["id"], manual_profile_payload(observation_id))
    calls = (list(rs.search_calls), list(rs.card_calls))

    report = matcher.match(candidate["gp_app_id"])

    selected = [item["package_name"] for item in report["search"]["local"]["candidates"]]
    assert selected == ([package] if local_version == "1.0" else [])
    assert [item["package_name"] for item in report["accepted"]] == [package]
    assert report["accepted"][0]["evidence"]["profile"]["primary_mechanic"]["status"] == "confirmed"
    assert (rs.search_calls, rs.card_calls) == calls


def test_local_analysis_keeps_result_and_evidence_ids_in_snapshot(conn, run):
    description = "Красивый сад и приключения."
    package = add_local(conn, description=description)
    candidate = add_candidate(conn, run)
    job = conn.execute(
        "INSERT INTO analysis_jobs (package_name, mode) VALUES (%s, 'scan') RETURNING id", (package,),
    ).fetchone()
    raw = {"run": {"status": "ok", "game_version": "1.0"}, "mechanics": {
        "primary_mechanic": "match3", "core_loop": "собирать ресурсы",
        "rules": [{"status": "observed", "value": "Фишки исчезают, начисляются ресурсы", "evidence_id": "F-001"}],
        "controls": {"status": "observed", "value": "свайп", "evidence_id": "F-001"},
    }}
    result = conn.execute(
        """INSERT INTO analysis_results
               (job_id, package_name, mode, status, taxonomy_version, app_version_name, raw)
           VALUES (%s, %s, 'scan', 'ok', 'test-1', '1.0', %s) RETURNING *""",
        (job["id"], package, Jsonb(raw)),
    ).fetchone()
    conn.execute(
        "INSERT INTO analysis_evidence (result_id, evidence_id, kind) VALUES (%s, 'F-001', 'frame')",
        (result["id"],),
    )
    rs = FakeRS(cards={package: rs_card(package, description=description)})

    report = analogs.AnalogMatcher(conn, run["id"], rs_client=rs).match(candidate["gp_app_id"])

    assert [item["package_name"] for item in report["accepted"]] == [package]
    profile = report["accepted"][0]["evidence"]["profile"]
    assert profile["primary_mechanic"]["value"] == "match3"
    assert profile["controls"]["status"] == "confirmed"
    evidence = profile["controls"]["evidence"][0]
    assert evidence["result_id"] == result["id"]
    assert evidence["attempt"] == result["attempt"]
    assert evidence["evidence_id"] == "F-001"
