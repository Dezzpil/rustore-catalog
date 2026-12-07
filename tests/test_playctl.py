"""Канал агента: бюджет, отказы и запись результата.

Проверяется на настоящей схеме в песочнице и на фейковом драйвере: ни adb, ни
`qodercli` не вызываются, живая схема `public` не затрагивается.
"""

import copy
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from rustore_catalog import playctl
from rustore_catalog.analysis import budget, queue, results
from rustore_catalog.config import settings
from rustore_catalog.device.fake import FakeDriver
from tests import fake_catalog, sandbox

SCHEMA = "playctl_probe"
GAME = sandbox.PACKAGE

GAME_SCREEN = fake_catalog.hierarchy(
    fake_catalog.node("Тетрис", bounds="[0,0][1080,200]"),
    fake_catalog.node("Играть", resource_id="id/btn_play", cls="android.widget.Button",
                      clickable=True, bounds="[240,1200][840,1360]"),
    fake_catalog.node("Счёт: 0", bounds="[0,300][1080,400]"),
)

# Игра рисует весь интерфейс в WebView: дамп отдаёт один узел, а надписи — его дети.
GAME_WEBVIEW_SCREEN = (
    "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
    '<hierarchy rotation="0">'
    '<node index="0" text="" class="android.webkit.WebView" package="com.example.tetris"'
    ' clickable="false" bounds="[0,0][1080,2400]">'
    '<node index="0" text="Слово дня" class="android.view.View" package="com.example.tetris"'
    ' clickable="true" bounds="[240,1200][840,1360]" />'
    '<node index="1" text="Практика" class="android.view.View" package="com.example.tetris"'
    ' clickable="true" bounds="[240,1400][840,1560]" />'
    "</node></hierarchy>"
)

PASSWORD_SCREEN = fake_catalog.hierarchy(
    fake_catalog.node("Вход", bounds="[0,0][1080,200]"),
    fake_catalog.node("", desc="Пароль", cls="android.widget.EditText", password=True, focused=True,
                      bounds="[48,430][1032,550]"),
)

SETTINGS_SCREEN = fake_catalog.hierarchy(
    fake_catalog.node("Настройки", package="com.android.settings", bounds="[0,0][1080,200]"),
)

GMS_SCREEN = fake_catalog.hierarchy(
    fake_catalog.node("Сервисы Google", package="com.google.android.gms", bounds="[0,0][1080,200]"),
)

STORE_SCREEN = fake_catalog.hierarchy(
    fake_catalog.node("RuStore", package="ru.vk.store", bounds="[0,0][1080,200]"),
    fake_catalog.node("Скачать", package="ru.vk.store", cls="android.widget.Button",
                      clickable=True, bounds="[240,1200][840,1360]"),
)

LAUNCHER_SCREEN = fake_catalog.hierarchy(
    fake_catalog.node("Домой", package="com.sec.android.app.launcher", bounds="[0,0][1080,200]"),
)

# Личные данные на экране самой игры: кадр подавляется, а сеанс продолжается.
PII_SCREEN = fake_catalog.hierarchy(
    fake_catalog.node("Вход в игру", bounds="[0,0][1080,200]"),
    fake_catalog.node("+7 (999) 123-45-67", bounds="[48,240][600,312]"),
    fake_catalog.node("ivan.petrov@example.com", bounds="[48,330][800,402]"),
)

SCAN = {
    "run": {"status": "ok", "game_version": "1.4.2", "ver_code": 142, "duration_sec": 120, "actions_used": 2},
    "catalog_ref": {"package_name": GAME},
    "mechanics": {
        "core_loop": "Перекладывает фигуры в стакан, пока не соберёт полные ряды",
        "primary_mechanic": "falling_blocks",
        "rules": [{"status": "observed", "value": "ряд исчезает", "evidence_id": "F-001"}],
        "controls": {"status": "observed", "value": "тап", "evidence_id": "F-002"},
    },
    "coverage": {"coverage_percent": 50},
    "evidence": [{"evidence_id": "F-001"}, {"evidence_id": "F-002"}],
}


@pytest.fixture
def conn():
    if not sandbox.db_available():
        pytest.skip("no database reachable")
    with sandbox.sandbox_conn(SCHEMA) as connection:
        yield connection


@pytest.fixture
def session(tmp_path, monkeypatch):
    """Каталог сессии и настройки, указывающие на временный каталог."""
    monkeypatch.setattr(settings, "analysis_session_dir", str(tmp_path / "var"))
    monkeypatch.setattr(settings, "analysis_device_driver", "fake")
    return tmp_path / "var"


def test_session_root_is_private(session):
    """Кадры с личного телефона: корень сессий закрыт 0700, а не по umask."""
    path = playctl._ensure_dir(Path(settings.analysis_session_dir) / "7" / "evidence")

    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert stat.S_IMODE(Path(settings.analysis_session_dir).stat().st_mode) == 0o700


def _driver(tmp_path, *screens, job_id=None, device=None) -> FakeDriver:
    catalog = fake_catalog.build_catalog(tmp_path / "catalog", list(screens), device=device)
    # Журнал argv кладём туда же, куда его кладёт настоящий драйвер: аудит его ищет там
    log_path = None
    if job_id is not None:
        log_path = Path(settings.analysis_session_dir) / str(job_id) / "adb.log"
    return FakeDriver("fake-1", GAME, catalog_dir=catalog, log_path=log_path)


def _job(conn, *, time_budget=300, action_budget=60, **extra):
    job = sandbox.new_job(conn, **extra)
    budget.start_budget(conn, job["id"], time_budget, action_budget)
    return job["id"]


