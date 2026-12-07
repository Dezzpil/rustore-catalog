"""Точная последовательность argv слоя adb и порядок охранок установки.

Реальный `adb` не вызывается: `subprocess.run` в модуле `device.adb` подменяется
записывающим моком, а `store.install` проверяется на записывающем драйвере,
который реализует тот же контракт `DeviceDriver`.
"""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from rustore_catalog.config import settings
from rustore_catalog.device import adb as adb_mod
from rustore_catalog.device import store, ui
from rustore_catalog.device.adb import AdbDriver
from rustore_catalog.device.base import AdbError, DeviceState, PackageNotAllowed

FIX = Path(__file__).parent / "fixtures"
ADB = "/opt/platform-tools/adb"
SERIAL = "emulator-5554"
JOB = "com.example.tetris"
STORE = "ru.vk.store"
SYSTEMUI = "com.android.systemui"

STATE_OUTPUTS = {
    ("get-state",): b"device\n",
    ("shell", "wm", "size"): b"Physical size: 1080x2400\n",
    ("shell", "dumpsys", "window", "displays"): b"    init=1080x2400 420dpi cur=1080x2400 app=1080x2274\n",
    ("shell", "wm", "density"): b"Physical density: 420\n",
    ("shell", "dumpsys", "battery"): b"Current Battery Service state:\n  AC powered: false\n  level: 87\n",
    ("shell", "settings", "get", "global", "wifi_on"): b"1\n",
    (
        "shell",
        "df",
        "-k",
        "/data",
    ): b"Filesystem     1K-blocks     Used Available Use% Mounted on\n"
    b"/dev/block/dm-5  104857600 50000000  54857600  48% /data\n",
    ("shell", "getprop", "ro.build.version.release"): b"14\n",
    ("shell", "dumpsys", "window", "policy"): b"    mShowingLockscreen=false\n    mDreamingLockscreen=false\n",
    ("shell", "dumpsys", "window"): b"  mCurrentFocus=Window{4f2c1a2 u0 ru.vk.store/ru.vk.store.MainActivity}\n",
    ("shell", "pm", "list", "packages", "-3"): b"package:ru.vk.store\npackage:com.example.tetris\n",
    ("shell", "pm", "path", STORE): b"package:/data/app/ru.vk.store/base.apk\n",
    ("shell", "dumpsys", "package", STORE): b"  Package [ru.vk.store]\n    versionCode=1234 minSdk=21\n",
    ("shell", "dumpsys", "package", JOB): b"  Package [com.example.tetris]\n    versionCode=77 minSdk=21\n",
    ("exec-out", "screencap", "-p"): b"\x89PNG\r\n",
}


class FakeAdb:
    """Записывающий мок `subprocess.run`: помнит argv и отдаёт заготовки."""

    def __init__(self, outputs: dict | None = None):
        self.outputs = dict(STATE_OUTPUTS)
        self.outputs.update(outputs or {})
        self.calls: list[list[str]] = []

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, self.outputs.get(tuple(argv[3:]), b""), b"")

    def tails(self) -> list[tuple[str, ...]]:
        return [tuple(call[3:]) for call in self.calls]


@pytest.fixture
def make_driver(monkeypatch, tmp_path):
    def factory(outputs: dict | None = None, log_path: Path | None = None) -> tuple[AdbDriver, FakeAdb]:
        fake = FakeAdb(outputs)
        monkeypatch.setattr(
            adb_mod,
            "subprocess",
            SimpleNamespace(run=fake.run, TimeoutExpired=subprocess.TimeoutExpired),
        )
        monkeypatch.setattr(adb_mod, "DRAG_MIN_STEP_SEC", 0.0)
        monkeypatch.setattr(adb_mod, "DRAG_DOWN_SEC", 0.0)
        monkeypatch.setattr(adb_mod, "DRAG_UP_SEC", 0.0)
        driver = AdbDriver(SERIAL, JOB, adb_path=ADB, log_path=log_path or tmp_path / "adb.log")
        return driver, fake

    return factory


# ---------- argv слоя adb ----------


