"""Захват задачи разбора: зависимости, гейт, попытки, рубильники, осиротевшие задачи."""

import pytest

from rustore_catalog.analysis import gate, queue
from rustore_catalog.config import settings


@pytest.fixture(autouse=True)
def session_dir(tmp_path, monkeypatch):
    """Файл HALT проверяется на диске: уводим каталог сессий во временный каталог теста."""
    path = tmp_path / "analysis"
    path.mkdir()
    monkeypatch.setattr(settings, "analysis_session_dir", str(path))
    return path


def _job(conn, job_id):
    return conn.execute("SELECT * FROM analysis_jobs WHERE id = %(id)s", {"id": job_id}).fetchone()


def test_two_claims_take_different_jobs(conn, add_game):
    add_game("g.one")
    add_game("g.two")
    queue.enqueue(conn, "g.one")
    queue.enqueue(conn, "g.two")

    first, second = queue.claim(conn), queue.claim(conn)

    assert first["id"] != second["id"]
    assert {first["status"], second["status"]} == {"running"}
    assert first["attempts"] == 1
    assert queue.claim(conn) is None


def test_claim_respects_priority_then_id(conn, add_game):
    add_game("g.low")
    add_game("g.high")
    low = queue.enqueue(conn, "g.low", priority=0)
    high = queue.enqueue(conn, "g.high", priority=10)

    assert queue.claim(conn)["id"] == high["id"]
    assert queue.claim(conn)["id"] == low["id"]


def test_deep_dive_waits_for_its_scan(conn, add_game):
    add_game("g.one")
    scan = queue.enqueue(conn, "g.one", "scan")
    deep = queue.enqueue(conn, "g.one", "deep_dive")
    assert deep["depends_on_job_id"] == scan["id"]

    assert queue.claim(conn)["id"] == scan["id"]
    assert queue.claim(conn) is None  # scan ещё в работе, deep_dive не берём

    queue.finish(conn, scan["id"], "done")
    assert queue.claim(conn)["id"] == deep["id"]


def test_claim_skips_game_that_became_multiplayer(conn, add_game):
    add_game("late.mp")
    add_game("next.one")
    late = queue.enqueue(conn, "late.mp", priority=10)
    nxt = queue.enqueue(conn, "next.one", priority=0)
    conn.execute("INSERT INTO tags(id, label) VALUES (39, 'Многопользовательская игра') ON CONFLICT DO NOTHING")
    conn.execute("INSERT INTO game_tags(package_name, tag_id) VALUES ('late.mp', 39)")

    claimed = queue.claim(conn)

    assert claimed["id"] == nxt["id"]
    skipped = _job(conn, late["id"])
    assert skipped["status"] == "skipped"
    assert skipped["blocked_reason"] == "multiplayer_discovered"
    assert skipped["attempts"] == 0  # попытка не потрачена: ретрая не будет


def test_attempts_exhausted_becomes_failed(conn, add_game, monkeypatch):
    monkeypatch.setattr(settings, "analysis_max_attempts", 2)
    add_game("g.one")
    job = queue.enqueue(conn, "g.one")
    conn.execute("UPDATE analysis_jobs SET attempts = 2 WHERE id = %(id)s", {"id": job["id"]})

    assert queue.claim(conn) is None

    failed = _job(conn, job["id"])
    assert failed["status"] == "failed"
    assert failed["attempts"] == 2


def test_terminal_jobs_are_never_picked_up_again(conn, add_game):
    for package_name in ("g.blocked", "g.skipped", "g.cancelled"):
        add_game(package_name)
        job = queue.enqueue(conn, package_name)
        reason = "multiplayer_discovered" if package_name == "g.skipped" else None
        status = package_name.split(".")[1]
        queue.finish(conn, job["id"], status, blocked_reason=reason)

    assert queue.claim(conn) is None
    assert queue.sweep_orphans(conn) == []


