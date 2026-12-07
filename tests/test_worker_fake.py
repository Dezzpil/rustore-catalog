"""Сквозной прогон на фейковом драйвере: claim → install → playctl → pydantic → БД.

Ни adb, ни `qodercli` не вызываются. Агент подменён функцией, которая дергает
`playctl` в том же процессе — так проверяется весь путь до записи в базу, а не
отдельные его куски. Схема поднимается в песочнице, живая `public` не затрагивается.
"""

import json
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from rustore_catalog import db, playctl
from rustore_catalog.analysis import drafts, queue, runner, worker
from rustore_catalog.analysis.schema import _walk_claims, parse_payload
from rustore_catalog.config import settings
from rustore_catalog.device import store
from tests import fake_catalog, sandbox

SCHEMA = "worker_probe"
PACKAGE = "com.example.tetris"

GAME_FIELD = fake_catalog.hierarchy(
    fake_catalog.node("Счёт: 120", bounds="[0,0][1080,200]"),
    fake_catalog.node("Следующая фигура", bounds="[0,300][1080,400]"),
)

GAME_RESULT = fake_catalog.hierarchy(
    fake_catalog.node("Рекорд: 120", bounds="[0,0][1080,200]"),
    fake_catalog.node(
        "Ещё раз",
        resource_id="id/btn_again",
        cls="android.widget.Button",
        clickable=True,
        bounds="[240,1200][840,1360]",
    ),
)

# Экраны стора взяты из фикстур: на них уже проверен шаг установки.
CATALOG = [
    {"id": "001", "fixture": "store_install_page.xml", "role": "store_page", "next": "002"},
    {"id": "002", "fixture": "store_consent_dialog.xml", "role": "consent", "next": "003"},
    {"id": "003", "fixture": "store_install_page.xml", "role": "installing", "next": "004",
     "installs": 142},
    {"id": "004", "xml": GAME_FIELD, "role": "game", "next": "005"},
    {"id": "005", "xml": GAME_RESULT, "next": "004"},
]


@pytest.fixture
def sandbox_schema():
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    with sandbox.sandbox_full_schema(SCHEMA) as schema:
        yield schema