def test_state_argv_and_values(make_driver):
    driver, fake = make_driver()
    state = driver.state()
    assert fake.calls == [
        [ADB, "-s", SERIAL, "get-state"],
        [ADB, "-s", SERIAL, "shell", "dumpsys", "window", "displays"],
        [ADB, "-s", SERIAL, "shell", "wm", "density"],
        [ADB, "-s", SERIAL, "shell", "dumpsys", "battery"],
        [ADB, "-s", SERIAL, "shell", "settings", "get", "global", "wifi_on"],
        [ADB, "-s", SERIAL, "shell", "df", "-k", "/data"],
        [ADB, "-s", SERIAL, "shell", "getprop", "ro.build.version.release"],
        [ADB, "-s", SERIAL, "shell", "dumpsys", "window", "policy"],
    ]
    assert state == DeviceState(
        serial=SERIAL,
        android_release="14",
        width=1080,
        height=2400,
        density=420,
        battery_pct=87,
        wifi=True,
        free_mb=53571,
        locked=False,
    )


def test_state_offline_device(make_driver):
    driver, fake = make_driver({("get-state",): b"offline\n"})
    with pytest.raises(AdbError):
        driver.state()
    assert len(fake.calls) == 1


def test_geometry_prefers_the_rotated_size(make_driver):
    # Unity доворачивает экран: `wm size` упорно отвечает портрет, а тап мимо живёт тихо.
    driver, fake = make_driver(
        {
            (
                "shell",
                "dumpsys",
                "window",
                "displays",
            ): b"Display: id=0 enabled=true\n"
            b"    init=1080x2400 420dpi cur=2400x1080 app=2186x1080 rng=1080x1017-2400x2286\n"
        }
    )
    state = driver.state()
    assert (state.width, state.height) == (2400, 1080)
    assert ("shell", "wm", "size") not in fake.tails()


def test_geometry_falls_back_to_wm_size(make_driver):
    driver, fake = make_driver({("shell", "dumpsys", "window", "displays"): b"No pending transactions\n"})
    state = driver.state()
    assert (state.width, state.height) == (1080, 2400)
    assert fake.tails()[:3] == [
        ("get-state",),
        ("shell", "dumpsys", "window", "displays"),
        ("shell", "wm", "size"),
    ]


def test_dump_remeasures_geometry(make_driver):
    driver, fake = make_driver()
    assert (driver.state().width, driver.state().height) == (1080, 2400)
    fake.outputs[("shell", "dumpsys", "window", "displays")] = (
        b"    init=1080x2400 420dpi cur=2400x1080 app=2186x1080\n"
    )
    fake.calls.clear()
    screen = driver.dump()
    assert (screen.width, screen.height) == (2400, 1080)


def test_tap_and_swipe_argv(make_driver):
    driver, fake = make_driver()
    driver.tap(540, 620)
    driver.swipe(100, 200, 100, 800, 700)
    assert fake.calls == [
        [ADB, "-s", SERIAL, "shell", "input", "tap", "540", "620"],
        [ADB, "-s", SERIAL, "shell", "input", "swipe", "100", "200", "100", "800", "700"],
    ]


def test_drag_argv_is_interpolated(make_driver):
    driver, fake = make_driver()
    driver.drag(0, 0, 600, 1200, 600)
    assert fake.calls[0] == [ADB, "-s", SERIAL, "shell", "input", "motionevent", "DOWN", "0", "0"]
    moves = [call[-2:] for call in fake.calls[1:-1]]
    assert moves == [["100", "200"], ["200", "400"], ["300", "600"], ["400", "800"], ["500", "1000"], ["600", "1200"]]
    assert fake.calls[-1] == [ADB, "-s", SERIAL, "shell", "input", "motionevent", "UP", "600", "1200"]


def test_keys_and_text_argv(make_driver):
    driver, fake = make_driver()
    driver.back()
    driver.home()
    driver.type_text("Привет мир")
    assert fake.calls == [
        [ADB, "-s", SERIAL, "shell", "input", "keyevent", "4"],
        [ADB, "-s", SERIAL, "shell", "input", "keyevent", "3"],
        [ADB, "-s", SERIAL, "shell", "input", "text", "Привет мир"],
    ]


