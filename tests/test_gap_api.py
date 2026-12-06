from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from rustore_catalog import api_gap, db
from rustore_catalog.api import app
from rustore_catalog.gap import store, views


@pytest.fixture
def client(conn, monkeypatch):
    assert conn.info.port == 5439 and conn.info.dbname == "gap"

    @contextmanager
    def connection():
        yield conn

    monkeypatch.setattr(api_gap, "read_connection", connection)
    monkeypatch.setattr(db, "connection", connection)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def sample(conn):
    run = store.create_run(conn, scope={"analog_study": {"taxonomy": {"version": "test-1", "tags": [{"id": "match3", "name": "Три в ряд"}]}, "rules": {"max_age_days": 90}}}, sources={"manual": "тестовая выборка"})
    task = store.enqueue_task(conn, run["id"], "card", "card:com.test.game")
    obs = store.add_observation(conn, store="google_play", fetch_key="gp-card", external_id="com.test.game", task_id=task["id"], context={"country": "ru", "lang": "ru"}, normalized={"title": "Игра GP", "developer": "Автор", "ratings": 120, "score": 4.5, "installs_text": "10 000+", "description": "Описание игры"})
    profile = {"primary_mechanic": {"status": "inferred", "value": "match3", "evidence": []}}
    candidate = store.upsert_candidate(conn, run["id"], "com.test.game", observation_id=obs["id"], profile=profile)
    other = store.upsert_candidate(conn, run["id"], "com.test.other")
    return {"run": run, "candidate": candidate, "other": other, "obs": obs}


def add_link(conn, sample, *, relation="direct_analog", verdict=None):
    obs = store.add_observation(conn, store="rustore", fetch_key="rs-card", external_id="com.test.rs", raw={"packageName": "com.test.rs", "appType": "GAMES", "appName": "Игра RS"})
    link = store.upsert_link(conn, sample["run"]["id"], "com.test.game", "com.test.rs", relation, observation_id=obs["id"], evidence={"card_verified": True})
    if verdict:
        store.decide_link(conn, "com.test.game", "com.test.rs", verdict, run_id=sample["run"]["id"], author="Проверяющий", basis="Проверено")
    return link


def report(conn, sample):
    run_id = sample["run"]["id"]
    task = store.enqueue_task(conn, run_id, "compute", "analogs:com.test.game")
    links = conn.execute("SELECT * FROM v_gap_links WHERE run_id = %s", (run_id,)).fetchall()
    for row in links:
        if row.get("human_decided_at"):
            row["human_decided_at"] = row["human_decided_at"].isoformat()
    value = {"search": {"complete": True}, "supply": {"confirmed_products": 1, "pending_candidates": 0}, "computed_at": datetime.now(timezone.utc).isoformat(), "links": links}
    store.finish_task(conn, task["id"], value)
    return task


def test_read_endpoints_no_writes(client, conn, sample):
    before = conn.execute("SELECT count(*) AS n FROM gap_tasks").fetchone()["n"]
    run_id = sample["run"]["id"]
    assert client.get("/api/gap/runs").json()["items"][0]["candidates"] == 2
    data = client.get(f"/api/gap/candidates?run_id={run_id}").json()
    assert data["total"] == 2
    assert sum(c["count"] for c in data["summary"]["composition"]) == 2
    assert data["summary"]["unplotted"] == 2
    detail = client.get(f"/api/gap/candidates/{sample['candidate']['id']}").json()
    assert detail["candidate"]["title"] == "Игра GP"
    assert detail["observations"][0]["normalized"]["description"] == "Описание игры"
    assert client.get(f"/api/gap/runs/{run_id}/tasks").status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM gap_tasks").fetchone()["n"] == before
    assert conn.execute("SELECT count(*) AS n FROM games").fetchone()["n"] == 0


def test_pagination_filters_summary_whole_slice(client, sample):
    root = f"/api/gap/candidates?run_id={sample['run']['id']}"
    data = client.get(root + "&limit=1").json()
    assert len(data["items"]) == 1 and data["summary"]["total"] == 2
    assert client.get(root + "&mechanic=match3").json()["total"] == 1
    assert client.get(root + "&mechanic=unknown").json()["total"] == 1
    assert client.get(root + "&q=Автор").json()["total"] == 1
    assert client.get(root + "&q=' OR 1=1--").json()["total"] == 0
    assert client.get(root + "&sort=ratings&order=desc").json()["items"][0]["ratings"] == 120
    assert client.get(root + "&sort=ratings&order=asc").json()["items"][-1]["ratings"] is None


@pytest.mark.parametrize("query", ["sort=DROP TABLE", "state=absent", "limit=0", "limit=201", "offset=-1", "pick=foo", "flag=profit"])
def test_bad_filters(client, sample, query):
    assert client.get(f"/api/gap/candidates?run_id={sample['run']['id']}&{query}").status_code == 422