def test_retry_refuses_skipped_but_returns_blocked_to_the_queue(conn, add_game):
    add_game("g.blocked")
    add_game("g.skipped")
    blocked = queue.enqueue(conn, "g.blocked")
    skipped = queue.enqueue(conn, "g.skipped")
    queue.finish(conn, blocked["id"], "blocked", blocked_reason="battery_low")
    queue.finish(conn, skipped["id"], "skipped", blocked_reason="multiplayer_discovered")

    with pytest.raises(queue.JobNotRetryableError):
        queue.retry(conn, skipped["id"])

    retried = queue.retry(conn, blocked["id"])
    assert retried["status"] == "pending"
    assert retried["blocked_reason"] is None
    assert queue.claim(conn)["id"] == blocked["id"]


def test_failed_job_waits_a_pause_and_returns_to_the_queue(conn, add_game):
    """Обрыв сеанса не должен требовать кнопки: владелец убрал телефон — очередь сама."""
    add_game("g.fail")
    job = queue.enqueue(conn, "g.fail")
    queue.claim(conn)
    queue.finish(conn, job["id"], "failed", error="агент не запустился: boom")

    deferred = queue.defer_retry(conn, job["id"], "агент не запустился: boom")

    assert deferred["status"] == "pending"
    assert deferred["error"] == "агент не запустился: boom"
    assert deferred["earliest_at"] is not None
    assert queue.claim(conn) is None  # до срока задачу не берём


def test_deferred_job_is_claimable_after_the_pause(conn, add_game):
    add_game("g.late")
    job = queue.enqueue(conn, "g.late")
    queue.claim(conn)
    queue.finish(conn, job["id"], "failed", error="device_disconnected")
    queue.defer_retry(conn, job["id"], "device_disconnected")
    conn.execute("UPDATE analysis_jobs SET earliest_at = now() - interval '1 second' WHERE id = %(id)s",
                 {"id": job["id"]})

    again = queue.claim(conn)

    assert again["id"] == job["id"]
    assert again["attempts"] == 2


def test_defer_stops_when_attempts_are_exhausted(conn, add_game, monkeypatch):
    monkeypatch.setattr(settings, "analysis_max_attempts", 1)
    add_game("g.once")
    job = queue.enqueue(conn, "g.once")
    queue.claim(conn)
    queue.finish(conn, job["id"], "failed", error="boom")

    assert queue.defer_retry(conn, job["id"], "boom") is None
    assert _job(conn, job["id"])["status"] == "failed"


def test_install_block_waits_for_a_human_not_for_a_pause(conn, add_game):
    """`blocked_reason` — исход установки: его снимает владелец, а не таймер."""
    add_game("g.cell")
    job = queue.enqueue(conn, "g.cell")
    queue.claim(conn)
    queue.finish(conn, job["id"], "blocked", blocked_reason="cellular_only")

    assert queue.defer_retry(conn, job["id"], "нет Wi-Fi") is None
    row = _job(conn, job["id"])
    assert row["status"] == "blocked" and row["blocked_reason"] == "cellular_only"


def test_session_break_without_a_reason_is_deferred(conn, add_game):
    add_game("g.store")
    job = queue.enqueue(conn, "g.store")
    queue.claim(conn)
    queue.finish(conn, job["id"], "blocked", error="сеанс оборван: на экране ru.vk.store")

    assert queue.defer_retry(conn, job["id"], "сеанс оборван: на экране ru.vk.store")["status"] == "pending"


def test_paused_flag_stops_claim(conn, add_game):
    add_game("g.one")
    queue.enqueue(conn, "g.one")
    conn.execute("INSERT INTO analysis_control(id, paused, note) VALUES (true, true, 'проверка')")

    assert queue.is_paused(conn) is True
    assert queue.claim(conn) is None


def test_halt_file_stops_claim(conn, add_game, session_dir):
    add_game("g.one")
    queue.enqueue(conn, "g.one")
    (session_dir / "HALT").write_text("", encoding="utf-8")

    assert queue.is_paused(conn) is True
    assert queue.claim(conn) is None

    (session_dir / "HALT").unlink()
    assert queue.is_paused(conn) is False
    assert queue.claim(conn) is not None