def test_input_validation(make_driver):
    driver, fake = make_driver()
    with pytest.raises(ValueError):
        driver.tap(-1, 10)
    with pytest.raises(ValueError):
        driver.swipe(1, 1, 2, 2, 0)
    with pytest.raises(ValueError):
        driver.type_text("строка\nвторая")
    assert fake.calls == []


def test_launch_argv(make_driver):
    driver, fake = make_driver()
    driver.launch(JOB)
    assert fake.calls == [
        [ADB, "-s", SERIAL, "shell", "monkey", "-p", JOB, "-c", "android.intent.category.LAUNCHER", "1"]
    ]


def test_restart_argv_kills_the_process_without_touching_storage(make_driver):
    """Перезапуск — `force-stop` + лаунчер: `pm clear` стёр бы прогресс владельца."""
    driver, fake = make_driver()
    driver.restart(JOB)
    assert fake.calls == [
        [ADB, "-s", SERIAL, "shell", "am", "force-stop", JOB],
        [ADB, "-s", SERIAL, "shell", "monkey", "-p", JOB, "-c", "android.intent.category.LAUNCHER", "1"],
    ]


def test_restart_refuses_a_foreign_package(make_driver):
    driver, fake = make_driver()
    with pytest.raises(PackageNotAllowed):
        driver.restart("com.other.app")
    assert fake.calls == []


def test_set_network_reports_the_measured_state_not_the_command(make_driver):
    """`svc data disable` на One UI отдаёт 0 и не двигает `mobile_data`.

    Поэтому ответ строится по замеру после команды: «выключили» без замера — это
    правдоподобная ложь, на которой агент пишет офлайн-проверку живого LTE.
    """
    driver, fake = make_driver(
        {
            ("shell", "settings", "get", "global", "mobile_data"): b"1\n",
            (
                "shell", "dumpsys", "connectivity", "|", "grep", "-m1", "Active default network"
            ): b"Active default network: 110\n",
        }
    )

    measured = driver.set_network(False)

    svc = [call[-3:] for call in fake.calls if "svc" in call]
    assert svc == [["svc", "wifi", "disable"], ["svc", "data", "disable"]]
    assert measured["effective"] is False
    assert measured["after"] == {"wifi": True, "mobile_data": True, "active_network": "110"}


def test_set_network_off_is_only_off_when_no_route_is_active(make_driver):
    driver, fake = make_driver(
        {
            ("shell", "settings", "get", "global", "wifi_on"): b"0\n",
            ("shell", "settings", "get", "global", "mobile_data"): b"0\n",
            (
                "shell", "dumpsys", "connectivity", "|", "grep", "-m1", "Active default network"
            ): b"Active default network: none\n",
        }
    )

    measured = driver.set_network(False)

    assert measured["effective"] is True
    assert measured["after"]["active_network"] is None


def test_open_store_page_argv(make_driver):
    driver, fake = make_driver()
    driver.open_store_page(JOB)
    assert fake.calls == [
        [ADB, "-s", SERIAL, "shell", "am", "force-stop", STORE],
        [
            ADB,
            "-s",
            SERIAL,
            "shell",
            "am",
            "start",
            "-a",
            "android.intent.action.VIEW",
            "-d",
            f"https://apps.rustore.ru/app/{JOB}",
            "-p",
            STORE,
        ],
    ]


def test_package_version_code_argv(make_driver):
    driver, fake = make_driver()
    assert driver.package_version_code(JOB) == 77
    assert fake.calls == [
        [ADB, "-s", SERIAL, "shell", "pm", "list", "packages", "-3"],
        [ADB, "-s", SERIAL, "shell", "dumpsys", "package", JOB],
    ]


def test_package_version_code_absent(make_driver):
    driver, fake = make_driver(
        {
            ("shell", "pm", "list", "packages", "-3"): b"package:ru.vk.store\n",
            ("shell", "pm", "path", JOB): b"",
        }
    )
    assert driver.package_version_code(JOB) is None
    assert fake.tails() == [
        ("shell", "pm", "list", "packages", "-3"),
        ("shell", "pm", "path", JOB),
    ]