def _run(conn, driver, job_id, argv):
    return playctl.call(argv, conn=conn, driver=driver, job_id=job_id)


def _actions_used(conn, job_id) -> int:
    return conn.execute("SELECT actions_used FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()["actions_used"]


# ---------- состояние и бюджет ----------


def test_state_reports_screen_budget_and_pinned_taxonomy(conn, session, tmp_path):
    job_id = _job(conn, time_budget=300, action_budget=60, taxonomy_version="2026.12")
    conn.execute("INSERT INTO mechanic_tags(id, name, status) VALUES ('falling_blocks','Падающие блоки','approved')")
    results.ensure_release(conn, "2026.12")
    # Тег вне закреплённого релиза в словарь не попадает
    conn.execute("INSERT INTO mechanic_tags(id, name, status) VALUES ('match3','Три в ряд','approved')")
    conn.commit()
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["state"])

    assert code == 0
    assert out["foreground_pkg"] == GAME
    assert out["screen"]["texts"][0] == "Тетрис"
    assert out["budget"]["actions_left"] == 60
    assert 0 < out["budget"]["seconds_left"] <= 300
    assert out["taxonomy"]["version"] == "2026.12"
    assert [tag["id"] for tag in out["taxonomy"]["tags"]] == ["falling_blocks"]


def test_tap_spends_budget_and_returns_evidence(conn, session, tmp_path):
    job_id = _job(conn, action_budget=60)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280", "--label", "старт"])

    assert code == 0
    assert out["evidence_id"] == "F-001"
    assert out["budget"]["actions_left"] == 59
    assert _actions_used(conn, job_id) == 1
    frame = session / str(job_id) / "evidence" / "F-001.png"
    dump = session / str(job_id) / "evidence" / "F-001.xml"
    assert frame.is_file() and frame.stat().st_size > 0
    assert dump.is_file() and "Играть" in dump.read_text(encoding="utf-8")
    manifest = json.loads((session / str(job_id) / "captured.json").read_text(encoding="utf-8"))
    assert manifest["items"]["F-001"]["path"] == f"{job_id}/evidence/F-001.png"
    assert manifest["items"]["F-001"]["caption"] == "старт"


def test_second_tap_gets_the_next_evidence_id(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    _, first = _run(conn, driver, job_id, ["tap", "540", "1280"])
    _, second = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert (first["evidence_id"], second["evidence_id"]) == ("F-001", "F-002")
    assert _actions_used(conn, job_id) == 2


def test_exhausted_action_budget_is_exit_3_with_directive(conn, session, tmp_path):
    job_id = _job(conn, action_budget=1)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    assert _run(conn, driver, job_id, ["tap", "540", "1280"])[0] == 0

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 3
    assert out["error"] == "budget_exhausted:actions"
    assert "playctl done" in out["directive"]
    assert _actions_used(conn, job_id) == 1


def test_exhausted_time_budget_is_exit_3(conn, session, tmp_path):
    job_id = _job(conn, time_budget=60, action_budget=100)
    conn.execute(
        "UPDATE analysis_jobs SET budget_started_at = clock_timestamp() - interval '10 minutes' WHERE id = %s",
        (job_id,),
    )
    conn.commit()
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 3
    assert out["error"] == "budget_exhausted:time"


def test_dump_is_read_only_and_still_beats_the_heart(conn, session, tmp_path):
    job_id = _job(conn)
    conn.execute(
        "UPDATE analysis_jobs SET heartbeat_at = clock_timestamp() - interval '1 hour' WHERE id = %s",
        (job_id,),
    )
    conn.commit()
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["dump"])

    assert code == 0
    assert _actions_used(conn, job_id) == 0
    assert "Играть" in out["texts"]
    assert out["clickable"][0]["resource_id"] == "id/btn_play"
    age = conn.execute(
        "SELECT EXTRACT(EPOCH FROM (clock_timestamp() - heartbeat_at)) AS age FROM analysis_jobs WHERE id=%s",
        (job_id,),
    ).fetchone()["age"]
    assert age < 5


def test_dump_grep_filters_texts(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    _, out = _run(conn, driver, job_id, ["dump", "--grep", "счёт"])

    assert out["texts"] == ["Счёт: 0"]
    assert out["clickable"] == []


# ---------- отказы ----------


def test_tap_on_commercial_node_is_refused_without_spending_budget(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "fixture": "store_ad_webview.xml", "advance_on": []})

    code, out = _run(conn, driver, job_id, ["tap", "540", "1800"])

    assert code == 3
    assert out["error"] == "commercial_node"
    assert "валюта" in out["detail"]
    assert _actions_used(conn, job_id) == 0
    assert not (session / str(job_id) / "evidence").exists()


def test_tap_inside_ad_container_is_refused_by_ancestor(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "fixture": "store_ad_webview.xml", "advance_on": []})

    # Точка внутри контейнера рекламы, но вне кнопки «Подписаться»
    code, out = _run(conn, driver, job_id, ["tap", "10", "2250"])

    assert code == 3
    assert out["error"] == "commercial_node"
    assert "NativeAd" in out["detail"]


def test_drag_started_on_the_ad_is_refused(conn, session, tmp_path):
    """Жест, начатый на рекламе, уводил игру в магазин и обрывал сеанс."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "fixture": "store_ad_webview.xml", "advance_on": []})

    code, out = _run(conn, driver, job_id, ["drag", "10", "2250", "540", "1280"])

    assert code == 3
    assert out["error"] == "commercial_node"
    assert "NativeAd" in out["detail"]
    assert _actions_used(conn, job_id) == 0


def test_ordinary_button_next_to_the_ad_is_allowed(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "fixture": "store_ad_webview.xml", "advance_on": []})

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 0
    assert out["evidence_id"] == "F-001"


def test_blank_tap_inside_a_payment_page_is_refused(conn, session, tmp_path):
    """Под пальцем пустое место, но страница оплаты чужая: отказ до бюджета."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "fixture": "store_ad_webview.xml", "advance_on": []})

    code, out = _run(conn, driver, job_id, ["tap", "540", "1650"])

    assert code == 3
    assert out["error"] == "commercial_node"
    assert "оплат" in out["detail"]
    assert _actions_used(conn, job_id) == 0


