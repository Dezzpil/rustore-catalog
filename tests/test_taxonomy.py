"""Авто-релиз таксономии: слаг, подтверждённый двумя играми, попадает в релиз сам.

Подтверждение — это две разные игры с одним slug'ом в `unmapped_tags`. Свободный
текст в тегах, отклонённый владельцем слаг и одиночное совпадение релиз не
выпускают.
"""

import copy

import pytest

from rustore_catalog.analysis import results, taxonomy
from rustore_catalog.analysis.schema import parse_payload
from tests import sandbox
from tests.test_results import SCAN, _captured

SCHEMA = "taxonomy_probe"


@pytest.fixture
def conn():
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    with sandbox.sandbox_conn(SCHEMA) as c:
        results.ensure_release(c, "2026.12")
        yield c


def _result(conn, package_name: str, *, primary: str = "falling_blocks", modifiers=()) -> int:
    """Разбор игры, чьи теги механик ещё не утверждены."""
    conn.execute("INSERT INTO games(package_name) VALUES (%(pkg)s) ON CONFLICT DO NOTHING", {"pkg": package_name})
    raw = copy.deepcopy(SCAN)
    raw["catalog_ref"]["package_name"] = package_name
    raw["mechanics"]["primary_mechanic"] = primary
    raw["mechanics"]["modifiers"] = list(modifiers)
    job = conn.execute(
        """INSERT INTO analysis_jobs(package_name, mode, status, taxonomy_version)
           VALUES (%(pkg)s, 'scan', 'done', '2026.12') RETURNING *""",
        {"pkg": package_name},
    ).fetchone()
    payload, _ = parse_payload(raw, "scan")
    return results.save_result(conn, job, payload, _captured())


def _columns(conn, result_id: int) -> tuple[list[str], list[str]]:
    row = conn.execute(
        "SELECT mechanic_tags, unmapped_tags FROM analysis_results WHERE id = %(id)s", {"id": result_id}
    ).fetchone()
    return row["mechanic_tags"], row["unmapped_tags"]


def test_slug_seen_in_two_games_is_released_and_columns_follow(conn):
    first = _result(conn, "com.example.one", modifiers=["shared_mechanic"])
    second = _result(conn, "com.example.two", modifiers=["shared_mechanic"])

    released = taxonomy.auto_release(conn)

    assert released["tags"] == ["falling_blocks", "shared_mechanic"]
    assert released["version"] == "2026.12.1"
    assert released["recomputed"] == 2
    for result_id in (first, second):
        known, unmapped = _columns(conn, result_id)
        assert known == ["falling_blocks", "shared_mechanic"]
        assert unmapped == []
    assert conn.execute(
        "SELECT status FROM mechanic_tags WHERE id = 'shared_mechanic'"
    ).fetchone()["status"] == "approved"
    release = conn.execute(
        "SELECT tag_count, note FROM taxonomy_releases WHERE version = '2026.12.1'"
    ).fetchone()
    assert release["tag_count"] == 2
    assert "shared_mechanic" in release["note"]


def test_one_game_is_not_a_confirmation(conn):
    _result(conn, "com.example.one", modifiers=["shared_mechanic"])

    assert taxonomy.auto_release(conn) is None
    assert conn.execute("SELECT count(*) AS n FROM taxonomy_releases").fetchone()["n"] == 1


def test_second_run_releases_nothing_new(conn):
    _result(conn, "com.example.one", modifiers=["shared_mechanic"])
    _result(conn, "com.example.two", modifiers=["shared_mechanic"])
    taxonomy.auto_release(conn)

    assert taxonomy.auto_release(conn) is None
    assert conn.execute("SELECT count(*) AS n FROM taxonomy_releases").fetchone()["n"] == 2


def test_free_text_tag_never_reaches_the_taxonomy(conn):
    """Агент иногда пишет в теги русскую фразу с наблюдением — это не slug."""
    _result(conn, "com.example.one", primary="подсказка: счётчик 3 → 2", modifiers=[])
    _result(conn, "com.example.two", primary="подсказка: счётчик 3 → 2", modifiers=[])

    assert taxonomy.auto_release(conn) is None
    assert conn.execute("SELECT count(*) AS n FROM mechanic_tags").fetchone()["n"] == 1  # только line_clear из SCAN


def test_retired_slug_is_not_resurrected(conn):
    conn.execute(
        "INSERT INTO mechanic_tags(id, name, status) VALUES ('shared_mechanic', 'Общая механика', 'retired')"
    )
    conn.commit()
    _result(conn, "com.example.one", modifiers=["shared_mechanic"])
    _result(conn, "com.example.two", modifiers=["shared_mechanic"])

    released = taxonomy.auto_release(conn)

    assert released["tags"] == ["falling_blocks"]
    assert conn.execute(
        "SELECT status FROM mechanic_tags WHERE id = 'shared_mechanic'"
    ).fetchone()["status"] == "retired"