def test_stale_heartbeat_is_swept_back_to_pending(conn, add_game):
    add_game("g.one")
    job = queue.enqueue(conn, "g.one")
    queue.claim(conn)

    assert queue.sweep_orphans(conn) == []  # пульс свежий

    conn.execute(
        "UPDATE analysis_jobs SET heartbeat_at = now() - interval '10 minutes' WHERE id = %(id)s",
        {"id": job["id"]},
    )
    swept = queue.sweep_orphans(conn)

    assert [row["id"] for row in swept] == [job["id"]]
    assert _job(conn, job["id"])["status"] == "pending"
    assert queue.claim(conn)["id"] == job["id"]


def test_sweep_frees_the_device_held_by_a_dead_worker(conn, add_game):
    """Убитый воркер не доходит до `_release_device`: освобождать должен сторож.

    Иначе само Лечение очереди недостижимо — слот без свободного устройства
    не доходит даже до попытки взять задачу.
    """
    add_game("g.one")
    job = queue.enqueue(conn, "g.one")
    queue.claim(conn)
    conn.execute(
        "INSERT INTO analysis_devices(serial, kind, status, job_id) VALUES ('S1', 'phone', 'busy', %(id)s)",
        {"id": job["id"]},
    )
    conn.execute("UPDATE analysis_jobs SET heartbeat_at = now() - interval '10 minutes' WHERE id = %(id)s", {"id": job["id"]})

    swept = queue.sweep_orphans(conn)

    assert [row["id"] for row in swept] == [job["id"]]
    device = conn.execute("SELECT status, job_id FROM analysis_devices WHERE serial = 'S1'").fetchone()
    assert (device["status"], device["job_id"]) == ("free", None)


def test_sweep_frees_a_device_left_busy_without_a_job(conn):
    """`busy` без задачи — след ручной правки очереди или воркера, убитого между резервом и захватом.

    Живой слот резервирует устройство до того, как задача пристегнута, поэтому
    свобода наступает только по истечении окна сторожа: иначе два слота
    забронировали бы один телефон.
    """
    conn.execute(
        """INSERT INTO analysis_devices(serial, kind, status, job_id, last_seen_at)
           VALUES ('S9', 'phone', 'busy', NULL, now() - interval '10 minutes'),
                  ('S10', 'phone', 'busy', NULL, now())"""
    )

    queue.sweep_orphans(conn)

    rows = conn.execute("SELECT serial, status FROM analysis_devices ORDER BY serial").fetchall()
    assert {r["serial"]: r["status"] for r in rows} == {"S9": "free", "S10": "busy"}


def test_sweep_never_touches_a_quarantined_device(conn):
    """Карантин снимает человек: сторож не имеет права выпускать на него игры."""
    conn.execute("INSERT INTO analysis_devices(serial, kind, status) VALUES ('S11', 'phone', 'quarantine')")

    queue.sweep_orphans(conn)

    assert conn.execute("SELECT status FROM analysis_devices WHERE serial='S11'").fetchone()["status"] == "quarantine"


def test_enqueue_rejects_multiplayer_game(conn, add_game):
    add_game("mp.game", tags=(30, 1))

    with pytest.raises(gate.MultiplayerGameError) as excinfo:
        queue.enqueue(conn, "mp.game")

    assert excinfo.value.tags == [{"id": 30, "label": "Кооперативная многопользовательская игра"}]
    assert queue.list_jobs(conn) == []


def test_enqueue_rejects_unknown_package(conn):
    with pytest.raises(queue.UnknownGameError):
        queue.enqueue(conn, "not.in.catalog")


def test_enqueue_rejects_second_open_job(conn, add_game):
    add_game("g.one")
    first = queue.enqueue(conn, "g.one")

    with pytest.raises(queue.DuplicateJobError) as excinfo:
        queue.enqueue(conn, "g.one")

    assert excinfo.value.job_id == first["id"]