def test_tap_inside_the_game_webview_is_allowed(conn, session, tmp_path):
    """Игра рисует интерфейс в WebView: её кнопки трогать можно (прогон №10)."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_WEBVIEW_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 0
    assert out["evidence_id"] == "F-001"


def test_dump_names_the_regions_that_must_not_be_touched(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "fixture": "store_ad_webview.xml", "advance_on": []})

    code, out = _run(conn, driver, job_id, ["dump"])

    assert code == 0
    assert out["blocked"]
    assert all("reason" in region and len(region["bounds"]) == 4 for region in out["blocked"])


def test_tap_outside_the_current_screen_is_refused_without_spending_budget(conn, session, tmp_path):
    # Игра довернула экран в 2400×1080: тап по портретным координатам adb не отклоняет, а теряет.
    job_id = _job(conn)
    landscape = {**fake_catalog.DEFAULT_DEVICE, "width": 2400, "height": 1080}
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, device=landscape)

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 3
    assert out["error"] == "out_of_screen"
    assert "2400×1080" in out["detail"]
    assert "screen.width" in out["directive"]
    assert _actions_used(conn, job_id) == 0
    assert not (session / str(job_id) / "evidence").exists()


def test_swipe_outside_the_current_screen_is_refused_too(conn, session, tmp_path):
    job_id = _job(conn)
    landscape = {**fake_catalog.DEFAULT_DEVICE, "width": 2400, "height": 1080}
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, device=landscape)

    # Начало внутри, конец за нижним краем — жест всё равно теряется целиком.
    code, out = _run(conn, driver, job_id, ["swipe", "1200", "540", "1200", "2000", "--ms", "600"])

    assert code == 3
    assert out["error"] == "out_of_screen"
    assert _actions_used(conn, job_id) == 0


def test_landscape_tap_inside_the_rotated_screen_is_allowed(conn, session, tmp_path):
    job_id = _job(conn)
    landscape = {**fake_catalog.DEFAULT_DEVICE, "width": 2400, "height": 1080}
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, device=landscape)

    code, out = _run(conn, driver, job_id, ["tap", "1900", "540"])

    assert code == 0
    assert out["evidence_id"] == "F-001"


def test_text_is_refused_in_the_store_when_the_guard_list_is_narrowed(conn, session, tmp_path, monkeypatch):
    """Второй слой: даже если владелец убрал стор из списка «стоп-экранов», ввод туда закрыт."""
    monkeypatch.setattr(settings, "analysis_off_limits_packages", ["com.android.vending"])
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "fixture": "store_install_page.xml", "advance_on": []})

    code, out = _run(conn, driver, job_id, ["text", "любой"])

    assert code == 3
    assert out["error"] == "text_in_store"
    assert _actions_used(conn, job_id) == 0


def test_text_is_refused_on_a_password_field(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": PASSWORD_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["text", "любой"])

    assert code == 3
    assert out["error"] == "text_password"
    assert "Пароль" in out["detail"]
    assert _actions_used(conn, job_id) == 0


def test_text_is_allowed_on_an_ordinary_field(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["text", "Иван"])

    assert code == 0
    assert _actions_used(conn, job_id) == 1
    assert out["evidence_id"] == "F-001"


def test_open_url_is_always_refused(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["open", "https://example.com/pay"])

    assert code == 3
    assert out["error"] == "open_url"
    assert _actions_used(conn, job_id) == 0


def test_frame_is_not_taken_while_settings_are_in_foreground(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": SETTINGS_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["shot", "--label", "меню"])

    assert code == 3
    assert out["error"] == "frame_blocked:com.android.settings"
    assert not (session / str(job_id) / "evidence").exists()


def _adb_argv(session, job_id) -> list[list[str]]:
    path = session / str(job_id) / "adb.log"
    return [json.loads(line)["argv"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_tap_into_settings_is_refused_before_the_gesture_reaches_the_device(conn, session, tmp_path):
    """Чужое окно владельца: отказ до бюджета и до `input tap` — вслепую тыкать в настройки нельзя."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": SETTINGS_SCREEN, "advance_on": []}, job_id=job_id)

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 3
    assert out["error"] == "frame_blocked:com.android.settings"
    assert _actions_used(conn, job_id) == 0
    assert not (session / str(job_id) / "evidence").exists()
    assert not [argv for argv in _adb_argv(session, job_id) if "input" in argv]


def test_swipe_on_google_services_is_refused_too(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GMS_SCREEN, "advance_on": []}, job_id=job_id)

    code, out = _run(conn, driver, job_id, ["swipe", "540", "1600", "540", "800", "--ms", "300"])

    assert code == 3
    assert out["error"] == "frame_blocked:com.google.android.gms"
    assert _actions_used(conn, job_id) == 0
    assert not [argv for argv in _adb_argv(session, job_id) if "input" in argv]