def test_exact_proposal_is_not_confirmed_match(client, conn, sample):
    add_link(conn, sample, relation="possible_match")
    data = client.get(f"/api/gap/candidates/{sample['candidate']['id']}").json()
    assert data["candidate"]["exact_state"] == "unchecked"
    assert data["links"][0]["effective_state"] == "proposed"
    assert not data["links"][0]["in_catalog"]


@pytest.mark.parametrize("verdict, expected", [(None, "found"), ("rejected", "unchecked"), ("unsure", "unchecked")])
def test_package_match_states(client, conn, sample, verdict, expected):
    add_link(conn, sample, relation="same_package", verdict=verdict)
    data = client.get(f"/api/gap/candidates/{sample['candidate']['id']}").json()
    assert data["candidate"]["exact_state"] == expected


def test_partial_does_not_plot_zero(client, conn, sample):
    add_link(conn, sample)
    data = client.get(f"/api/gap/candidates?run_id={sample['run']['id']}").json()
    row = data["items"][0]
    assert row["confirmed_analogs"] == 0 and row["possible_analogs"] == 1
    assert row["confirmed_products"] is None
    assert data["summary"]["points"] == []


def test_completed_plot_disappears_after_changed_decision(client, conn, sample):
    add_link(conn, sample, verdict="confirmed")
    report(conn, sample)
    root = f"/api/gap/candidates?run_id={sample['run']['id']}"
    data = client.get(root).json()
    assert len(data["summary"]["points"]) == 1
    store.decide_link(conn, "com.test.game", "com.test.rs", "rejected", run_id=sample["run"]["id"])
    data = client.get(root).json()
    assert data["summary"]["points"] == []
    assert data["items"][0]["report_status"] == "outdated"
    assert data["items"][0]["confirmed_products"] is None


def test_stale_flags_not_current(client, conn, sample):
    add_link(conn, sample, verdict="confirmed")
    report(conn, sample)
    conn.execute("UPDATE gap_observations SET fetched_at = %s WHERE id = %s", (datetime.now(timezone.utc) - timedelta(days=100), sample["obs"]["id"]))
    conn.execute("UPDATE gap_candidates SET gap_flags = '{few_direct_analogs}' WHERE id = %s", (sample["candidate"]["id"],))
    data = client.get(f"/api/gap/candidates/{sample['candidate']['id']}").json()
    assert data["candidate"]["stale"] and not data["candidate"]["research_complete"]
    assert data["candidate"]["gap_flags"] == []


def decision_payload(client, sample):
    c = client.get(f"/api/gap/candidates/{sample['candidate']['id']}").json()["candidate"]
    return {"candidate_id": c["id"], "revision": c["revision"], "kind": "candidate", "verdict": "confirmed", "author": "Владелец", "basis": "Проверить сценарий офлайна"}


def test_pick_is_persistent_and_revision_protected(client, conn, sample):
    payload = decision_payload(client, sample)
    response = client.post("/api/gap/decisions", json=payload)
    assert response.status_code == 200, response.text
    assert client.post("/api/gap/decisions", json=payload).status_code == 409
    assert client.get(f"/api/gap/candidates?run_id={sample['run']['id']}&pick=confirmed").json()["total"] == 1
    assert conn.execute("SELECT count(*) AS n FROM analysis_jobs").fetchone()["n"] == 0
    assert conn.execute("SELECT count(*) AS n FROM gap_decisions").fetchone()["n"] == 1


def test_link_review_invalidates_report(client, conn, sample):
    link = add_link(conn, sample)
    report(conn, sample)
    payload = {**decision_payload(client, sample), "kind": "link", "rustore_package": "com.test.rs", "evidence_hash": link["evidence_hash"], "verdict": "rejected"}
    response = client.post("/api/gap/decisions", json=payload)
    assert response.status_code == 200, response.text
    detail = client.get(f"/api/gap/candidates/{sample['candidate']['id']}").json()
    assert detail["candidate"]["report_status"] == "pending"
    assert detail["links"][0]["effective_state"] == "rejected"
    assert detail["report"] is not None


@pytest.mark.parametrize("patch", [{"author": " "}, {"basis": ""}, {"verdict": "yes"}, {"revision": "fake"}, {"kind": "unknown"}, {"unexpected": True}])
def test_decision_validation(client, sample, patch):
    assert client.post("/api/gap/decisions", json={**decision_payload(client, sample), **patch}).status_code == 422


def test_cross_origin_writes_refused(client, sample):
    response = client.post("/api/gap/decisions", json=decision_payload(client, sample), headers={"Origin": "https://attacker.example"})
    assert response.status_code == 403
    assert client.post("/api/gap/runs/1:cancel", content="{}", headers={"Content-Type": "text/plain"}).status_code == 415


def test_missing_entities(client):
    assert client.get("/api/gap/candidates/999999").status_code == 404
    assert client.get("/api/gap/candidates?run_id=999999").status_code == 404
    assert client.get("/api/gap/runs/999999/tasks").status_code == 404


