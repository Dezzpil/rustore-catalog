"""Сбор гэпа: бюджет, возобновление и то, что ошибка источника не становится отсутствием."""

import pytest

from rustore_catalog.gap import collect, gp, store


def test_plan_is_offline_and_lists_sources():
    planned = collect.plan(genres=["GAME_PUZZLE"], hubs=True, card_budget=10)

    assert planned["requests"] == 2
    assert [s["ref"] for s in planned["sources"]] == ["GAME_PUZZLE", "games"]
    assert planned["card_budget"] == 10


@pytest.fixture
def run(conn):
    return store.create_run(
        conn,
        scope={"genres": ["GAME_PUZZLE"], "hubs": False},
        budget={"cards": 10},
        rule_versions={"discover": "1", "card": "1"},
    )


def _fake_discover(ids, calls):
    def discover(*, genres=None, hubs=True, client=None, lang="ru", country="ru"):
        calls.append({"genres": genres, "hubs": hubs})
        return [
            {"app_id": app_id, "source_kind": "genre_page", "source_ref": genres[0], "position": i}
            for i, app_id in enumerate(ids, start=1)
        ]

    return discover


def _card(app_id):
    return {"appId": app_id, "title": f"Игра {app_id}", "installs": "1 000 000+", "minInstalls": 1_000_000}


def test_collect_writes_candidates_cards_and_finishes(conn, run, monkeypatch):
    calls = []
    monkeypatch.setattr(gp, "discover", _fake_discover(["com.a", "com.b"], calls))
    monkeypatch.setattr(gp, "card", lambda app_id, **kw: _card(app_id))

    summary = collect.Collector(conn, run["id"]).collect()

    assert calls == [{"genres": ["GAME_PUZZLE"], "hubs": False}]
    assert summary["candidates"] == 2
    assert summary["candidates_with_card"] == 2
    assert summary["unfinished_tasks"] == 0 and summary["failed_tasks"] == 0
    assert conn.execute("SELECT status FROM gap_runs WHERE id = %(id)s", {"id": run["id"]}).fetchone()["status"] == "finished"
    assert conn.execute("SELECT count(*) AS n FROM gap_observations").fetchone()["n"] == 4  # 2 в выборке + 2 карточки
    assert conn.execute("SELECT count(*) AS n FROM gap_tasks WHERE status = 'done'").fetchone()["n"] == 3
    reasons = conn.execute("SELECT reasons FROM gap_candidates WHERE gp_app_id = 'com.a'").fetchone()["reasons"]
    assert reasons == ["источник genre_page GAME_PUZZLE, позиция 1"]


def test_repeat_collect_does_not_duplicate(conn, run, monkeypatch):
    calls = []
    monkeypatch.setattr(gp, "discover", _fake_discover(["com.a"], calls))
    monkeypatch.setattr(gp, "card", lambda app_id, **kw: _card(app_id))

    collect.Collector(conn, run["id"]).collect()
    observations = conn.execute("SELECT count(*) AS n FROM gap_observations").fetchone()["n"]
    collect.Collector(conn, run["id"]).collect()

    assert len(calls) == 1
    assert conn.execute("SELECT count(*) AS n FROM gap_observations").fetchone()["n"] == observations
    assert conn.execute("SELECT count(*) AS n FROM gap_candidates").fetchone()["n"] == 1


def test_budget_stops_cards_and_marks_unknown(conn, monkeypatch):
    run = store.create_run(conn, scope={"genres": ["GAME_PUZZLE"], "hubs": False}, budget={"cards": 1})
    monkeypatch.setattr(gp, "discover", _fake_discover(["com.a", "com.b"], []))
    monkeypatch.setattr(gp, "card", lambda app_id, **kw: _card(app_id))

    collect.Collector(conn, run["id"]).collect()

    second = conn.execute("SELECT * FROM gap_candidates WHERE gp_app_id = 'com.b'").fetchone()
    assert second["observation_id"] is None
    assert second["unknowns"] == ["карточка Google Play не загружена: исчерпан бюджет"]
    assert conn.execute("SELECT count(*) AS n FROM gap_tasks WHERE kind = 'card'").fetchone()["n"] == 1


def test_analog_cards_do_not_spend_google_play_budget(conn, monkeypatch):
    run = store.create_run(conn, scope={"genres": ["GAME_PUZZLE"], "hubs": False}, budget={"cards": 1})
    store.enqueue_task(conn, run["id"], "card", "analog-card:com.rs")
    monkeypatch.setattr(gp, "discover", _fake_discover(["com.a"], []))
    monkeypatch.setattr(gp, "card", lambda app_id, **kw: _card(app_id))

    result = collect.Collector(conn, run["id"]).collect()

    assert result["candidates_with_card"] == 1


def test_source_error_is_not_zero_games(conn, run, monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("handshake timeout")

    monkeypatch.setattr(gp, "discover", boom)

    summary = collect.Collector(conn, run["id"]).collect()

    task = conn.execute("SELECT * FROM gap_tasks WHERE kind = 'discover'").fetchone()
    assert task["status"] == "failed" and "handshake timeout" in task["error"]
    assert summary["candidates"] == 0
    assert summary["failed_tasks"] == 1
    assert conn.execute("SELECT status FROM gap_runs WHERE id = %(id)s", {"id": run["id"]}).fetchone()["status"] == "partial"


def test_card_error_keeps_candidate_without_card(conn, run, monkeypatch):
    monkeypatch.setattr(gp, "discover", _fake_discover(["com.a"], []))

    def boom(app_id, **kwargs):
        raise RuntimeError("429")

    monkeypatch.setattr(gp, "card", boom)

    collect.Collector(conn, run["id"]).collect()

    candidate = conn.execute("SELECT * FROM gap_candidates WHERE gp_app_id = 'com.a'").fetchone()
    assert candidate["observation_id"] is None
    assert candidate["absence_state"] == "not_checked"
    assert candidate["unknowns"] == ["карточка Google Play не получена: RuntimeError"]


def test_missing_card_page_is_not_absence(conn, run, monkeypatch):
    monkeypatch.setattr(gp, "discover", _fake_discover(["com.a"], []))
    monkeypatch.setattr(gp, "card", lambda app_id, **kw: None)

    collect.Collector(conn, run["id"]).collect()

    candidate = conn.execute("SELECT * FROM gap_candidates WHERE gp_app_id = 'com.a'").fetchone()
    task = conn.execute("SELECT * FROM gap_tasks WHERE kind = 'card'").fetchone()
    assert candidate["absence_state"] == "not_checked"
    assert candidate["unknowns"] == ["страница Google Play недоступна (404)"]
    assert task["status"] == "done" and task["result"] == {"found": False}


def test_resume_releases_stale_task_and_continues(conn, run, monkeypatch):
    monkeypatch.setattr(gp, "discover", _fake_discover(["com.a"], []))
    monkeypatch.setattr(gp, "card", lambda app_id, **kw: _card(app_id))
    store.upsert_candidate(conn, run["id"], "com.a")
    task = store.enqueue_task(conn, run["id"], "card", "card:com.a", {"app_id": "com.a"})
    store.start_task(conn, task["id"])
    conn.execute("UPDATE gap_tasks SET heartbeat_at = now() - interval '1 hour' WHERE id = %(id)s", {"id": task["id"]})

    summary = collect.Collector(conn, run["id"]).collect(release_stale_sec=60)

    assert summary["candidates_with_card"] == 1
    assert conn.execute("SELECT attempts FROM gap_tasks WHERE id = %(id)s", {"id": task["id"]}).fetchone()["attempts"] == 2