@pytest.fixture
def wired(sandbox_schema, tmp_path, monkeypatch):
    """Песочница, настройки и нулевые паузы установки."""
    monkeypatch.setattr(db, "connect", sandbox.connect_to(sandbox_schema))
    session = tmp_path / "var"
    monkeypatch.setattr(settings, "analysis_session_dir", str(session))
    monkeypatch.setattr(settings, "analysis_device_driver", "fake")
    monkeypatch.setattr(settings, "analysis_enabled", True)
    monkeypatch.setattr(settings, "analysis_max_parallel", 1)
    monkeypatch.setenv("ANALYSIS_FAKE_DIR", str(tmp_path / "catalog"))
    # Оба рубильника включаются явно: по умолчанию они закрыты (в стор не ходим,
    # чужую установку не удаляем), и закрытое состояние проверяется отдельно.
    monkeypatch.setattr(settings, "analysis_allow_store_navigation", True)
    monkeypatch.setattr(settings, "analysis_uninstall_after", True)
    # Цикл установки и запуск игры не должны ждать по пять секунд в тесте
    for name in ("PAGE_SETTLE_SEC", "POLL_SEC", "LAUNCH_SETTLE_SEC"):
        monkeypatch.setattr(store, name, 0.0)
    fake_catalog.build_catalog(tmp_path / "catalog", CATALOG)

    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO games(package_name, name, url, file_size, rating_votes,
                   monthly_downloads, downloads_bucket, raw)
               VALUES (%(pkg)s, 'Тетрис', %(url)s, 6291456, 900, 4500, 100000,
                       '{"verCode": 142}'::jsonb)""",
            {"pkg": PACKAGE, "url": f"https://www.rustore.ru/catalog/app/{PACKAGE}"},
        )
        conn.commit()
    finally:
        conn.close()
    return session


def _store_page_for(package: str, title: str) -> str:
    """Страница стора своей игры: заголовок с названием и кнопка «Скачать».

    Название на странице обязательно: установщик сверяет его с каталожным, чтобы
    не тапнуть кнопку чужой карточки на той же странице.
    """
    return fake_catalog.hierarchy(
        fake_catalog.node(title, bounds="[0,100][1080,200]", package="ru.vk.store"),
        fake_catalog.node(
            "Скачать",
            resource_id="ru.vk.store:id/btn_install",
            cls="android.widget.Button",
            clickable=True,
            bounds="[48,560][1032,680]",
            package="ru.vk.store",
        ),
    )


def _catalog_for(package: str, title: str = "Тетрис") -> list[dict]:
    """Тот же сценарий, но игровые экраны помечены чужим пакетом."""
    field = fake_catalog.hierarchy(
        fake_catalog.node("Счёт: 120", bounds="[0,0][1080,200]", package=package),
        fake_catalog.node("Следующая фигура", bounds="[0,300][1080,400]", package=package),
    )
    result = fake_catalog.hierarchy(
        fake_catalog.node("Рекорд: 120", bounds="[0,0][1080,200]", package=package),
        fake_catalog.node(
            "Ещё раз",
            resource_id="id/btn_again",
            cls="android.widget.Button",
            clickable=True,
            bounds="[240,1200][840,1360]",
            package=package,
        ),
    )
    return [
        {"id": "001", "xml": _store_page_for(package, title), "role": "store_page", "next": "002"},
        {"id": "002", "fixture": "store_consent_dialog.xml", "role": "consent", "next": "003"},
        {"id": "003", "fixture": "store_install_page.xml", "role": "installing", "next": "004",
         "installs": 142},
        {"id": "004", "xml": field, "role": "game", "next": "005"},
        {"id": "005", "xml": result, "next": "004"},
    ]


def _enqueue(package: str = PACKAGE) -> dict:
    conn = db.connect()
    try:
        job = queue.enqueue(conn, package, "scan", origin="cli")
        conn.commit()
        return job
    finally:
        conn.close()


def _fetch(sql: str, params: tuple = ()) -> list[dict]:
    conn = db.connect()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _payload(evidence_ids: list[str], package: str = PACKAGE) -> dict:
    """Ответ агента: каждая улика подтверждает своё наблюдение."""
    return {
        "run": {"status": "ok", "game_version": "1.4.2", "ver_code": 142, "locale": "ru-RU",
                "network": "wifi", "duration_sec": 180, "actions_used": 2},
        "catalog_ref": {"package_name": package},
        "mechanics": {
            "core_loop": "Перекладывает фигуры в стакан, пока не соберёт полные ряды",
            "primary_mechanic": "falling_blocks",
            "rules": [
                {"status": "observed", "value": "ряд исчезает", "evidence_id": evidence_ids[0]},
                {"status": "observed", "value": "счёт растёт", "evidence_id": evidence_ids[1]},
            ],
            "controls": {"status": "observed", "value": "тап", "evidence_id": evidence_ids[2]},
        },
        "coverage": {"coverage_percent": 50},
        "evidence": [{"evidence_id": eid} for eid in evidence_ids],
    }


def _agent(seen: dict, package: str = PACKAGE):
    """Агент без CLI: играет через `playctl` и сдаёт результат."""

    def agent(conn, job, driver):
        seen["driver"] = driver
        seen["job_id"] = job["id"]
        seen["ver_code"] = driver.package_version_code(package)
        kwargs = {"conn": conn, "driver": driver, "job_id": job["id"]}

        code, state = playctl.call(["state"], **kwargs)
        assert code == 0, state
        assert state["budget"]["actions_left"] == settings.analysis_scan_action_budget
        assert state["foreground_pkg"] == package

        code, first = playctl.call(["shot", "--label", "игровое поле"], **kwargs)
        assert code == 0, first
        assert first["suppressed"] is False

        code, second = playctl.call(["tap", "540", "1280", "--label", "результат"], **kwargs)
        assert code == 0, second

        code, third = playctl.call(["tap", "540", "1280", "--label", "следующий цикл"], **kwargs)
        assert code == 0, third

        seen["evidence"] = [first["evidence_id"], second["evidence_id"], third["evidence_id"]]
        payload = _payload(seen["evidence"], package)
        code, done = playctl.call(["done", "--json", json.dumps(payload, ensure_ascii=False)], **kwargs)
        assert code == 0, done
        seen["done"] = done

        transcript = Path(settings.analysis_session_dir) / runner.transcript_relative(job["id"])
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text('{"result": "транскрипт не канал результата"}', encoding="utf-8")
        return runner.AgentRun(
            session_id=runner.session_uuid(job["id"]),
            argv=["подменённый агент"],
            env={},
            transcript_path=transcript,
            stderr_path=transcript.with_name(transcript.name + ".stderr"),
            returncode=0,
            timed_out=False,
            interrupted=False,
            duration_sec=0.0,
        )

    return agent


def _adb_log(session: Path, job_id: int) -> list[dict]:
    path = session / str(job_id) / "adb.log"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_worker_drives_a_job_from_claim_to_done(wired):
    job = _enqueue()

    seen: dict = {}
    code = worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False)

    assert code == 0
    assert seen["job_id"] == job["id"]
    assert seen["ver_code"] == 142

    row = _fetch("SELECT * FROM analysis_jobs WHERE id = %s", (job["id"],))[0]
    assert row["status"] == "done"
    assert row["device_serial"] == "fake-1"
    assert row["installed_by_job"] is True
    assert row["actions_used"] == 2

    result = _fetch("SELECT * FROM analysis_results WHERE job_id = %s", (job["id"],))[0]
    assert result["status"] == "ok"
    assert result["core_loop"].startswith("Перекладывает")
    assert result["unmapped_tags"] == ["falling_blocks"]
    assert result["device_serial"] == "fake-1"
    assert result["app_ver_code"] == 142

    evidence = _fetch(
        "SELECT evidence_id, path, suppressed, claim_count FROM analysis_evidence "
        "WHERE result_id = %s ORDER BY evidence_id",
        (result["id"],),
    )
    assert [row["evidence_id"] for row in evidence] == sorted(seen["evidence"])
    for row in evidence:
        assert row["suppressed"] is False
        assert row["claim_count"] >= 1
        assert (wired / row["path"]).is_file()


def test_absent_game_blocks_the_job_and_the_store_is_never_opened(wired, monkeypatch):
    """Стор закрыт по умолчанию: игры нет на телефоне — задача блокируется, агент не зовётся."""
    monkeypatch.setattr(settings, "analysis_allow_store_navigation", False)
    job = _enqueue()
    seen: dict = {}

    worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False)

    row = _fetch("SELECT status, blocked_reason, error FROM analysis_jobs WHERE id = %s", (job["id"],))[0]
    assert row["status"] == "blocked"
    assert row["blocked_reason"] is None
    assert "не установлен" in row["error"]
    assert seen == {}
    # Журнал установки лежит в каталоге задачи, а не в `adhoc`
    argv = [record["argv"] for record in _adb_log(wired, job["id"])]
    assert argv
    assert not [a for a in argv if "start" in a]
    assert not [a for a in argv if "input" in a]


def test_every_observed_claim_has_a_frame_on_disk(wired):
    job = _enqueue()

    seen: dict = {}
    worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False)

    result = _fetch("SELECT id, raw FROM analysis_results WHERE job_id = %s", (job["id"],))[0]
    payload, _ = parse_payload(result["raw"], "scan")
    observed = [claim for claim in _walk_claims(payload) if claim.status == "observed"]
    assert len(observed) == 3

    paths = {
        row["evidence_id"]: row["path"]
        for row in _fetch(
            "SELECT evidence_id, path FROM analysis_evidence WHERE result_id = %s",
            (result["id"],),
        )
    }
    for claim in observed:
        assert claim.evidence_id in paths
        assert (wired / paths[claim.evidence_id]).is_file()


def test_worker_removes_the_game_and_keeps_only_referenced_frames(wired):
    job = _enqueue()

    seen: dict = {}
    worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False)

    uninstalled = [
        record["argv"]
        for record in _adb_log(wired, job["id"])
        if "uninstall" in record["argv"] and PACKAGE in record["argv"]
    ]
    assert len(uninstalled) == 1

    kept = {
        Path(row["path"]).stem
        for row in _fetch(
            """SELECT e.path FROM analysis_evidence e JOIN analysis_results r ON r.id = e.result_id
               WHERE r.job_id = %s AND e.path IS NOT NULL""",
            (job["id"],),
        )
    }
    directory = wired / str(job["id"]) / "evidence"
    assert kept
    assert {path.stem for path in directory.iterdir()} == kept


def test_frames_of_an_attempt_without_a_result_are_kept(wired):
    """Попытка без результата не удаляет кадры: на них сошлётся результат следующего прохода."""
    job = _enqueue()
    directory = wired / str(job["id"]) / "evidence"
    directory.mkdir(parents=True, exist_ok=True)
    frame = directory / "F-001.png"
    frame.write_bytes(b"png")

    with db.connection() as conn:
        worker.prune_evidence(conn, job["id"])

    assert frame.is_file()


def test_audit_of_the_fake_run_matches_the_budget(wired):
    job = _enqueue()

    seen: dict = {}
    worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False)

    conn = db.connect()
    try:
        code, out = playctl.call(["audit", "--job", str(job["id"])], conn=conn)
    finally:
        conn.close()

    assert code == 0, out
    assert out["actions_used"] == out["adb_input_commands_after_budget_start"] == 2
    assert out["suspicious"] == []
    assert out["transcript_present"] is True


def test_worker_sweeps_a_job_orphaned_by_a_killed_worker(wired):
    """Сторож обязан жить в цикле слота: иначе осиротевшая `running` не вернётся никогда.

    SIGTERM воркеру не доходит ни до `finish`, ни до `_release_device` — задача
    оставалась `running` с протухшим пульсом, а очередь была закрыта до ручной
    правки схемы. Замерено на живом железе 2026-12-06: три убитых прогона подряд.
    """
    job = _enqueue()
    conn = db.connect()
    try:
        conn.execute(
            """UPDATE analysis_jobs
               SET status = 'running', claimed_at = now() - interval '10 minutes',
                   heartbeat_at = now() - interval '10 minutes'
               WHERE id = %(id)s""",
            {"id": job["id"]},
        )
        conn.commit()
    finally:
        conn.close()

    seen: dict = {}
    worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False, idle_sec=0.05)

    assert seen["job_id"] == job["id"]
    assert _fetch("SELECT status FROM analysis_jobs WHERE id = %s", (job["id"],))[0]["status"] == "done"
    assert _fetch("SELECT count(*) AS n FROM analysis_devices WHERE status = 'busy'")[0]["n"] == 0


def test_paused_queue_is_not_claimed(wired):
    job = _enqueue()
    conn = db.connect()
    try:
        conn.execute("INSERT INTO analysis_control(id, paused) VALUES (true, true)")
        conn.commit()
    finally:
        conn.close()

    seen: dict = {}
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    code = worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False,
                      idle_sec=0.05, stop_event=stop)

    assert code == 0
    assert seen == {}
    assert _fetch("SELECT status FROM analysis_jobs WHERE id = %s", (job["id"],))[0]["status"] == "pending"
    assert _fetch("SELECT count(*) AS n FROM analysis_devices WHERE status = 'busy'")[0]["n"] == 0


def test_halt_file_stops_claiming_even_without_the_api(wired):
    job = _enqueue()
    wired.mkdir(parents=True, exist_ok=True)
    (wired / "HALT").write_text("", encoding="utf-8")

    seen: dict = {}
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False,
               idle_sec=0.05, stop_event=stop)

    assert seen == {}
    assert _fetch("SELECT status FROM analysis_jobs WHERE id = %s", (job["id"],))[0]["status"] == "pending"


def test_blocked_install_closes_the_job_without_running_the_agent(wired, monkeypatch):
    job = _enqueue()
    monkeypatch.setattr(
        store,
        "install",
        lambda *args, **kwargs: store.InstallOutcome(status="blocked", blocked_reason="region_locked"),
    )

    seen: dict = {}
    code = worker.run("fake", agent=_agent(seen), max_jobs=1, install_signals=False)

    assert code == 0
    assert seen == {}
    row = _fetch("SELECT status, blocked_reason FROM analysis_jobs WHERE id = %s", (job["id"],))[0]
    assert (row["status"], row["blocked_reason"]) == ("blocked", "region_locked")


def test_two_slots_take_two_devices_at_once(wired, monkeypatch):
    """Второй слот: два устройства — две задачи одновременно, а не по очереди."""
    monkeypatch.setattr(settings, "analysis_devices", ["fake-1", "fake-2"])
    monkeypatch.setattr(settings, "analysis_max_parallel", 2)
    # Экраны привязаны к пакету, поэтому у каждой задачи свой каталог в каталоге сессии.
    monkeypatch.delenv("ANALYSIS_FAKE_DIR", raising=False)
    second = "com.example.sokoban"
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO games(package_name, name, url, file_size, rating_votes,
                   monthly_downloads, downloads_bucket, raw)
               VALUES (%(pkg)s, 'Сокобан', %(url)s, 6291456, 900, 4500, 100000,
                       '{"verCode": 142}'::jsonb)""",
            {"pkg": second, "url": f"https://www.rustore.ru/catalog/app/{second}"},
        )
        conn.commit()
    finally:
        conn.close()

    jobs = [_enqueue(), _enqueue(second)]
    fake_catalog.build_catalog(wired / str(jobs[0]["id"]) / "fake", CATALOG)
    fake_catalog.build_catalog(wired / str(jobs[1]["id"]) / "fake", _catalog_for(second, "Сокобан"))
    collected: dict = {}
    lock = threading.Lock()
    # Барьер: если задачи идут по очереди, второй агент не дойдёт до него и тест упадёт по таймауту.
    barrier = threading.Barrier(2, timeout=15)

    def agent(conn, job, driver):
        barrier.wait()
        seen: dict = {}
        _agent(seen, job["package_name"])(conn, job, driver)
        with lock:
            collected[job["id"]] = seen

    code = worker.run("fake", agent=agent, max_jobs=2, install_signals=False, idle_sec=0.05)

    assert code == 0
    rows = _fetch("SELECT id, status, device_serial FROM analysis_jobs ORDER BY id")
    assert [row["status"] for row in rows] == ["done", "done"]
    assert {row["device_serial"] for row in rows} == {"fake-1", "fake-2"}
    assert set(collected) == {job["id"] for job in jobs}
    assert {seen["ver_code"] for seen in collected.values()} == {142}


