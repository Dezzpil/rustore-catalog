"""Хранилище гэпа: идемпотентность, неизменяемость наблюдений и приоритет решений человека."""

import pytest

from rustore_catalog.gap import store


def test_content_hash_is_order_independent():
    assert store.content_hash({"a": 1, "b": 2}) == store.content_hash({"b": 2, "a": 1})
    assert store.content_hash({"a": 1}) != store.content_hash({"a": 2})
    assert store.content_hash(None) is None


def test_pair_key_is_stable():
    assert store.pair_key("com.a", "com.b") == "com.a|com.b"


@pytest.mark.parametrize(
    "status,hits,expected",
    [
        ("done", 0, "not_found_by_search"),
        ("done", 3, "found"),
        ("failed", 0, "check_limited"),
        ("cancelled", 0, "check_limited"),
        ("running", 0, "check_limited"),
    ],
)
def test_absence_from_search(status, hits, expected):
    assert store.absence_from_search(status, hits) == expected


@pytest.fixture
def run(conn):
    return store.create_run(
        conn,
        scope={"genres": ["GAME_PUZZLE"], "hubs": False},
        sources={"gp": "google-play-scraper==1.2.7"},
        budget={"cards": 200},
        rule_versions={"match": "1"},
    )


def test_observation_repeat_does_not_duplicate(conn, run):
    first = store.add_observation(
        conn,
        store="google_play",
        fetch_key="card:com.a:1",
        external_id="com.a",
        context={"lang": "ru", "country": "ru"},
        raw={"appId": "com.a", "title": "Игра"},
        normalized={"app_id": "com.a"},
    )
    second = store.add_observation(
        conn,
        store="google_play",
        fetch_key="card:com.a:1",
        external_id="com.a",
        raw={"appId": "com.a", "title": "Другое название"},
    )

    assert first["created"] is True and second["created"] is False
    assert first["id"] == second["id"]
    assert second["raw"] == {"appId": "com.a", "title": "Игра"}
    assert second["fetched_at"] == first["fetched_at"]


def test_observation_keeps_unknown_source_time(conn, run):
    obs = store.add_observation(
        conn, store="rustore", fetch_key="card:com.b:1", external_id="com.b", raw={"packageName": "com.b"}
    )

    assert obs["source_event_at"] is None
    assert obs["fetched_at"] is not None


def test_new_fetch_of_unchanged_card_is_a_new_observation(conn, run):
    raw = {"appId": "com.a", "title": "Игра"}
    first = store.add_observation(conn, store="google_play", fetch_key="card:com.a:1", external_id="com.a", raw=raw)
    second = store.add_observation(conn, store="google_play", fetch_key="card:com.a:2", external_id="com.a", raw=raw)

    assert first["id"] != second["id"]
    assert first["content_hash"] == second["content_hash"]
    assert conn.execute("SELECT count(*) AS n FROM gap_observations").fetchone()["n"] == 2


def test_task_enqueue_is_idempotent(conn, run):
    first = store.enqueue_task(conn, run["id"], "card", "card:com.a", {"app_id": "com.a"})
    second = store.enqueue_task(conn, run["id"], "card", "card:com.a", {"app_id": "com.a"})

    assert first["id"] == second["id"]
    assert second["status"] == "pending"
    assert conn.execute("SELECT count(*) AS n FROM gap_tasks").fetchone()["n"] == 1


def test_failed_search_does_not_become_absence(conn, run):
    store.upsert_candidate(conn, run["id"], "com.a")
    task = store.enqueue_task(conn, run["id"], "search", "search:merge", {"query": "merge"})
    store.start_task(conn, task["id"])
    store.fail_task(conn, task["id"], "429 от RuStore")

    state = store.absence_from_search("failed", 0)
    candidate = store.set_absence(conn, run["id"], "com.a", state)

    assert candidate["absence_state"] == "check_limited"