def test_enqueue_pins_budget_and_taxonomy(conn, add_game):
    add_game("g.one")

    job = queue.enqueue(conn, "g.one", "scan", origin="cli", priority=5)

    assert job["origin"] == "cli"
    assert job["priority"] == 5
    assert job["time_budget_sec"] == settings.analysis_scan_time_budget_sec
    assert job["action_budget"] == settings.analysis_scan_action_budget
    assert job["taxonomy_version"] == settings.analysis_taxonomy_version
    assert job["network_policy"] == settings.analysis_network_policy
    assert job["target_ver_code"] == 160


def test_classify_reports_hard_soft_and_untagged(conn, add_game):
    add_game("hard.game", tags=(39, 1))
    add_game("soft.game", tags=(73,))
    add_game("bare.game")

    hard = gate.classify(conn, "hard.game")
    soft = gate.classify(conn, "soft.game")
    bare = gate.classify(conn, "bare.game")

    assert hard.allowed is False
    assert [t["id"] for t in hard.hard_tags] == [39]
    assert hard.untagged is False
    assert soft.allowed is True
    assert [t["id"] for t in soft.soft_tags] == [73]
    assert bare.allowed is True
    assert bare.untagged is True


def test_sql_not_multiplayer_covers_both_channels(conn, add_game):
    add_game("tagged.game", tags=(174,))
    add_game("observed.game")
    add_game("clean.game")
    job = queue.enqueue(conn, "observed.game")
    conn.execute(
        """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, is_multiplayer_observed)
           VALUES (%(job)s, 1, 'observed.game', 'scan', 'ok', true)""",
        {"job": job["id"]},
    )
    params = {}
    sql = "SELECT g.package_name FROM games g WHERE " + gate.sql_not_multiplayer(params) + " ORDER BY 1"

    assert [r["package_name"] for r in conn.execute(sql, params).fetchall()] == ["clean.game"]


def test_unchecked_multiplayer_does_not_block_the_game(conn, add_game):
    """Разбор без наблюдения мультиплеера пишет NULL — и гейт не считает это запретом."""
    add_game("unchecked.game")
    job = queue.enqueue(conn, "unchecked.game")
    conn.execute(
        """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, is_multiplayer_observed)
           VALUES (%(job)s, 1, 'unchecked.game', 'scan', 'ok', NULL)""",
        {"job": job["id"]},
    )

    eligibility = gate.classify(conn, "unchecked.game")
    assert eligibility.observed is False
    assert eligibility.allowed is True

    params = {}
    sql = "SELECT g.package_name FROM games g WHERE " + gate.sql_not_multiplayer(params)
    assert [r["package_name"] for r in conn.execute(sql, params).fetchall()] == ["unchecked.game"]


def _observe_multiplayer(conn, job):
    conn.execute(
        """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, is_multiplayer_observed)
           VALUES (%(job)s, 1, %(pkg)s, 'scan', 'ok', true)""",
        {"job": job["id"], "pkg": job["package_name"]},
    )


def test_enqueue_rejects_game_observed_as_multiplayer(conn, add_game):
    add_game("observed.game")
    job = queue.enqueue(conn, "observed.game")
    _observe_multiplayer(conn, job)

    with pytest.raises(gate.MultiplayerGameError) as excinfo:
        queue.enqueue(conn, "observed.game", "deep_dive")

    assert excinfo.value.tags == [{"id": None, "label": gate.OBSERVED_LABEL}]


def test_claim_skips_game_observed_as_multiplayer(conn, add_game):
    add_game("observed.game")
    add_game("clean.game")
    observed = queue.enqueue(conn, "observed.game")
    queue.enqueue(conn, "clean.game")
    _observe_multiplayer(conn, observed)

    assert queue.claim(conn)["package_name"] == "clean.game"
    skipped = _job(conn, observed["id"])
    assert skipped["status"] == "skipped"
    assert skipped["blocked_reason"] == "multiplayer_discovered"


def test_enqueue_pins_the_latest_taxonomy_release(conn, add_game):
    """Авто-релиз выпускает новую версию — следующая задача считается на ней."""
    add_game("g.one")
    conn.execute("INSERT INTO taxonomy_releases(version, note) VALUES ('2026.12.3', 'авто-релиз')")

    job = queue.enqueue(conn, "g.one")

    assert job["taxonomy_version"] == "2026.12.3"
