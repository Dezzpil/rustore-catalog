"""Миграции: состав объектов, идемпотентность и изоляция от живой схемы."""

from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest

from rustore_catalog import db
from rustore_catalog.analysis import queue

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "rustore_catalog" / "migrations"

ANALYSIS_TABLES = {
    "analysis_drafts",
    "analysis_jobs",
    "analysis_results",
    "analysis_evidence",
    "analysis_devices",
    "analysis_control",
    "mechanic_tags",
    "taxonomy_releases",
}

GAP_TABLES = {
    "gap_runs",
    "gap_tasks",
    "gap_observations",
    "gap_candidates",
    "gap_links",
    "gap_decisions",
}


def test_all_objects_are_created(conn):
    tables = {
        r["tablename"]
        for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
    }
    assert ANALYSIS_TABLES <= tables
    assert GAP_TABLES <= tables

    indexes = {
        r["indexname"]: r["indexdef"]
        for r in conn.execute("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema()")
    }
    assert "CREATE UNIQUE INDEX analysis_jobs_open_uq" in indexes["analysis_jobs_open_uq"]
    assert "(status = ANY (ARRAY['pending'::text, 'running'::text]))" in indexes["analysis_jobs_open_uq"]
    assert "WHERE (status = 'pending'::text)" in indexes["analysis_jobs_pending_idx"]
    assert "WHERE (status = 'running'::text)" in indexes["analysis_jobs_running_idx"]
    assert "USING gin (mechanic_tags)" in indexes["analysis_results_mechanic_tags_gin"]
    assert "USING btree (tag_id)" in indexes["game_tags_tag_id_idx"]
    assert "game_tags" in indexes["game_tags_tag_id_idx"]

    views = {r["viewname"] for r in conn.execute("SELECT viewname FROM pg_views WHERE schemaname = current_schema()")}
    assert "v_analysis_latest" in views
    assert {"v_gap_links", "v_gap_candidates"} <= views


def test_migration_files_are_idempotent(conn):
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        conn.execute(path.read_text(encoding="utf-8"))

    tables = {
        r["tablename"]
        for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
    }
    assert ANALYSIS_TABLES <= tables
    assert GAP_TABLES <= tables


def test_migration_never_drops_anything():
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        text = path.read_text(encoding="utf-8")

        assert "DROP " not in text.upper(), path.name
        assert "TRUNCATE" not in text.upper(), path.name


def test_db_migrate_applies_each_file_once(conn, monkeypatch):
    """Прогон db.migrate() на временной схеме: второй вызов ничего не применяет."""

    @contextmanager
    def fake_connection():
        yield conn

    monkeypatch.setattr(db, "connection", fake_connection)
    public_before = conn.execute("SELECT count(*) AS n FROM public.schema_migrations").fetchone()["n"]
    expected = sorted(path.name for path in MIGRATIONS_DIR.glob("*.sql"))

    assert sorted(db.migrate()) == expected
    assert db.migrate() == []

    names = [r["name"] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY name")]
    assert names == expected
    assert conn.execute("SELECT count(*) AS n FROM public.schema_migrations").fetchone()["n"] == public_before


def test_tests_do_not_write_to_the_live_schema(conn, add_game):
    """Изоляция измеряется своей строкой в живой `games`.

    Прежняя проверка «в `public` нет analysis-таблиц» меряла неприменённую
    миграцию, а не изоляцию: как только владелец применил `002_analysis.sql` к
    живой схеме, она стала ложной и начала пропускать настоящие записи.
    """
    add_game("isolated.game")

    assert conn.execute("SELECT count(*) AS n FROM games WHERE package_name = 'isolated.game'").fetchone()["n"] == 1
    assert (
        conn.execute(
            "SELECT count(*) AS n FROM public.games WHERE package_name = 'isolated.game'"
        ).fetchone()["n"]
        == 0
    )


def test_view_returns_the_latest_ok_result(conn, add_game):
    add_game("g.one")
    job = queue.enqueue(conn, "g.one")

    def add_result(status, core_loop):
        return conn.execute(
            """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, core_loop)
               VALUES (%(job)s, 1, 'g.one', 'scan', %(status)s, %(loop)s) RETURNING id""",
            {"job": job["id"], "status": status, "loop": core_loop},
        ).fetchone()["id"]

    add_result("partial", "черновик")
    older = add_result("ok", "первый")
    conn.execute("UPDATE analysis_results SET created_at = now() - interval '1 hour' WHERE id = %(id)s", {"id": older})
    add_result("ok", "второй")

    rows = conn.execute("SELECT package_name, mode, core_loop FROM v_analysis_latest").fetchall()

    assert [(r["package_name"], r["mode"], r["core_loop"]) for r in rows] == [("g.one", "scan", "второй")]


def test_check_constraints_reject_unknown_values(conn, add_game):
    add_game("g.one")
    job = queue.enqueue(conn, "g.one")

    for sql in (
        "UPDATE analysis_jobs SET status = 'unknown' WHERE id = %(id)s",
        "UPDATE analysis_jobs SET origin = 'api' WHERE id = %(id)s",
        "UPDATE analysis_jobs SET blocked_reason = 'store_client_exploded' WHERE id = %(id)s",
        "UPDATE analysis_jobs SET mode = 'quick' WHERE id = %(id)s",
    ):
        # точка сохранения: ошибка ограничения не должна рвать транзакцию теста
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                conn.execute(sql, {"id": job["id"]})

    assert conn.execute("SELECT status FROM analysis_jobs WHERE id = %(id)s", {"id": job["id"]}).fetchone()[
        "status"
    ] == "pending"


def test_device_blocked_reasons_are_storable(conn, add_game):
    """Слой устройства выдаёт эти причины, поэтому CHECK обязан их пускать."""
    add_game("g.one")
    job = queue.enqueue(conn, "g.one")

    for reason in ("install_interrupted", "store_client_crashed", "package_out_of_allowlist"):
        conn.execute(
            "UPDATE analysis_jobs SET blocked_reason = %(reason)s WHERE id = %(id)s",
            {"reason": reason, "id": job["id"]},
        )
        stored = conn.execute(
            "SELECT blocked_reason FROM analysis_jobs WHERE id = %(id)s", {"id": job["id"]}
        ).fetchone()["blocked_reason"]
        assert stored == reason