def test_worker_refuses_to_start_when_the_agent_tool_is_broken(monkeypatch):
    """Настоящий агент без работающего playctl: воркер не стартует и телефон не занимает."""
    monkeypatch.setattr(settings, "analysis_enabled", True)
    monkeypatch.setattr(runner, "PLAYCTL_ARGV", ("/nope/python", "-m", "rustore_catalog.playctl"))

    assert worker.run("fake", agent=None, install_signals=False) == 2


def test_brief_survives_the_real_shape_of_a_games_row(wired):
    """В живой строке `price` и `rating_avg` — `numeric`, `app_updated_at` — `timestamptz`.

    Снимок каталога уходит в бриф агента через `json.dumps`, и `Decimal` в нём
    ронял запуск до первого действия на телефоне: песочница сеяла эти колонки
    пустыми, поэтому дефект дошёл до первого реального разбора.
    """
    conn = db.connect()
    try:
        conn.execute(
            """UPDATE games SET price = 0, rating_avg = 4.92,
                      app_updated_at = '2026-11-30T10:00:00+03:00' WHERE package_name = %s""",
            (PACKAGE,),
        )
        conn.commit()
    finally:
        conn.close()

    conn = db.connect()
    try:
        snapshot = worker._catalog_snapshot(conn, PACKAGE)
        job = queue.enqueue(conn, PACKAGE, "scan", origin="cli")
        conn.commit()
    finally:
        conn.close()

    assert snapshot["rating_avg"] == 4.92 and not isinstance(snapshot["rating_avg"], Decimal)
    assert snapshot["price"] == 0 and not isinstance(snapshot["price"], Decimal)
    assert snapshot["app_updated_at"].startswith("2026-11-30")

    payload = json.loads(runner.build_brief(job, catalog=snapshot).split("\n", 1)[1])
    assert payload["catalog_snapshot"]["rating_avg"] == 4.92
    assert payload["catalog_snapshot"]["ver_code"] == "142"