def test_system_package_found_by_path(make_driver):
    driver, fake = make_driver({("shell", "pm", "list", "packages", "-3"): b"package:com.example.tetris\n"})
    assert driver.package_version_code(STORE) == 1234
    assert fake.tails() == [
        ("shell", "pm", "list", "packages", "-3"),
        ("shell", "pm", "path", STORE),
        ("shell", "dumpsys", "package", STORE),
    ]


def test_uninstall_argv(make_driver):
    driver, fake = make_driver()
    driver.uninstall(JOB)
    assert fake.calls == [[ADB, "-s", SERIAL, "shell", "pm", "uninstall", JOB]]


# ---------- allowlist ----------


@pytest.mark.parametrize(
    "action",
    [
        lambda d: d.launch("com.other.app"),
        lambda d: d.uninstall("com.other.app"),
        lambda d: d.open_store_page("com.other.app"),
        lambda d: d.package_version_code("com.other.app"),
    ],
)
def test_allowlist_blocks_foreign_package(make_driver, action):
    driver, fake = make_driver()
    with pytest.raises(PackageNotAllowed):
        action(driver)
    assert fake.calls == []


def test_allowlist_rejects_junk_name(make_driver):
    driver, fake = make_driver()
    with pytest.raises(PackageNotAllowed):
        driver.launch("com.other.app; rm -rf /")
    assert fake.calls == []


def test_allowlist_allows_store_and_systemui(make_driver):
    driver, fake = make_driver()
    driver.launch(STORE)
    driver.launch(SYSTEMUI)
    assert len(fake.calls) == 2


def test_argv_guard_second_line(make_driver):
    driver, fake = make_driver()
    with pytest.raises(PackageNotAllowed):
        driver._exec(["shell", "monkey", "-p", "com.other.app", "-c", "x", "1"])
    with pytest.raises(PackageNotAllowed):
        driver._exec(["shell", "pm", "uninstall", "--user", "0", "com.other.app"])
    with pytest.raises(PackageNotAllowed):
        driver._exec(["shell", "am", "force-stop", "com.other.app"])
    assert fake.calls == []


def test_job_package_must_be_a_package_name():
    # Пакет задания в allowlist по построению, а вот мусорное имя не проходит.
    with pytest.raises(PackageNotAllowed):
        AdbDriver(SERIAL, "не пакет; rm -rf /", adb_path=ADB, log_path=Path("/dev/null"))


# ---------- журнал argv ----------


def test_every_command_is_logged(make_driver, tmp_path):
    driver, fake = make_driver()
    driver.state()
    driver.tap(1, 2)
    driver.uninstall(JOB)
    driver.close()
    lines = (tmp_path / "adb.log").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert [record["argv"] for record in records] == fake.calls
    assert all("ts" in record for record in records)


