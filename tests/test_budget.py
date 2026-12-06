"""Бюджет разбора проверяется на настоящей схеме в песочнице: см. `tests/sandbox.py`."""

import pytest

from rustore_catalog.analysis import budget
from tests import sandbox

SCHEMA = "budget_probe"


@pytest.fixture
def conn():
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    with sandbox.sandbox_conn(SCHEMA) as c:
        yield c


def _job(conn, status="running"):
    return sandbox.new_job(conn, status=status)["id"]


def test_start_budget_resets_counter(conn):
    job = _job(conn)
    budget.start_budget(conn, job, 300, 60)
    st = budget.status(conn, job)
    assert (st.actions_used, st.action_budget, st.time_budget_sec) == (0, 60, 300)
    assert st.actions_left == 60
    assert 0 < st.seconds_left <= 300


def test_consume_action_counts_and_commits(conn):
    job = _job(conn)
    budget.start_budget(conn, job, 300, 3)
    assert budget.consume_action(conn, job).actions_used == 1
    assert budget.consume_action(conn, job).actions_used == 2
    assert budget.status(conn, job).actions_left == 1


def test_actions_exhausted_is_refused_by_sql(conn):
    job = _job(conn)
    budget.start_budget(conn, job, 300, 2)
    budget.consume_action(conn, job)
    budget.consume_action(conn, job)
    with pytest.raises(budget.BudgetExhausted) as e:
        budget.consume_action(conn, job)
    assert e.value.kind == "actions"
    assert budget.status(conn, job).actions_used == 2


def test_time_exhausted_is_refused_by_sql(conn):
    job = _job(conn)
    budget.start_budget(conn, job, 60, 100)
    conn.execute(
        "UPDATE analysis_jobs SET budget_started_at = clock_timestamp() - interval '10 minutes' WHERE id = %s",
        (job,),
    )
    conn.commit()
    with pytest.raises(budget.BudgetExhausted) as e:
        budget.consume_action(conn, job)
    assert e.value.kind == "time"
    assert budget.status(conn, job).actions_used == 0


def test_not_running_job_refuses_actions(conn):
    job = _job(conn, status="cancelled")
    budget.start_budget(conn, job, 300, 60)
    with pytest.raises(budget.BudgetExhausted) as e:
        budget.consume_action(conn, job)
    assert e.value.kind == "not_running"


def test_missing_job_is_reported(conn):
    with pytest.raises(budget.BudgetExhausted) as e:
        budget.consume_action(conn, 999999)
    assert e.value.kind == "missing"


def test_budget_not_started_is_reported(conn):
    job = _job(conn)
    with pytest.raises(budget.BudgetExhausted) as e:
        budget.consume_action(conn, job)
    assert e.value.kind == "not_started"


def test_heartbeat_moves_the_stale_marker(conn):
    job = _job(conn)
    budget.start_budget(conn, job, 300, 60)
    conn.execute("UPDATE analysis_jobs SET heartbeat_at = clock_timestamp() - interval '1 hour' WHERE id = %s", (job,))
    conn.commit()
    budget.heartbeat(conn, job)
    age = conn.execute(
        "SELECT EXTRACT(EPOCH FROM (clock_timestamp() - heartbeat_at)) AS age FROM analysis_jobs WHERE id = %s",
        (job,),
    ).fetchone()["age"]
    assert age < 5


def test_budget_writes_stay_in_the_sandbox_schema(conn):
    """Бюджет пишет по `search_path`: его строк в живой схеме не появляется.

    Прежняя проверка «в `public` нет analysis-таблиц» меряла неприменённую
    миграцию, а не изоляцию, и после применения `002_analysis.sql` владельцем
    стала ложной. Здесь проверка работает и до, и после применения.
    """
    job = _job(conn)
    budget.start_budget(conn, job, 300, 60)
    budget.consume_action(conn, job)

    assert conn.execute("SELECT current_schema() AS s").fetchone()["s"] == SCHEMA
    assert conn.execute("SELECT count(*) AS n FROM analysis_jobs WHERE id = %s", (job,)).fetchone()["n"] == 1
    if conn.execute("SELECT to_regclass('public.analysis_jobs') IS NOT NULL AS present").fetchone()["present"]:
        leaked = conn.execute(
            "SELECT count(*) AS n FROM public.analysis_jobs WHERE package_name = %s", (sandbox.PACKAGE,)
        ).fetchone()["n"]
        assert leaked == 0
