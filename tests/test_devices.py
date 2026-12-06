"""Устройства: карантин после повторных стен самого устройства и резерв свободных."""

import pytest

from rustore_catalog.analysis import queue, worker
from rustore_catalog.config import settings

SERIAL = "R58M12"
AVD = "emulator-5554"


def _device(conn, status: str = "free") -> None:
    conn.execute(
        "INSERT INTO analysis_devices(serial, kind, status) VALUES (%(serial)s, 'phone', %(status)s)",
        {"serial": SERIAL, "status": status},
    )


def _avd(conn, serial: str = AVD, status: str = "free") -> None:
    conn.execute(
        "INSERT INTO analysis_devices(serial, kind, status) VALUES (%(serial)s, 'avd', %(status)s)",
        {"serial": serial, "status": status},
    )


def _closed_job(conn, add_game, package_name: str, reason: str | None) -> None:
    add_game(package_name)
    job = queue.enqueue(conn, package_name, "scan")
    conn.execute(
        "UPDATE analysis_jobs SET device_serial = %(serial)s WHERE id = %(id)s",
        {"serial": SERIAL, "id": job["id"]},
    )
    queue.finish(conn, job["id"], "blocked", blocked_reason=reason)


def test_three_device_blockers_in_a_row_quarantine_the_device(conn, add_game):
    _device(conn)
    for i, reason in enumerate(("device_locked", "store_client_crashed", "store_client_missing")):
        _closed_job(conn, add_game, f"g.{i}", reason)

    assert worker.maybe_quarantine(conn, SERIAL) is True

    row = conn.execute("SELECT status, job_id FROM analysis_devices WHERE serial = %(s)s", {"s": SERIAL}).fetchone()
    assert row["status"] == "quarantine"
    assert row["job_id"] is None


def test_game_blocker_breaks_the_streak(conn, add_game):
    _device(conn)
    _closed_job(conn, add_game, "g.0", "device_locked")
    _closed_job(conn, add_game, "g.1", "forced_login")
    _closed_job(conn, add_game, "g.2", "store_client_crashed")

    assert worker.maybe_quarantine(conn, SERIAL) is False

    row = conn.execute("SELECT status FROM analysis_devices WHERE serial = %(s)s", {"s": SERIAL}).fetchone()
    assert row["status"] == "free"


def test_two_blockers_are_not_enough(conn, add_game):
    _device(conn)
    _closed_job(conn, add_game, "g.0", "device_locked")
    _closed_job(conn, add_game, "g.1", "store_client_crashed")

    assert worker.maybe_quarantine(conn, SERIAL) is False


def test_quarantined_device_is_not_reserved_until_the_owner_resets_it(conn):
    _device(conn, status="quarantine")
    assert worker._reserve_device(conn) is None

    conn.execute("UPDATE analysis_devices SET status = 'free' WHERE serial = %(s)s", {"s": SERIAL})
    assert worker._reserve_device(conn) == SERIAL


def test_blockers_of_another_device_do_not_count(conn, add_game):
    _device(conn)
    for i, reason in enumerate(("device_locked", "store_client_crashed", "store_client_missing")):
        add_game(f"g.{i}")
        job = queue.enqueue(conn, f"g.{i}", "scan")
        conn.execute(
            "UPDATE analysis_jobs SET device_serial = 'other' WHERE id = %(id)s", {"id": job["id"]}
        )
        queue.finish(conn, job["id"], "blocked", blocked_reason=reason)

    assert worker.maybe_quarantine(conn, SERIAL) is False


@pytest.mark.parametrize("reason", ["battery_low", "cellular_only", "not_enough_storage"])
def test_recoverable_conditions_do_not_quarantine(conn, add_game, reason):
    """Заряд, Wi-Fi и место лечатся без вмешательства владельца: карантин не нужен."""
    _device(conn)
    for i in range(worker.QUARANTINE_AFTER):
        _closed_job(conn, add_game, f"g.{i}", reason)

    assert worker.maybe_quarantine(conn, SERIAL) is False


def test_emulator_is_not_reserved_by_default(conn):
    """На AVD нет клиента RuStore с сессией владельца: по умолчанию он в работе не участвует."""
    _avd(conn)

    assert worker._reserve_device(conn) is None


def test_emulator_is_reserved_when_the_owner_allows_it(conn, monkeypatch):
    monkeypatch.setattr(settings, "analysis_allow_emulator", True)
    _avd(conn)

    assert worker._reserve_device(conn) == AVD


def test_phone_goes_first_even_with_an_emulator_free(conn, monkeypatch):
    monkeypatch.setattr(settings, "analysis_allow_emulator", True)
    _avd(conn)
    _device(conn)

    assert worker._reserve_device(conn) == SERIAL


def test_fake_driver_keeps_its_devices(conn):
    """Фейковый прогон эмулятором не является: гейт на него не распространяется."""
    _avd(conn, serial="fake-1")

    assert worker._reserve_device(conn, "fake") == "fake-1"