def test_log_path_from_job_id(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "analysis_session_dir", str(tmp_path))
    monkeypatch.setenv("PLAYCTL_JOB_ID", "42")
    fake = FakeAdb()
    monkeypatch.setattr(
        adb_mod,
        "subprocess",
        SimpleNamespace(run=fake.run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    driver = AdbDriver(SERIAL, JOB, adb_path=ADB)
    driver.tap(1, 2)
    driver.close()
    assert (tmp_path / "42" / "adb.log").exists()


def test_no_command_without_log(make_driver, tmp_path):
    blocker = tmp_path / "файл"
    blocker.write_text("не каталог", encoding="utf-8")
    driver, fake = make_driver(log_path=blocker / "adb.log")
    with pytest.raises(AdbError):
        driver.tap(1, 2)
    assert fake.calls == []


def test_closed_driver_refuses(make_driver):
    driver, fake = make_driver()
    driver.close()
    with pytest.raises(AdbError):
        driver.tap(1, 2)
    assert fake.calls == []


# ---------- dump ----------


def test_dump_argv(make_driver):
    driver, fake = make_driver(
        {("exec-out", "uiautomator", "dump", "/dev/tty"): (FIX / "store_install_page.xml").read_bytes()}
    )
    driver.state()
    fake.calls.clear()
    screen = driver.dump()
    assert fake.calls == [
        [ADB, "-s", SERIAL, "exec-out", "uiautomator", "dump", "/dev/tty"],
        [ADB, "-s", SERIAL, "exec-out", "screencap", "-p"],
        [ADB, "-s", SERIAL, "shell", "dumpsys", "window", "displays"],
    ]
    assert screen.foreground == STORE
    assert screen.width == 1080 and screen.height == 2400
    assert screen.png == b"\x89PNG\r\n"
    button = ui.find_button(screen, store.INSTALL_BUTTONS)
    assert button is not None and button.text == "Скачать"


def test_dump_null_root_asks_focus(make_driver):
    driver, fake = make_driver({("exec-out", "uiautomator", "dump", "/dev/tty"): b"ERROR: null root node\n"})
    screen = driver.dump()
    assert screen.xml == ""
    assert screen.nodes == ()
    assert screen.foreground == STORE
    assert fake.tails() == [
        ("exec-out", "uiautomator", "dump", "/dev/tty"),
        ("exec-out", "screencap", "-p"),
        ("shell", "dumpsys", "window"),
        ("shell", "dumpsys", "window", "displays"),
    ]


def test_screenshot_argv(make_driver):
    driver, fake = make_driver()
    assert driver.screenshot() == b"\x89PNG\r\n"
    assert fake.calls == [[ADB, "-s", SERIAL, "exec-out", "screencap", "-p"]]


# ---------- порядок охранок и установка ----------


class RecordingDriver:
    """Записывающий драйвер с тем же контрактом, что у настоящего."""

    def __init__(self, *, state: DeviceState, versions: dict | None = None, dumps: list | None = None):
        self.serial = state.serial
        self.calls: list[tuple] = []
        self._state = state
        self._versions = {package: list(queue) for package, queue in (versions or {}).items()}
        self._dumps = list(dumps or [])

    def _rec(self, name: str, *args) -> None:
        self.calls.append((name, *args))

    def state(self) -> DeviceState:
        self._rec("state")
        return self._state

    def dump(self):
        self._rec("dump")
        if self._dumps:
            return self._dumps.pop(0)
        return ui.empty_screen(width=1080, height=2400)

    def screenshot(self) -> bytes:
        self._rec("screenshot")
        return b""

    def tap(self, x: int, y: int) -> None:
        self._rec("tap", x, y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
        self._rec("swipe", x1, y1, x2, y2, ms)

    def drag(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
        self._rec("drag", x1, y1, x2, y2, ms)

    def back(self) -> None:
        self._rec("back")

    def home(self) -> None:
        self._rec("home")

    def type_text(self, text: str) -> None:
        self._rec("type_text", text)

    def launch(self, package: str) -> None:
        self._rec("launch", package)

    def open_store_page(self, package: str) -> None:
        self._rec("open_store_page", package)

    def package_version_code(self, package: str) -> int | None:
        self._rec("package_version_code", package)
        queue = self._versions.get(package)
        if not queue:
            return None
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def uninstall(self, package: str) -> None:
        self._rec("uninstall", package)

    def close(self) -> None:
        self._rec("close")


def make_state(**over) -> DeviceState:
    base = dict(
        serial="fake-serial",
        android_release="14",
        width=1080,
        height=2400,
        density=420,
        battery_pct=87,
        wifi=True,
        free_mb=50000,
        locked=False,
    )
    base.update(over)
    return DeviceState(**base)


def screen(name: str, foreground: str = "") -> object:
    raw = (FIX / name).read_text(encoding="utf-8")
    return ui.make_screen(b"", raw, foreground=foreground, width=1080, height=2400)


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(store, "PAGE_SETTLE_SEC", 0.0)
    monkeypatch.setattr(store, "POLL_SEC", 0.0)
    monkeypatch.setattr(store, "LAUNCH_SETTLE_SEC", 0.0)
    monkeypatch.setattr(settings, "analysis_install_timeout", 60)


@pytest.fixture
def store_allowed(monkeypatch):
    """Стор только по явному разрешению владельца: по умолчанию туда не ходим."""
    monkeypatch.setattr(settings, "analysis_allow_store_navigation", True)


@pytest.mark.parametrize(
    "over, reason",
    [
        ({"locked": True}, "device_locked"),
        ({"battery_pct": 10}, "battery_low"),
    ],
)
def test_device_guards_run_before_any_store_call(fast, over, reason):
    driver = RecordingDriver(state=make_state(**over))
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "blocked"
    assert outcome.blocked_reason == reason
    assert "open_store_page" not in [call[0] for call in driver.calls]


@pytest.mark.parametrize(
    "over, reason",
    [
        ({"wifi": False}, "cellular_only"),
        ({"free_mb": 100}, "not_enough_storage"),
    ],
)
def test_download_guards_run_before_store_page(fast, store_allowed, over, reason):
    # Сеть и место нужны только скачиванию, поэтому проверяются на пути к стору.
    driver = RecordingDriver(state=make_state(**over))
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "blocked"
    assert outcome.blocked_reason == reason
    assert "open_store_page" not in [call[0] for call in driver.calls]


def test_missing_game_is_not_reported_as_network_problem(fast):
    # Игра не стоит и стор закрыт: причина — «поставь сам», а не «Wi-Fi выключен».
    driver = RecordingDriver(state=make_state(wifi=False, free_mb=1))
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "blocked"
    assert outcome.blocked_reason is None
    assert "не установлен на телефоне" in outcome.detail


def test_installed_game_is_played_without_wifi(fast):
    # Сеть нужна только скачиванию: игра, которая уже стоит, разбирается и без неё.
    driver = RecordingDriver(state=make_state(wifi=False), versions={JOB: [42]})
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "already_installed"
    assert "open_store_page" not in [call[0] for call in driver.calls]


def test_guard_precedence(fast, store_allowed):
    driver = RecordingDriver(state=make_state(locked=True, battery_pct=1, wifi=False, free_mb=1))
    assert store.install(driver, JOB, 42, 10).blocked_reason == "device_locked"
    driver = RecordingDriver(state=make_state(battery_pct=1, wifi=False, free_mb=1))
    assert store.install(driver, JOB, 42, 10).blocked_reason == "battery_low"
    driver = RecordingDriver(state=make_state(wifi=False, free_mb=1))
    assert store.install(driver, JOB, 42, 10).blocked_reason == "cellular_only"


def test_free_space_needs_headroom(fast, store_allowed):
    # 10 МБ × 1.15 + 1500 МБ запаса = 1511 МБ
    driver = RecordingDriver(state=make_state(free_mb=1511))
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.blocked_reason == "store_client_missing"
    driver = RecordingDriver(state=make_state(free_mb=1510))
    assert store.install(driver, JOB, 42, 10).blocked_reason == "not_enough_storage"


def test_cellular_allowed_by_setting(fast, store_allowed, monkeypatch):
    monkeypatch.setattr(settings, "analysis_allow_cellular", True)
    driver = RecordingDriver(state=make_state(wifi=False), versions={JOB: [None], STORE: [1]})
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.blocked_reason == "no_install_button"


def test_install_happy_path(fast, store_allowed):
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None, 77], STORE: [1234]},
        dumps=[screen("store_install_page.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "installed"
    assert outcome.ver_code == 77
    assert driver.calls == [
        ("state",),
        ("package_version_code", JOB),
        ("package_version_code", STORE),
        ("open_store_page", JOB),
        ("dump",),
        ("tap", 540, 620),
        ("package_version_code", JOB),
        ("launch", JOB),
        ("tap", 540, 1200),
    ]


def test_already_installed_skips_store(fast):
    driver = RecordingDriver(state=make_state(), versions={JOB: [42]})
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "already_installed"
    assert outcome.ver_code == 42
    assert driver.calls == [
        ("state",),
        ("package_version_code", JOB),
        ("launch", JOB),
        ("tap", 540, 1200),
    ]


def test_older_version_is_not_updated_through_the_store(fast):
    """Игра на телефоне старше каталожной: разбираем то, что стоит, в стор не идём."""
    driver = RecordingDriver(state=make_state(), versions={JOB: [10], STORE: [1234]})
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "already_installed"
    assert outcome.ver_code == 10
    assert "не обновляем" in outcome.detail
    assert ("open_store_page", JOB) not in driver.calls


def test_absent_game_blocks_without_touching_the_store(fast):
    """Игры нет на телефоне: блокируемся с просьбой поставить её вручную."""
    driver = RecordingDriver(state=make_state(), versions={JOB: [None], STORE: [1234]})
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "blocked"
    assert outcome.blocked_reason is None
    assert "не установлен" in outcome.detail
    assert "ANALYSIS_ALLOW_STORE_NAVIGATION=false" in outcome.detail
    assert driver.calls == [("state",), ("package_version_code", JOB)]


def test_store_client_missing(fast, store_allowed):
    driver = RecordingDriver(state=make_state(), versions={JOB: [None]})
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.blocked_reason == "store_client_missing"
    assert ("open_store_page", JOB) not in driver.calls


def test_no_install_button_uses_text_inventory(fast, store_allowed):
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None], STORE: [1234]},
        dumps=[screen("store_no_button.xml")] * store.BUTTON_LOOKUP_TRIES,
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "blocked"
    assert outcome.blocked_reason == "no_install_button"
    assert outcome.evidence == "text_inventory"
    assert "Тетрис" in outcome.texts
    assert outcome.texts  # улика — список текстов дампа, а не скриншот
    assert [call[0] for call in driver.calls].count("dump") == store.BUTTON_LOOKUP_TRIES
    assert not [call for call in driver.calls if call[0] == "tap"]


def test_open_button_means_installed(fast, store_allowed):
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None], STORE: [1234]},
        dumps=[screen("store_installed_page.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "already_installed"
    assert driver.calls == [
        ("state",),
        ("package_version_code", JOB),
        ("package_version_code", STORE),
        ("open_store_page", JOB),
        ("dump",),
        ("launch", JOB),
        ("tap", 540, 1200),
    ]


def test_refusal_on_page_wins_over_no_button(fast, store_allowed):
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None], STORE: [1234]},
        dumps=[screen("store_region_locked.xml")] * store.BUTTON_LOOKUP_TRIES,
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.blocked_reason == "region_locked"
    assert "Приложение недоступно в вашем регионе" in outcome.texts