def test_release_stale_tasks(conn, run):
    task = store.enqueue_task(conn, run["id"], "card", "card:com.a")
    store.start_task(conn, task["id"])
    conn.execute("UPDATE gap_tasks SET heartbeat_at = now() - interval '1 hour' WHERE id = %(id)s", {"id": task["id"]})

    released = store.release_stale_tasks(conn, stale_sec=60)

    assert released == 1
    assert conn.execute("SELECT status FROM gap_tasks WHERE id = %(id)s", {"id": task["id"]}).fetchone()["status"] == "pending"


def test_recompute_keeps_rejected_link(conn, run):
    evidence = {"package_match": True}
    store.upsert_link(conn, run["id"], "com.a", "com.a", "same_package", confidence="high", evidence=evidence)
    store.decide_link(conn, "com.a", "com.a", "rejected", run_id=run["id"], basis="перепаковка")

    store.upsert_link(conn, run["id"], "com.a", "com.a", "same_package", confidence="high", evidence=evidence)

    row = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert row["effective_state"] == "rejected"
    assert row["needs_recheck"] is False
    assert conn.execute("SELECT count(*) AS n FROM gap_decisions").fetchone()["n"] == 1


def test_contradicting_recompute_marks_recheck(conn, run):
    store.upsert_link(conn, run["id"], "com.a", "com.a", "same_package", confidence="high", evidence={"v": 1})
    store.decide_link(conn, "com.a", "com.a", "confirmed", run_id=run["id"])

    link = store.upsert_link(conn, run["id"], "com.a", "com.a", "same_package", confidence="low", evidence={"v": 2})

    assert link["needs_recheck"] is True
    row = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert row["effective_state"] == "needs_recheck"
    assert row["human_verdict"] == "confirmed"


def test_relation_change_marks_recheck(conn, run):
    store.upsert_link(conn, run["id"], "com.a", "com.a", "same_package", evidence={"v": 1})
    store.decide_link(conn, "com.a", "com.a", "confirmed", run_id=run["id"])

    link = store.upsert_link(conn, run["id"], "com.a", "com.a", "other_build", evidence={"v": 1})

    assert link["needs_recheck"] is True


def test_reconcile_drops_undecided_link_and_flags_decided(conn, run):
    store.upsert_link(conn, run["id"], "com.a", "com.b", "possible_match", evidence={"v": 1})
    store.upsert_link(conn, run["id"], "com.a", "com.c", "possible_match", evidence={"v": 1})
    store.decide_link(conn, "com.a", "com.c", "confirmed", run_id=run["id"])

    result = store.reconcile_links(
        conn, run["id"], "com.a", set(), relations=("same_package", "possible_match")
    )

    assert result == {"removed": ["com.b"], "flagged": ["com.c"]}
    row = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()
    assert row["rustore_package"] == "com.c"
    assert row["effective_state"] == "needs_recheck"
    assert row["human_verdict"] == "confirmed"


def test_reconcile_keeps_proposed_and_foreign_relations(conn, run):
    store.upsert_link(conn, run["id"], "com.a", "com.b", "possible_match", evidence={"v": 1})
    store.upsert_link(conn, run["id"], "com.a", "com.c", "direct_analog", evidence={"v": 1})

    result = store.reconcile_links(
        conn, run["id"], "com.a", {"com.b"}, relations=("same_package", "possible_match")
    )

    assert result == {"removed": [], "flagged": []}
    assert conn.execute("SELECT count(*) AS n FROM gap_links").fetchone()["n"] == 2


def test_decisions_are_append_only(conn, run):
    store.upsert_link(conn, run["id"], "com.a", "com.a", "same_package", evidence={"v": 1})
    store.decide_link(conn, "com.a", "com.a", "unsure", run_id=run["id"])
    store.decide_link(conn, "com.a", "com.a", "confirmed", run_id=run["id"], note="проверено вручную")

    latest = store.latest_decision(conn, "pair", store.pair_key("com.a", "com.a"), "link")
    rows = conn.execute("SELECT verdict FROM gap_decisions ORDER BY id").fetchall()

    assert [r["verdict"] for r in rows] == ["unsure", "confirmed"]
    assert latest["verdict"] == "confirmed"
    assert latest["note"] == "проверено вручную"