# ---------- черновик кандидатов пересчитывает сам воркер ----------


def _draft_packages(conn):
    return {d["package_name"] for d in drafts.list_drafts(conn, limit=100)}


def test_worker_rebuilds_an_empty_draft_without_a_button(conn, add_game, monkeypatch):
    add_game("auto.candidate")
    monkeypatch.setattr(worker, "_drafts_checked_at", 0.0)

    worker._refresh_drafts(conn)

    assert _draft_packages(conn) == {"auto.candidate"}


def test_worker_keeps_a_fresh_draft_and_rebuilds_a_stale_one(conn, add_game, monkeypatch):
    add_game("first.candidate")
    monkeypatch.setattr(worker, "_drafts_checked_at", 0.0)
    worker._refresh_drafts(conn)

    add_game("second.candidate")
    monkeypatch.setattr(worker, "_drafts_checked_at", 0.0)
    worker._refresh_drafts(conn)
    assert _draft_packages(conn) == {"first.candidate"}

    conn.execute("UPDATE analysis_drafts SET computed_at = now() - interval '7 hours'")
    monkeypatch.setattr(worker, "_drafts_checked_at", 0.0)
    worker._refresh_drafts(conn)

    assert _draft_packages(conn) == {"first.candidate", "second.candidate"}


# ---------- таксономию выпускает воркер ----------