def test_refusal_during_install(fast, store_allowed):
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None, None], STORE: [1234]},
        dumps=[screen("store_install_page.xml"), screen("store_region_locked.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.blocked_reason == "region_locked"
    assert ("launch", JOB) not in driver.calls


def test_consent_dialog_is_tapped(fast, store_allowed):
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None, None, 42], STORE: [1234]},
        dumps=[screen("store_install_page.xml"), screen("store_consent_dialog.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "installed"
    assert driver.calls == [
        ("state",),
        ("package_version_code", JOB),
        ("package_version_code", STORE),
        ("open_store_page", JOB),
        ("dump",),
        ("tap", 540, 620),
        ("package_version_code", JOB),
        ("dump",),
        ("tap", 730, 1360),
        ("package_version_code", JOB),
        ("launch", JOB),
        ("tap", 540, 1200),
    ]


def test_consent_of_foreign_package_is_not_tapped(fast, store_allowed):
    # Диалог systemui поверх стора: кнопку «Разрешить» код не нажимает.
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None, None, 42], STORE: [1234]},
        dumps=[
            screen("store_install_page.xml"),
            screen("store_system_dialog.xml", foreground=STORE),
        ],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "installed"
    taps = [call for call in driver.calls if call[0] == "tap"]
    assert taps == [("tap", 540, 620), ("tap", 540, 1200)]