def test_candidate_pick_is_separate_from_link_verdict(conn, run):
    store.upsert_candidate(conn, run["id"], "com.a", gap_flags=["no_exact_match"], reasons=["поиск выполнен"])
    store.upsert_link(conn, run["id"], "com.a", "com.a", "same_package", evidence={"v": 1})
    store.record_decision(conn, subject_kind="game", subject_key="com.a", kind="candidate", verdict="confirmed")
    store.decide_link(conn, "com.a", "com.a", "rejected", run_id=run["id"])

    candidate = conn.execute(
        "SELECT * FROM v_gap_candidates WHERE run_id = %(id)s", {"id": run["id"]}
    ).fetchone()
    link = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %(id)s", {"id": run["id"]}).fetchone()

    assert candidate["pick_verdict"] == "confirmed"
    assert link["effective_state"] == "rejected"


def test_gp_only_card_never_enters_games(conn, run, add_game):
    add_game("com.local")
    before = conn.execute("SELECT count(*) AS n FROM games").fetchone()["n"]

    obs = store.add_observation(
        conn, store="google_play", fetch_key="card:com.gp:1", external_id="com.gp", raw={"appId": "com.gp"}
    )
    store.upsert_candidate(conn, run["id"], "com.gp", observation_id=obs["id"], absence_state="not_found_in_local")
    store.upsert_link(conn, run["id"], "com.gp", "com.other", "possible_match", evidence={"name": "похоже"})

    assert conn.execute("SELECT count(*) AS n FROM games").fetchone()["n"] == before
    assert conn.execute("SELECT count(*) AS n FROM games WHERE package_name = 'com.gp'").fetchone()["n"] == 0


def test_candidate_upsert_replaces_computed_fields(conn, run):
    store.upsert_candidate(conn, run["id"], "com.a", absence_state="not_checked", gap_flags=["no_exact_match"])
    updated = store.upsert_candidate(
        conn, run["id"], "com.a", absence_state="found", gap_flags=["only_aggregator"], unknowns=["офлайн не проверен"]
    )

    assert updated["absence_state"] == "found"
    assert updated["gap_flags"] == ["only_aggregator"]
    assert updated["unknowns"] == ["офлайн не проверен"]
    assert conn.execute("SELECT count(*) AS n FROM gap_candidates").fetchone()["n"] == 1


@pytest.mark.parametrize("relation", ["same_package", "other_build", "possible_match"])
def test_analog_upsert_cannot_replace_exact_relation(conn, run, relation):
    original = store.upsert_link(conn, run["id"], "com.a", "com.b", relation, evidence={"exact": True})

    result = store.upsert_link(
        conn, run["id"], "com.a", "com.b", "direct_analog", evidence={"analog": True},
        replace_relations=("direct_analog", "related"),
    )

    assert result is None
    assert conn.execute("SELECT * FROM gap_links WHERE id = %s", (original["id"],)).fetchone() == original


def test_guarded_analog_upsert_inserts_and_updates_owned_relation(conn, run):
    first = store.upsert_link(
        conn, run["id"], "com.a", "com.b", "related", replace_relations=("direct_analog", "related"),
    )
    updated = store.upsert_link(
        conn, run["id"], "com.a", "com.b", "direct_analog", replace_relations=("direct_analog", "related"),
    )
    assert first["id"] == updated["id"]
    assert updated["relation"] == "direct_analog"


def test_decision_checks_expected_evidence_under_row_lock(conn, run):
    first = store.upsert_link(conn, run["id"], "com.a", "com.b", "direct_analog", evidence={"v": 1})
    changed = store.upsert_link(conn, run["id"], "com.a", "com.b", "direct_analog", evidence={"v": 2})

    with pytest.raises(ValueError, match="основания связи изменились"):
        store.decide_link(conn, "com.a", "com.b", "confirmed", run_id=run["id"], expected_hash=first["evidence_hash"])

    assert conn.execute("SELECT * FROM gap_decisions").fetchall() == []
    decision = store.decide_link(
        conn, "com.a", "com.b", "confirmed", run_id=run["id"], expected_hash=changed["evidence_hash"],
    )
    assert decision["applies_to"]["evidence_hash"] == changed["evidence_hash"]
