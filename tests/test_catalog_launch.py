from threading import Event
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg import OperationalError, sql
from psycopg.types.json import Jsonb
import pytest

from rustore_catalog import crawler, db
from rustore_catalog.api import app
from rustore_catalog.fetcher import Fetcher


@pytest.fixture
def catalog_db(monkeypatch):
    schema = sql.Identifier(f"catalog_launch_test_{uuid4().hex}")
    raw_connect = db.connect
    try:
        owner = raw_connect()
    except OperationalError:
        pytest.skip("no database reachable")
    with owner:
        owner.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        owner.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
        for name in ("001_init.sql", "004_crawl_stop_reason.sql"):
            owner.execute((db.MIGRATIONS_DIR / name).read_text(encoding="utf-8"))

    def connect(autocommit=False):
        connection = raw_connect(autocommit=autocommit)
        connection.execute(sql.SQL("SET search_path TO {}").format(schema))
        connection.commit()
        return connection

    monkeypatch.setattr(db, "connect", connect)
    try:
        yield
    finally:
        with raw_connect() as owner:
            owner.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def test_web_launch_uses_catalog_queue_and_releases_lock_on_shutdown(catalog_db, monkeypatch):
    fetching = Event()

    def get(fetcher, path):
        assert path == "/catalog/games"
        fetching.set()
        fetcher._wait(5)
        pytest.fail("Запрос к RuStore должен прерваться при остановке API")

    monkeypatch.setattr(Fetcher, "get", get)
    with TestClient(app) as client:
        response = client.post("/api/runs", json={"max_pages": 0, "categories": ["puzzle"]})
        assert response.status_code == 202, response.text
        run_id = response.json()["id"]
        assert fetching.wait(3)

        assert client.post("/api/runs", json={}).status_code == 409
        with pytest.raises(crawler.CrawlAlreadyRunning):
            crawler.resume_run(run_id)

        run = client.get("/api/runs").json()[0]
        assert (run["id"], run["status"], run["max_pages"]) == (run_id, "running", 0)
        assert run["params"]["categories"] == ["puzzle"]
        assert run["progress"] == {"categories": {"running": 1}}
        assert client.get("/api/live", params={"run_id": run_id}).json()["run"]["id"] == run_id

    with crawler.connect_for_crawl() as check:
        assert check.execute("SELECT id, status FROM crawl_runs").fetchall() == [{"id": run_id, "status": "stopped"}]
        assert crawler.progress(check, run_id) == {"categories": {"pending": 1}}


def test_web_launch_rejects_invalid_limit_and_cross_origin():
    with TestClient(app) as client:
        assert client.post("/api/runs", json={"max_pages": -1}).status_code == 422
        assert client.post("/api/runs", json={}, headers={"Origin": "https://example.test"}).status_code == 403


def test_web_resume_continues_stopped_run_without_new_row(catalog_db, monkeypatch):
    fetching = Event()

    def get(fetcher, path):
        assert path == "/catalog/games"
        fetching.set()
        fetcher._wait(5)
        pytest.fail("Запрос к RuStore должен прерваться при остановке API")

    monkeypatch.setattr(Fetcher, "get", get)
    with crawler.connect_for_crawl() as conn:
        run_id = crawler.prepare_run(conn, 0, ["puzzle"]).run_id
        conn.execute("UPDATE crawl_runs SET status='stopped' WHERE id=%s", (run_id,))
        conn.execute("UPDATE crawl_tasks SET status='running' WHERE run_id=%s AND kind='categories'", (run_id,))
        conn.commit()

    with TestClient(app) as client:
        assert client.post(f"/api/runs/{run_id}:resume", json={}).status_code == 202, "resume не создаёт новый прогон"
        assert fetching.wait(3)
        assert client.post(f"/api/runs/{run_id}:resume", json={}).status_code == 409

        runs = client.get("/api/runs").json()
        assert [r["id"] for r in runs] == [run_id]
        assert (runs[0]["status"], runs[0]["max_pages"]) == ("running", 0)
        assert runs[0]["progress"] == {"categories": {"running": 1}}

    with crawler.connect_for_crawl() as check:
        assert check.execute("SELECT status FROM crawl_runs WHERE id=%s", (run_id,)).fetchone()["status"] == "stopped"
        assert check.execute("SELECT status FROM crawl_tasks WHERE run_id=%s", (run_id,)).fetchone()["status"] == "pending"


def test_web_resume_rejects_unknown_finished_and_cross_origin(catalog_db):
    with db.connection() as conn:
        run_id = conn.execute(
            "INSERT INTO crawl_runs(max_pages, params, status) VALUES (0, %s, 'finished') RETURNING id",
            (Jsonb({"categories": [], "delay": 0}),),
        ).fetchone()["id"]
        conn.commit()

    with TestClient(app) as client:
        assert client.post("/api/runs/999999:resume", json={}).status_code == 404
        assert client.post(f"/api/runs/{run_id}:resume", json={}).status_code == 409
        assert client.post(f"/api/runs/{run_id}:resume", json={}, headers={"Origin": "https://example.test"}).status_code == 403
        assert client.get("/api/runs").json()[0]["status"] == "finished"