def test_text_into_a_foreign_window_is_refused(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": SETTINGS_SCREEN, "advance_on": []}, job_id=job_id)

    code, out = _run(conn, driver, job_id, ["text", "12345"])

    assert code == 3
    assert out["error"] == "frame_blocked:com.android.settings"
    assert _actions_used(conn, job_id) == 0


def test_back_still_delivers_the_key_to_leave_a_foreign_window(conn, session, tmp_path):
    """`back` — выход из чужого окна: клавиша доставляется, кадр не снимается."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": SETTINGS_SCREEN, "advance_on": []}, job_id=job_id)

    code, out = _run(conn, driver, job_id, ["back"])

    assert code == 3
    assert out["error"] == "frame_blocked:com.android.settings"
    assert any("keyevent" in argv for argv in _adb_argv(session, job_id))


# ---------- личные данные ----------


def test_pii_screen_suppresses_the_frame_without_writing_a_file(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": PII_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["shot", "--label", "профиль"])

    assert code == 0
    assert out["evidence_id"] == "F-001"
    assert out["suppressed"] is True
    assert out["suppress_reason"]
    assert not (session / str(job_id) / "evidence").exists()
    manifest = json.loads((session / str(job_id) / "captured.json").read_text(encoding="utf-8"))
    item = manifest["items"]["F-001"]
    assert item["suppressed"] is True
    assert item["path"] is None
    assert item["dump_path"] is None


def test_suppressed_frame_still_reaches_the_database(conn, session, tmp_path):
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": PII_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["shot", "--label", "профиль"])
    payload = json.loads(json.dumps(SCAN))
    payload["mechanics"]["rules"][0]["evidence_id"] = "F-001"
    payload["mechanics"]["controls"] = {"status": "unknown"}
    payload["evidence"] = [{"evidence_id": "F-001"}]

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(payload, ensure_ascii=False)])

    assert code == 0
    row = conn.execute(
        "SELECT path, suppressed, suppress_reason FROM analysis_evidence WHERE result_id = %s",
        (out["result_id"],),
    ).fetchone()
    assert row["path"] is None
    assert row["suppressed"] is True


# ---------- стоп-экран: магазин, браузер, чужое приложение ----------


def _job_state(conn, job_id) -> tuple[str, str | None]:
    row = conn.execute("SELECT status, error FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()
    return row["status"], row["error"]


def _defer_state(conn, job_id):
    row = conn.execute(
        "SELECT status, error, blocked_reason, earliest_at FROM analysis_jobs WHERE id=%s", (job_id,)
    ).fetchone()
    return row


def test_state_on_a_store_screen_blocks_the_session_and_defers_the_job(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["state"])

    assert code == 3
    assert out["error"] == "left_the_game"
    assert "ru.vk.store" in out["detail"]
    assert "ничего не нажимай" in out["directive"]
    row = _defer_state(conn, job_id)
    # Магазин убрали с экрана через минуту: кнопка «повторить» не должна быть работой владельца.
    assert row["status"] == "pending"
    assert row["blocked_reason"] is None
    assert "ru.vk.store" in row["error"]
    assert row["earliest_at"] is not None


def test_tap_on_a_store_screen_spends_nothing_and_writes_no_frame(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 3
    assert out["error"] == "left_the_game"
    assert _actions_used(conn, job_id) == 0
    assert not (session / str(job_id) / "evidence").exists()


def test_dump_on_a_store_screen_defers_the_job_too(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["dump"])

    assert code == 3
    assert out["error"] == "left_the_game"
    assert _job_state(conn, job_id)[0] == "pending"


def test_store_opened_by_the_game_itself_aborts_after_the_tap(conn, session, tmp_path):
    """Игра ушла в стор из рекламного креатива: жест уже сделан, но сеанс закрыт."""
    job_id = _job(conn)
    driver = _driver(
        tmp_path,
        {"id": "001", "xml": GAME_SCREEN, "advance_on": ["tap"], "next": "002"},
        {"id": "002", "xml": STORE_SCREEN, "advance_on": []},
        job_id=job_id,
    )

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 3
    assert out["error"] == "left_the_game"
    assert _job_state(conn, job_id)[0] == "pending"
    # тап реально ушёл на устройство — в этом смысл теста, а не в списанном действии:
    # отложенный повтор стартует с чистым бюджетом
    assert ["input", "tap", "540", "1280"] in [call[-4:] for call in _adb_argv(session, job_id)]
    assert _actions_used(conn, job_id) == 0
    # кадр чужой страницы с ценами на диск не попадает
    assert not (session / str(job_id) / "evidence").exists()


def test_store_screen_stays_blocked_once_attempts_run_out(conn, session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "analysis_max_attempts", 1)
    job_id = _job(conn)
    # `claim()` поднял попытки до лимита: новая не откладывается, а остаётся на человеке
    conn.execute("UPDATE analysis_jobs SET attempts = 1 WHERE id = %s", (job_id,))
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["state"])

    assert code == 3
    assert _job_state(conn, job_id)[0] == "blocked"


def test_no_command_works_after_the_stop_screen(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["state"])

    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert code == 3
    assert out["error"] == "budget_exhausted:not_running"
    assert _actions_used(conn, job_id) == 0


def test_launcher_is_not_a_stop_screen(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": LAUNCHER_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["state"])

    assert code == 0
    assert out["foreground_pkg"] == "com.sec.android.app.launcher"
    assert _job_state(conn, job_id)[0] == "running"


# ---------- зрительный канал ----------


def test_look_writes_the_frame_out_as_text_without_spending_actions(conn, session, tmp_path, monkeypatch):
    job_id = _job(conn, action_budget=60)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    monkeypatch.setattr(
        playctl.vision,
        "describe",
        lambda png, **kw: playctl.vision.VisionAnswer("ИГРАТЬ\nМАГАЗИН", "test-vision", 12, None),
    )
    assert _run(conn, driver, job_id, ["shot", "--label", "старт"])[0] == 0

    code, out = _run(conn, driver, job_id, ["look"])

    assert code == 0
    assert out["evidence_id"] == "F-001"
    assert out["screen_text"] == "ИГРАТЬ\nМАГАЗИН"
    assert out["vision_error"] is None
    assert _actions_used(conn, job_id) == 0


def test_look_names_the_frame_it_read(conn, session, tmp_path, monkeypatch):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    answers = []

    def fake_describe(png, **kw):
        answers.append(kw.get("prompt", ""))
        return playctl.vision.VisionAnswer(f"кадр {len(answers)}", "test-vision", 5, None)

    monkeypatch.setattr(playctl.vision, "describe", fake_describe)
    _run(conn, driver, job_id, ["shot"])
    _run(conn, driver, job_id, ["tap", "540", "1280"])

    assert _run(conn, driver, job_id, ["look", "F-001"])[1]["screen_text"] == "кадр 1"
    assert _run(conn, driver, job_id, ["look"])[1]["evidence_id"] == "F-002"


def test_look_without_a_frame_is_refused(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["look"])

    assert code == 3
    assert out["error"] == "no_frames"
    assert "playctl shot" in out["directive"]


def test_suppressed_frame_is_not_read_out(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": PII_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["shot", "--label", "профиль"])

    code, out = _run(conn, driver, job_id, ["look", "F-001"])

    assert code == 3
    assert out["error"] == "frame_suppressed"


def test_look_degrades_to_null_when_the_model_is_down(conn, session, tmp_path, monkeypatch):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    monkeypatch.setattr(
        playctl.vision,
        "describe",
        lambda png, **kw: playctl.vision.VisionAnswer(None, "test-vision", 30, "vision_unavailable: отказ"),
    )
    _run(conn, driver, job_id, ["shot"])

    code, out = _run(conn, driver, job_id, ["look"])

    assert code == 0
    assert out["screen_text"] is None
    assert out["vision_error"].startswith("vision_unavailable:")


def _ocr_result(*words):
    return playctl.ocr.OcrResult(words=words, error=None, width=2400, height=1080)


def test_look_returns_label_coordinates(conn, session, tmp_path, monkeypatch):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    monkeypatch.setattr(
        playctl.vision,
        "describe",
        lambda png, **kw: playctl.vision.VisionAnswer("ЛАДНО", "test-vision", 12, None),
    )
    monkeypatch.setattr(
        playctl.ocr,
        "read",
        lambda png: _ocr_result(playctl.ocr.Word("ЛАДНО", 1320, 500, 348, 60, 96.0)),
    )
    _run(conn, driver, job_id, ["shot"])

    code, out = _run(conn, driver, job_id, ["look"])

    assert code == 0
    assert out["frame_size"] == {"width": 2400, "height": 1080}
    assert out["ocr_error"] is None
    assert out["elements"] == [
        {
            "text": "ЛАДНО",
            "x": 1320,
            "y": 500,
            "w": 348,
            "h": 60,
            "center": {"x": 1494, "y": 530},
            "conf": 96.0,
        }
    ]


def test_find_returns_the_centre_of_the_label_without_spending_actions(conn, session, tmp_path, monkeypatch):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    monkeypatch.setattr(
        playctl.ocr,
        "read",
        lambda png: _ocr_result(
            playctl.ocr.Word("ЛАДНО", 1320, 500, 348, 60, 96.0),
            playctl.ocr.Word("МАГАЗИН", 100, 800, 300, 60, 99.0),
        ),
    )
    _run(conn, driver, job_id, ["shot"])

    code, out = _run(conn, driver, job_id, ["find", "ЛАДНО"])

    assert code == 0
    assert out["evidence_id"] == "F-001"
    assert out["query"] == "ЛАДНО"
    assert out["words_total"] == 2
    assert out["matches"][0]["center"] == {"x": 1494, "y": 530}
    assert _actions_used(conn, job_id) == 0


def test_find_without_a_frame_is_refused(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["find", "ЛАДНО"])

    assert code == 3
    assert out["error"] == "no_frames"
    assert "playctl shot" in out["directive"]


def test_find_does_not_read_a_suppressed_or_unknown_frame(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": PII_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["shot", "--label", "профиль"])

    assert _run(conn, driver, job_id, ["find", "ЛАДНО", "F-001"])[1]["error"] == "frame_suppressed"
    assert _run(conn, driver, job_id, ["find", "ЛАДНО", "F-404"])[1]["error"] == "unknown_frame"
    # без имени кадра подавленный кадр не берётся вовсе
    assert _run(conn, driver, job_id, ["find", "ЛАДНО"])[1]["error"] == "no_frames"


def test_action_reports_how_much_the_screen_changed(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    _, first = _run(conn, driver, job_id, ["shot"])
    _, second = _run(conn, driver, job_id, ["tap", "540", "1280"])

    # Первый кадр сравнивать не с чем, фейковый драйвер отдаёт один и тот же PNG.
    assert first["changed_pct"] is None
    assert second["changed_pct"] == 0.0


# ---------- результат ----------


def test_done_writes_result_and_evidence(conn, session, tmp_path):
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["shot", "--label", "основное действие"])
    _run(conn, driver, job_id, ["tap", "540", "1280", "--label", "результат"])

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(SCAN, ensure_ascii=False)])

    assert code == 0
    result = conn.execute("SELECT * FROM analysis_results WHERE id = %s", (out["result_id"],)).fetchone()
    assert result["job_id"] == job_id
    assert result["status"] == "ok"
    assert result["core_loop"].startswith("Перекладывает")
    assert result["unmapped_tags"] == ["falling_blocks"]
    evidence = conn.execute(
        "SELECT evidence_id, path, caption, claim_count FROM analysis_evidence WHERE result_id=%s ORDER BY evidence_id",
        (out["result_id"],),
    ).fetchall()
    assert [row["evidence_id"] for row in evidence] == ["F-001", "F-002"]
    assert evidence[0]["path"] == f"{job_id}/evidence/F-001.png"
    assert evidence[0]["caption"] == "основное действие"
    assert (session / evidence[0]["path"]).is_file()
    assert (session / evidence[1]["path"]).is_file()
    assert conn.execute("SELECT status FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()["status"] == "done"


def test_done_with_a_lost_device_returns_the_job_to_the_queue(conn, session, tmp_path):
    """Обрыв USB посреди сеанса — не успех разбора.

    Результат сохраняется (кадры запуска есть), а задача идёт обратно в очередь с
    паузой: кабель вернут через пять минут, и кнопка для этого не нужна.
    """
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["shot", "--label", "запуск"])
    raw = copy.deepcopy(SCAN)
    raw["run"]["status"] = "partial"
    raw["run"]["blocker"] = {"type": "device_disconnected", "detail": "adb: device not found"}

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(raw, ensure_ascii=False)])

    assert code == 0
    assert out["status"] == "pending"
    job = conn.execute(
        "SELECT status, blocked_reason, error, earliest_at, actions_used FROM analysis_jobs WHERE id=%s",
        (job_id,),
    ).fetchone()
    assert job["status"] == "pending"
    # причина сеанса — в свободном `error`: `blocked_reason` занял перечень установки
    assert job["blocked_reason"] is None
    assert "device_disconnected" in job["error"]
    assert job["earliest_at"] is not None
    assert job["actions_used"] == 0  # повтор стартует с чистым бюджетом
    assert conn.execute("SELECT count(*) AS n FROM analysis_results WHERE job_id=%s", (job_id,)).fetchone()["n"] == 1


def test_done_keeps_an_unlisted_blocker_visible_but_not_a_block(conn, session, tmp_path):
    """Причины вне перечня не ломают закрытие задачи: остаётся `done`, причина в `raw`."""
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["shot", "--label", "запуск"])
    raw = copy.deepcopy(SCAN)
    raw["run"]["blocked_reason"] = "screen_unreadable"

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(raw, ensure_ascii=False)])

    assert code == 0
    assert out["status"] == "done"
    job = conn.execute("SELECT status, blocked_reason FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()
    assert (job["status"], job["blocked_reason"]) == ("done", None)
    row = conn.execute("SELECT raw FROM analysis_results WHERE id=%s", (out["result_id"],)).fetchone()
    assert row["raw"]["run"]["blocked_reason"] == "screen_unreadable"


def test_done_downgrades_observation_without_a_frame(conn, session, tmp_path):
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["shot", "--label", "только один кадр"])

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(SCAN, ensure_ascii=False)])

    assert code == 0
    assert any("F-002" in warning for warning in out["warnings"])
    row = conn.execute("SELECT raw, warnings FROM analysis_results WHERE id=%s", (out["result_id"],)).fetchone()
    assert row["raw"]["mechanics"]["controls"]["status"] == "unknown"
    stored = conn.execute(
        "SELECT evidence_id FROM analysis_evidence WHERE result_id=%s", (out["result_id"],)
    ).fetchall()
    assert [r["evidence_id"] for r in stored] == ["F-001"]


def test_done_rejects_payload_that_fails_the_schema(conn, session, tmp_path):
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})
    broken = json.loads(json.dumps(SCAN))
    broken["mechanics"]["core_loop"] = ""

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(broken, ensure_ascii=False)])

    assert code == 1
    assert "схему" in out["error"]
    assert conn.execute("SELECT status FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()["status"] == "running"


def test_done_after_the_store_guard_keeps_the_result(conn, session, tmp_path):
    """Магазин уехал на экран: разбор, который агент успел собрать, не пропадает.

    Сторож закрывает сеанс и возвращает задачу в очередь, а ответ агента приходит
    после: без этого разбор снимался с рук игр и уходил в пустоту.
    """
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(
        tmp_path,
        {"id": "001", "xml": GAME_SCREEN, "advance_on": ["tap"], "next": "002"},
        {"id": "002", "xml": STORE_SCREEN, "advance_on": []},
        job_id=job_id,
    )
    _run(conn, driver, job_id, ["shot", "--label", "игра"])
    code, out = _run(conn, driver, job_id, ["tap", "540", "1280"])
    assert code == 3 and out["error"] == "left_the_game"

    raw = copy.deepcopy(SCAN)
    raw["run"]["status"] = "partial"
    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(raw, ensure_ascii=False)])

    assert code == 0
    assert out["status"] == "pending"
    row = conn.execute("SELECT status, error FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()
    assert row["status"] == "pending"  # повтор остался в силе
    result = conn.execute("SELECT * FROM analysis_results WHERE job_id=%s", (job_id,)).fetchone()
    assert result["status"] == "partial"
    assert result["core_loop"].startswith("Перекладывает")
    assert conn.execute("SELECT count(*) AS n FROM analysis_evidence WHERE result_id=%s",
                        (result["id"],)).fetchone()["n"] == 1


def test_done_after_the_store_guard_closes_a_full_result(conn, session, tmp_path):
    """Агент успел закрыть разбор как полный — задача закрывается, повтор не нужен."""
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})
    code, out = _run(conn, driver, job_id, ["state"])
    assert code == 3 and out["error"] == "left_the_game"

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(SCAN, ensure_ascii=False)])

    assert code == 0
    assert out["status"] == "done"
    row = conn.execute("SELECT status FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()
    assert row["status"] == "done"
    assert conn.execute("SELECT status FROM analysis_results WHERE job_id=%s", (job_id,)).fetchone()["status"] == "ok"


def test_done_after_the_store_guard_is_accepted_once(conn, session, tmp_path):
    """Второй `done` того же сеанса результат не дублирует."""
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["state"])
    raw = copy.deepcopy(SCAN)
    raw["run"]["status"] = "partial"
    _run(conn, driver, job_id, ["done", "--json", json.dumps(raw, ensure_ascii=False)])

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(raw, ensure_ascii=False)])

    assert code == 1
    assert "уже сохранён" in out["error"]
    assert conn.execute("SELECT count(*) AS n FROM analysis_results WHERE job_id=%s", (job_id,)).fetchone()["n"] == 1


def test_abort_after_the_store_guard_keeps_the_retry(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": STORE_SCREEN, "advance_on": []})
    _run(conn, driver, job_id, ["state"])

    code, out = _run(conn, driver, job_id, ["abort", "--reason", "игра ушла в магазин"])

    assert code == 0
    assert out["status"] == "pending"
    row = conn.execute("SELECT status, error FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()
    assert row["status"] == "pending"
    assert "магазин" in row["error"]


def test_done_on_a_cancelled_job_is_refused(conn, session, tmp_path):
    """Отмена человека — не оборванный сеанс: её не переигрывает сторож."""
    job_id = _job(conn, taxonomy_version="2026.12")
    results.ensure_release(conn, "2026.12")
    conn.execute(
        "UPDATE analysis_jobs SET status = 'cancelled', error = %s WHERE id = %s",
        (f"{playctl.GUARD_ABORT_MARK} ru.vk.store", job_id),
    )
    conn.commit()
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(SCAN, ensure_ascii=False)])

    assert code == 3
    assert out["error"] == "budget_exhausted:not_running"
    assert conn.execute("SELECT count(*) AS n FROM analysis_results WHERE job_id=%s", (job_id,)).fetchone()["n"] == 0


def test_abort_with_a_known_reason_blocks_the_job(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["abort", "--reason", "forced_login"])

    assert code == 0
    assert out["status"] == "blocked"
    row = conn.execute("SELECT status, blocked_reason FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()
    assert (row["status"], row["blocked_reason"]) == ("blocked", "forced_login")


def test_abort_with_an_unknown_reason_fails_the_job(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, job_id, ["abort", "--reason", "агент застрял на обучении"])

    assert code == 0
    assert out["status"] == "failed"
    row = conn.execute("SELECT status, error FROM analysis_jobs WHERE id=%s", (job_id,)).fetchone()
    assert row["status"] == "failed"
    assert "обучении" in row["error"]


# ---------- окружение и отмена ----------


def test_cancelled_job_refuses_every_command(conn, session, tmp_path):
    job_id = _job(conn)
    conn.execute("UPDATE analysis_jobs SET status = 'cancelled' WHERE id = %s", (job_id,))
    conn.commit()
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    for argv in (["state"], ["dump"], ["shot"], ["tap", "540", "1280"]):
        code, out = _run(conn, driver, job_id, argv)
        assert code == 3
        assert out["error"] == "budget_exhausted:not_running"


def test_missing_job_is_exit_3(conn, session, tmp_path):
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = _run(conn, driver, 999999, ["state"])

    assert code == 3
    assert out["error"] == "budget_exhausted:missing"


def test_job_id_comes_only_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("PLAYCTL_JOB_ID", raising=False)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []})

    code, out = playctl.call(["state"], conn=None, driver=driver)

    assert code == 2
    assert "PLAYCTL_JOB_ID" in out["error"]


def test_module_entry_point_without_job_id_exits_with_usage(monkeypatch):
    monkeypatch.delenv("PLAYCTL_JOB_ID", raising=False)
    proc = subprocess.run(
        [sys.executable, "-m", "rustore_catalog.playctl", "state"],
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert proc.returncode == 2
    assert "PLAYCTL_JOB_ID" in proc.stdout


# ---------- перезапуск и сеть ----------


def test_restart_spends_an_action_and_writes_the_process_kill(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)

    code, out = _run(conn, driver, job_id, ["restart"])

    assert code == 0
    assert out["package"] == GAME
    assert _actions_used(conn, job_id) == 1
    argv = [
        json.loads(line)["argv"]
        for line in (session / str(job_id) / "adb.log").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    tail = [call[-3:] for call in argv]
    assert ["am", "force-stop", GAME] in tail
    assert not any("pm" in call and "clear" in call for call in argv)


def test_net_off_journals_the_measured_state_and_spends_an_action(conn, session, tmp_path):
    from rustore_catalog.device import store

    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)

    code, out = _run(conn, driver, job_id, ["state"])
    assert code == 0
    assert out["network"] == {"wifi": True, "mobile_data": True, "active_network": "100"}

    code, out = _run(conn, driver, job_id, ["net", "off"])

    assert code == 0
    assert out["network"]["effective"] is True
    assert out["network"]["after"]["active_network"] is None
    assert "warning" not in out
    assert _actions_used(conn, job_id) == 1
    journal = store.network_journal(job_id)
    assert journal["restored_at"] is None
    assert journal["checks"][0]["off"] is True


def test_net_on_costs_nothing_and_marks_the_journal_restored(conn, session, tmp_path):
    from rustore_catalog.device import store

    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    _run(conn, driver, job_id, ["net", "off"])
    used = _actions_used(conn, job_id)

    code, out = _run(conn, driver, job_id, ["net", "on"])

    assert code == 0
    assert _actions_used(conn, job_id) == used
    assert store.network_journal(job_id)["restored_at"]
    assert driver.network_state()["active_network"] == "100"


def test_net_off_that_left_the_route_alive_refuses_to_be_an_offline_check(conn, session, tmp_path):
    """Так ведёт себя Samsung: команда прошла, а маршрут остался — агент обязан услышать."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    driver.set_network = lambda on: {
        "before": {"wifi": True, "mobile_data": True, "active_network": "100"},
        "after": {"wifi": False, "mobile_data": True, "active_network": "110"},
        "effective": False,
    }

    code, out = _run(conn, driver, job_id, ["net", "off"])

    assert code == 0
    assert out["network"]["effective"] is False
    assert "нельзя" in out["warning"] or "не считать" in out["warning"]