def test_worker_releases_a_slug_confirmed_by_two_games(conn, add_game):
    for package_name in ("first.game", "second.game"):
        add_game(package_name)
        job = queue.enqueue(conn, package_name, "scan", origin="cli")
        conn.execute(
            """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, unmapped_tags)
               VALUES (%(job)s, 1, %(pkg)s, 'scan', 'partial', ARRAY['shared_mechanic'])""",
            {"job": job["id"], "pkg": package_name},
        )

    worker._release_taxonomy(conn)

    assert conn.execute(
        "SELECT status FROM mechanic_tags WHERE id = 'shared_mechanic'"
    ).fetchone()["status"] == "approved"
    assert conn.execute(
        "SELECT count(*) AS n FROM taxonomy_releases WHERE 'shared_mechanic' = ANY(tag_ids)"
    ).fetchone()["n"] == 1


# ---------- глубокий разбор опирается на готовый scan ----------


def _finished_scan(conn, package_name: str) -> int:
    job = queue.enqueue(conn, package_name, "scan", origin="cli")
    queue.finish(conn, job["id"], "done")
    conn.execute(
        """INSERT INTO analysis_results (job_id, attempt, package_name, mode, status, core_loop)
           VALUES (%(job)s, 1, %(pkg)s, 'scan', 'ok', 'Игрок тапает по полю')""",
        {"job": job["id"], "pkg": package_name},
    )
    return job["id"]


def test_deep_dive_builds_on_a_finished_scan(conn, add_game):
    add_game("deep.game")
    scan_job = _finished_scan(conn, "deep.game")

    deep = queue.enqueue(conn, "deep.game", "deep_dive", origin="cli")
    scan = worker._scan_result(conn, deep)

    # Ждать нечего, поэтому зависимости нет, но опора на готовый разбор обязательна.
    assert deep["depends_on_job_id"] is None
    assert scan is not None
    assert scan["job_id"] == scan_job
    assert scan["core_loop"] == "Игрок тапает по полю"


def test_scan_does_not_inherit_a_previous_scan(conn, add_game):
    add_game("scan.game")
    _finished_scan(conn, "scan.game")

    job = queue.enqueue(conn, "scan.game", "scan", origin="cli")

    assert worker._scan_result(conn, job) is None