def test_store_window_gone_is_crash(fast, store_allowed):
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None, None], STORE: [1234]},
        dumps=[screen("store_install_page.xml"), screen("store_system_dialog.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.blocked_reason == "store_client_crashed"
    assert ("launch", JOB) not in driver.calls


def test_install_timeout(fast, store_allowed, monkeypatch):
    monkeypatch.setattr(settings, "analysis_install_timeout", 0)
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None], STORE: [1234]},
        dumps=[screen("store_install_page.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.blocked_reason == "timeout"
    assert driver.calls == [
        ("state",),
        ("package_version_code", JOB),
        ("package_version_code", STORE),
        ("open_store_page", JOB),
        ("dump",),
        ("tap", 540, 620),
        ("package_version_code", JOB),
    ]


def test_lower_version_at_deadline_is_installed(fast, store_allowed, monkeypatch):
    monkeypatch.setattr(settings, "analysis_install_timeout", 0)
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None, 10], STORE: [1234]},
        dumps=[screen("store_install_page.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "installed"
    assert outcome.ver_code == 10
    assert "ниже целевой" in outcome.detail


def test_package_out_of_allowlist_becomes_blocked(fast, store_allowed):
    class GuardedDriver(RecordingDriver):
        def open_store_page(self, package: str) -> None:
            self._rec("open_store_page", package)
            raise PackageNotAllowed(f"пакет вне allowlist: {package}")

    driver = GuardedDriver(state=make_state(), versions={JOB: [None], STORE: [1234]})
    outcome = store.install(driver, JOB, 42, 10)
    assert outcome.status == "blocked"
    assert outcome.blocked_reason == "package_out_of_allowlist"


def test_cleanup_uninstalls_what_the_job_installed(fast, monkeypatch):
    monkeypatch.setattr(settings, "analysis_uninstall_after", True)
    driver = RecordingDriver(state=make_state())
    assert store.cleanup(driver, JOB, installed_by_job=True) is True
    assert driver.calls == [("uninstall", JOB)]


def test_cleanup_never_touches_a_game_the_owner_installed(fast, monkeypatch):
    """Игру поставил владелец: не удаляем ни при каком флаге."""
    monkeypatch.setattr(settings, "analysis_uninstall_after", True)
    driver = RecordingDriver(state=make_state())
    assert store.cleanup(driver, JOB, installed_by_job=False) is False
    assert store.cleanup(driver, JOB) is False
    assert driver.calls == []


def test_cleanup_respects_setting(fast, monkeypatch):
    monkeypatch.setattr(settings, "analysis_uninstall_after", False)
    driver = RecordingDriver(state=make_state())
    assert store.cleanup(driver, JOB, installed_by_job=True) is False
    assert driver.calls == []


# ---------- кнопка установки против чужих карточек (живой дамп 2026-12-07) ----------


def test_install_taps_the_game_button_not_a_recommendation(fast, store_allowed):
    """Плитки «Специально для вас» несут те же подписи «Скачать»/«Открыть».

    Прежний поиск брал первую подходящую кнопку на странице и ставил владельцу
    чужое приложение (`com.vg.rs.iloveftd`, 2026-12-07).
    """
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None, 77], STORE: [1234]},
        dumps=[screen("store_page_with_recommendations.xml")],
    )
    outcome = store.install(driver, JOB, 42, 10, app_name="Arrows – Puzzle Escape")
    assert outcome.status == "installed"
    taps = [call for call in driver.calls if call[0] == "tap"]
    # Кнопка самой игры: контейнер [53,572][1027,698] → центр (540, 635).
    assert taps[0] == ("tap", 540, 635)
    # Плитка «Открыть приложение Найди отличия» стоит в (912, 1229) — её не трогали.
    assert ("tap", 912, 1229) not in taps


def test_install_refuses_another_games_card(fast, store_allowed):
    """Чужое приложение со страницы: кнопки установки нет — задача блокируется."""
    driver = RecordingDriver(
        state=make_state(),
        versions={JOB: [None], STORE: [1234]},
        dumps=[screen("store_page_with_recommendations.xml")] * store.BUTTON_LOOKUP_TRIES,
    )
    outcome = store.install(driver, JOB, 42, 10, app_name="Другая Игра")
    assert outcome.status == "blocked"
    assert outcome.blocked_reason == "no_install_button"
    assert not [call for call in driver.calls if call[0] == "tap"]
