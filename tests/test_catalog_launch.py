from threading import Event
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg import OperationalError, sql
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
