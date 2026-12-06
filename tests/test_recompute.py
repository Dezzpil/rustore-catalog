"""Пересчёт колонок из `raw`: старые результаты не обязаны проходиться заново."""

import copy

import pytest

from rustore_catalog.analysis import recompute, results
from rustore_catalog.analysis.schema import parse_payload
from tests import sandbox
from tests.test_results import SCAN, SCHEMA, _captured, _job


@pytest.fixture
def conn():
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    with sandbox.sandbox_conn(SCHEMA) as c:
        yield c


def _stale_result(conn) -> int:
    """Результат, записанный до появления имён-синонимов: колонки пусты, `raw` полон."""
    raw = copy.deepcopy(SCAN)
    del raw["mechanics"]["primary_mechanic"]
    raw["mechanics"]["primary_tag"] = {"id": "falling_blocks", "status": "observed", "evidence_id": "F-001"}
    raw["ads"] = {"observed_formats": [{"format": "баннер", "status": "observed", "evidence_id": "F-001"}]}
    job = _job(conn, taxonomy_version="2026.12")
    payload, _ = parse_payload(raw, "scan")
    result_id = results.save_result(conn, job, payload, _captured())
    conn.execute(
        """UPDATE analysis_results
              SET primary_mechanic = NULL, mechanic_tags = '{}', unmapped_tags = '{}', ad_formats = '{}'
            WHERE id = %s""",
        (result_id,),
    )
    conn.commit()
    return result_id


def test_plan_reports_only_rows_that_differ(conn):
    result_id = _stale_result(conn)

    changes = recompute.plan(conn)

    assert [change["id"] for change in changes] == [result_id]
    assert changes[0]["new"]["primary_mechanic"] == "falling_blocks"
    assert changes[0]["new"]["ad_formats"] == ["banner"]
    assert changes[0]["old"]["primary_mechanic"] is None


def test_apply_writes_the_columns_and_the_second_plan_is_empty(conn):
    result_id = _stale_result(conn)

    assert recompute.apply(conn, recompute.plan(conn)) == 1

    row = conn.execute(
        "SELECT primary_mechanic, ad_formats, unmapped_tags FROM analysis_results WHERE id = %s",
        (result_id,),
    ).fetchone()
    assert row["primary_mechanic"] == "falling_blocks"
    assert row["ad_formats"] == ["banner"]
    assert row["unmapped_tags"] == ["falling_blocks", "speed_ramp"]
    assert recompute.plan(conn) == []