def test_worker_restores_the_network_the_agent_left_off(conn, session, tmp_path):
    from rustore_catalog.device import store

    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    store.append_network_check(job_id, {"before": {}, "after": {"active_network": None}, "effective": True}, off=True)

    measured = store.restore_network(driver, job_id)

    assert measured["after"]["active_network"] == "100"
    assert store.restore_network(driver, job_id) is None  # второй раз возвращать нечего


def test_done_fills_run_numbers_from_the_budget_ledger(conn, session, tmp_path):
    """Агент молчит о жестях и времени — колонки всё равно заполнены: их считает канал."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": ["tap"], "next": "002"},
                     {"id": "002", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    _run(conn, driver, job_id, ["tap", "540", "1280"])
    _run(conn, driver, job_id, ["tap", "540", "900"])
    payload = copy.deepcopy(SCAN)
    payload["run"].pop("actions_used")
    payload["run"].pop("duration_sec")

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(payload)])

    assert code == 0
    row = conn.execute(
        "SELECT actions_used, duration_sec, raw->'run_journal' AS journal FROM analysis_results WHERE id=%s",
        (out["result_id"],),
    ).fetchone()
    assert row["actions_used"] == 2
    assert row["duration_sec"] is not None and row["duration_sec"] >= 0
    assert row["journal"]["source"] == "budget_ledger"


def test_an_invented_action_count_loses_to_the_ledger_and_says_so(conn, session, tmp_path):
    """62 действия при бюджете 60: в колонку идёт счётчик, расхождение видно в предупреждениях."""
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": ["tap"], "next": "002"},
                     {"id": "002", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    _run(conn, driver, job_id, ["tap", "540", "1280"])
    payload = copy.deepcopy(SCAN)
    payload["run"]["actions_used"] = 62

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(payload)])

    assert code == 0
    row = conn.execute(
        "SELECT actions_used, warnings FROM analysis_results WHERE id=%s", (out["result_id"],)
    ).fetchone()
    assert row["actions_used"] == 1
    assert any("бюджетный счётчик — 1" in warning for warning in row["warnings"])


def test_offline_claim_survives_done_only_when_the_meter_agrees(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    _run(conn, driver, job_id, ["tap", "540", "1280"])
    payload = copy.deepcopy(SCAN)
    payload["offline_playable"] = True

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(payload)])

    assert code == 0
    row = conn.execute(
        "SELECT offline_playable, warnings, raw->'network_check' AS check FROM analysis_results WHERE id=%s",
        (out["result_id"],),
    ).fetchone()
    # Замера связи не было: утверждение остаётся в колонке, но помечено предупреждением.
    assert row["offline_playable"] is True
    assert row["check"] is None
    assert any("без замера связи" in warning for warning in row["warnings"])


def test_offline_claim_is_dropped_when_the_meter_said_the_phone_was_online(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    driver.set_network = lambda on: {
        "before": {"wifi": True, "mobile_data": True, "active_network": "100"},
        "after": {"wifi": False, "mobile_data": True, "active_network": "110"},
        "effective": False,
    }
    _run(conn, driver, job_id, ["tap", "540", "1280"])
    _run(conn, driver, job_id, ["net", "off"])
    payload = copy.deepcopy(SCAN)
    payload["run"]["network"] = "offline"

    code, out = _run(conn, driver, job_id, ["done", "--json", json.dumps(payload)])

    assert code == 0
    row = conn.execute(
        "SELECT offline_playable, warnings, raw->'network_check' AS check FROM analysis_results WHERE id=%s",
        (out["result_id"],),
    ).fetchone()
    assert row["offline_playable"] is None
    assert row["check"]["checks"][0]["effective"] is False
    assert any("замер связи показал активную сеть" in warning for warning in row["warnings"])


# ---------- аудит ----------


def test_audit_matches_budgeted_actions(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    _run(conn, driver, job_id, ["tap", "540", "1280"])
    _run(conn, driver, job_id, ["back"])
    _run(conn, driver, job_id, ["shot", "--label", "без траты бюджета"])

    code, out = playctl.call(["audit", "--job", str(job_id)], conn=conn)

    assert code == 0
    assert out["actions_used"] == 2
    assert out["adb_input_commands_after_budget_start"] == 2
    assert out["suspicious"] == []
    assert out["ok"] is True


def test_audit_flags_direct_adb_in_the_transcript(conn, session, tmp_path):
    job_id = _job(conn)
    driver = _driver(tmp_path, {"id": "001", "xml": GAME_SCREEN, "advance_on": []}, job_id=job_id)
    _run(conn, driver, job_id, ["tap", "540", "1280"])
    transcript = session / str(job_id) / "transcript.json"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text('{"result": "обошёл playctl: adb shell input tap 10 20"}', encoding="utf-8")

    code, out = playctl.call(["audit", "--job", str(job_id)], conn=conn)

    assert code == 1
    assert out["suspicious"]
    assert out["ok"] is False