def test_exact_search_truncation_stays_unknown(client, conn, sample):
    task = store.enqueue_task(conn, sample["run"]["id"], "compute", "match:com.test.game")
    store.finish_task(conn, task["id"], {"absence_state": "not_found_by_search", "queries": [{"pages_viewed": 1, "total_pages": 14}]})
    detail = client.get(f"/api/gap/candidates/{sample['candidate']['id']}").json()
    assert detail["candidate"]["exact_state"] == "unchecked"


def test_empty_summary_has_no_fabricated_points():
    result = views.summary([], {})
    assert result["total"] == 0 and result["points"] == [] and result["mechanics"] == []


def test_runs_expose_limitations(client, sample):
    body = client.get("/api/gap/runs").json()
    assert body["limitations"] == views.LIMITATIONS and len(body["limitations"]) >= 4


def test_missing_schema_is_explained_not_silent(client, monkeypatch):
    @contextmanager
    def broken():
        raise psycopg.errors.UndefinedTable("relation \"gap_runs\" does not exist")
        yield  # pragma: no cover

    monkeypatch.setattr(api_gap, "read_connection", broken)
    response = client.get("/api/gap/runs")
    assert response.status_code == 503
    assert "003_gap.sql" in response.json()["detail"]


@pytest.fixture
def no_worker(monkeypatch):
    """Запуск из интерфейса не должен поднимать настоящий процесс в тестах."""
    from rustore_catalog.gap import jobs

    spawned = []

    def fake_spawn(run_id, state):
        spawned.append((run_id, state))
        return {"state": "started", "pid": 4242, "exit_code": None, "log": "/tmp/worker.log"}

    monkeypatch.setattr(jobs, "spawn_worker", fake_spawn)
    return spawned


def test_start_queues_launch_with_budget_and_then_spawns(client, conn, sample, no_worker):
    run_id = sample["run"]["id"]
    response = client.post(f"/api/gap/runs/{run_id}:start",
                           json={"operation": "check", "limit": 2, "sort": "ratings", "order": "desc",
                                 "budget": {"rs_cards": 150, "search_pages": 3, "queries_per_candidate": 2}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["launch"]["candidates"] == 2
    assert body["launch"]["budget"] == {"rs_cards": 150, "search_pages": 3, "queries_per_candidate": 2}
    assert body["worker"]["state"] == "started"
    task = conn.execute("SELECT * FROM gap_tasks WHERE run_id = %s AND key LIKE 'ui:request:%%'", (run_id,)).fetchone()
    assert task["input"]["launch_id"] == body["launch"]["launch_id"]
    assert task["input"]["app_ids"] == ["com.test.game", "com.test.other"]
    # обработчик поднимается после фиксации очереди и видит её уже записанной
    assert no_worker == [(run_id, {"alive": False, "queued": 1})]
    assert conn.execute("SELECT status FROM gap_runs WHERE id = %s", (run_id,)).fetchone()["status"] == "planned"


def test_start_without_operation_only_runs_the_worker(client, sample, no_worker):
    run_id = sample["run"]["id"]
    assert client.post(f"/api/gap/runs/{run_id}:start", json={"limit": 2}).status_code == 422
    body = client.post(f"/api/gap/runs/{run_id}:start", json={}).json()
    assert body["launch"] is None and body["worker"]["state"] == "started"
    assert no_worker == [(run_id, {"alive": False, "queued": 0})]


def test_start_refuses_second_launch_while_first_is_queued(client, sample, no_worker):
    run_id = sample["run"]["id"]
    assert client.post(f"/api/gap/runs/{run_id}:start", json={"operation": "check", "limit": 1}).status_code == 200
    second = client.post(f"/api/gap/runs/{run_id}:start", json={"operation": "check", "limit": 1})
    assert second.status_code == 409 and "уже выполняется" in second.json()["detail"]


def test_progress_reports_launch_budget_and_result(client, conn, sample, no_worker):
    run_id = sample["run"]["id"]
    client.post(f"/api/gap/runs/{run_id}:start",
                json={"operation": "check", "limit": 2, "budget": {"rs_cards": 5}})
    body = client.get(f"/api/gap/runs/{run_id}/progress").json()
    assert body["run"]["id"] == run_id
    assert body["worker"] == {"alive": False, "queued": 1, "registry": {"pid": None, "exit_code": None}}
    launch = body["launches"][0]
    assert launch["operation"] == "check" and launch["status"] == "pending"
    assert launch["total"] == 2 and launch["done"] == 0 and launch["budget"]["rs_cards"] == 5
    assert launch["spent"] == {"card": 0, "search": 0}
    assert body["result"]["candidates"] == 2 and body["result"]["checked"] == 0
    assert body["result"]["exact_state"] == {"unchecked": 2}
    assert client.get("/api/gap/runs/999999/progress").status_code == 404
