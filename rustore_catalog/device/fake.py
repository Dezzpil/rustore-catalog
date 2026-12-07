"""Фейковый драйвер: проигрывает каталог сохранённых экранов.

Каталог — это файлы `NNN.png` и `NNN.xml` плюс `events.jsonl`. Первая строка
`events.jsonl` описывает устройство, остальные — экраны и переходы между ними:

    {"device": {"serial": "fake-1", "width": 1080, "height": 2400, ...}}
    {"screen": "001", "role": "store_page", "advance_on": ["tap"], "next": "002"}
    {"screen": "002", "role": "consent", "advance_on": ["tap"], "next": "003"}
    {"screen": "003", "role": "installing", "advance_on": ["tap"], "next": "004",
     "installs": 142}
    {"screen": "004", "role": "game", "advance_on": ["tap"], "next": "005"}

Поля записи экрана:

  * `screen` — имя файла без расширения;
  * `role` — `store_page` (куда приводит `open_store_page`), `game` (куда приводит
    `launch`) или любое другое значение, которое драйвер не использует;
  * `advance_on` — жесты, которые двигают экран вперёд; остальные жесты его не
    меняют, поэтому повторный тап по тому же месту не «проваливает» сценарий;
  * `next` — экран после жеста; `null` означает «остаться на месте»;
  * `installs` — версия пакета, которая появляется, когда экран становится
    текущим: так цикл установки узнаёт, что игра встала.

Драйвер пишет argv в тот же `adb.log` тем же форматом, что и настоящий слой adb:
`playctl audit` на фейковом прогоне сверяет те же строки, что и на живом.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from ..analysis.paths import ensure_private
from ..config import settings
from . import ui
from .base import AdbError, DeviceState, Screen

LAUNCHER_CATEGORY = "android.intent.category.LAUNCHER"
VIEW_ACTION = "android.intent.action.VIEW"
STORE_PAGE_URL = "https://apps.rustore.ru/app/{package}"
STORE_VER_CODE = 1

KEYCODE_HOME = 3
KEYCODE_BACK = 4

_JOB_RE = re.compile(r"[^A-Za-z0-9_.-]")


def _job_token() -> str:
    return _JOB_RE.sub("_", os.environ.get("PLAYCTL_JOB_ID", "").strip()) or "adhoc"


def default_log_path() -> Path:
    """Тот же путь, что у настоящего драйвера: `var/analysis/<job>/adb.log`."""
    return Path(settings.analysis_session_dir) / _job_token() / "adb.log"


def resolve_log_path(job_id=None) -> Path:
    """Журнал argv задачи: воркер и `playctl` пишут в один файл."""
    token = _job_token() if job_id is None else str(int(job_id))
    return Path(settings.analysis_session_dir) / token / "adb.log"


def resolve_catalog_dir(job_id=None) -> Path:
    """Каталог сохранённых экранов.

    `ANALYSIS_FAKE_DIR` проходит через белый список окружения агента, поэтому
    воркер и `playctl` читают один и тот же каталог. Без него каталог лежит
    рядом с остальными файлами задачи.
    """
    override = os.environ.get("ANALYSIS_FAKE_DIR", "").strip()
    if override:
        return Path(override)
    token = _job_token() if job_id is None else str(int(job_id))
    return Path(settings.analysis_session_dir) / token / "fake"


class FakeDriver:
    """Драйвер без железа: состояние экрана лежит в каталоге, а не на телефоне."""

    def __init__(
        self,
        serial: str,
        job_package: str,
        *,
        catalog_dir: Path | str | None = None,
        log_path: Path | str | None = None,
        store_package: str | None = None,
    ) -> None:
        self.serial = serial or "fake-0"
        self.job_package = job_package
        self.store_package = store_package or settings.analysis_store_package
        self.catalog_dir = Path(catalog_dir) if catalog_dir is not None else resolve_catalog_dir()
        self.log_path = Path(log_path) if log_path is not None else default_log_path()
        self._device: dict = {}
        self._steps: list[dict] = []
        self._by_id: dict[str, dict] = {}
        self._current: str = ""
        self._installed: dict[str, int] = {}
        self._network: dict[str, bool] = {}
        self._fh = None
        self._closed = False
        self._load()

    # ---------- каталог ----------

    def _load(self) -> None:
        events = self.catalog_dir / "events.jsonl"
        if not events.is_file():
            raise AdbError(f"в каталоге {self.catalog_dir} нет events.jsonl")
        for line in events.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                record = json.loads(line)
            except ValueError as exc:
                raise AdbError(f"events.jsonl: строка не разобрана: {exc}") from exc
            if "device" in record:
                self._device = dict(record["device"])
                continue
            screen_id = str(record.get("screen") or "")
            if not screen_id:
                continue
            self._steps.append(record)
            self._by_id[screen_id] = record
        if not self._steps:
            raise AdbError(f"в {events} нет ни одного экрана")
        self._current = str(self._steps[0]["screen"])

    def _enter(self, screen_id: str) -> None:
        if screen_id not in self._by_id:
            return
        self._current = screen_id
        record = self._by_id[screen_id]
        if "installs" in record:
            self._installed[self.job_package] = int(record["installs"])

    def _advance(self, verb: str) -> None:
        record = self._by_id.get(self._current, {})
        verbs = record.get("advance_on", ["tap"])
        if isinstance(verbs, str):
            verbs = [verbs]
        if verb not in verbs:
            return
        nxt = record.get("next")
        if nxt:
            self._enter(str(nxt))

    def _role(self, role: str) -> str | None:
        for record in self._steps:
            if record.get("role") == role:
                return str(record["screen"])
        return None

    def _screen(self) -> Screen:
        record = self._by_id.get(self._current)
        if record is None:
            return ui.empty_screen(
                width=int(self._device.get("width", 0)),
                height=int(self._device.get("height", 0)),
            )
        stem = self.catalog_dir / self._current
        png_path = stem.with_suffix(".png")
        xml_path = stem.with_suffix(".xml")
        png = png_path.read_bytes() if png_path.is_file() else b""
        raw = xml_path.read_text(encoding="utf-8") if xml_path.is_file() else ""
        return ui.make_screen(
            png,
            raw,
            width=int(self._device.get("width", 0)),
            height=int(self._device.get("height", 0)),
        )

    # ---------- журнал argv ----------

    def _handle(self):
        if self._fh is None:
            try:
                ensure_private(self.log_path.parent)
                self._fh = self.log_path.open("a", encoding="utf-8")
            except OSError as exc:
                raise AdbError(f"не удалось открыть {self.log_path}: {exc}") from exc
        return self._fh

    def _log(self, args: list[str], **extra) -> None:
        if self._closed:
            raise AdbError("драйвер закрыт")
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "argv": [settings.analysis_adb_path, "-s", self.serial, *args],
        }
        record.update(extra)
        try:
            handle = self._handle()
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
        except OSError as exc:
            raise AdbError(f"не удалось записать argv в {self.log_path}: {exc}") from exc

    # ---------- состояние ----------

    def state(self) -> DeviceState:
        device = self._device or {}
        return DeviceState(
            serial=self.serial,
            android_release=str(device.get("android_release", "14")),
            width=int(device.get("width", 1080)),
            height=int(device.get("height", 2400)),
            density=int(device.get("density", 420)),
            battery_pct=int(device.get("battery_pct", 90)),
            wifi=self.network_state()["wifi"],
            free_mb=int(device.get("free_mb", 32_000)),
            locked=bool(device.get("locked", False)),
        )

    def network_state(self) -> dict:
        if not self._network:
            device = self._device or {}
            self._network = {
                "wifi": bool(device.get("wifi", True)),
                "mobile_data": bool(device.get("mobile_data", True)),
                "active_network": None,
            }
            if self._network["wifi"] or self._network["mobile_data"]:
                self._network["active_network"] = str(device.get("active_network", "100"))
        return dict(self._network)

    def set_network(self, on: bool) -> dict:
        before = self.network_state()
        self._log(["shell", "svc", "wifi", "enable" if on else "disable"])
        self._log(["shell", "svc", "data", "enable" if on else "disable"])
        after = {"wifi": on, "mobile_data": on, "active_network": "100" if on else None}
        self._network = after
        down = after["active_network"] is None
        return {"before": before, "after": dict(after), "effective": down == (not on)}

    def dump(self) -> Screen:
        self._log(["exec-out", "uiautomator", "dump", "/dev/tty"])
        self._log(["exec-out", "screencap", "-p"])
        return self._screen()

    def screenshot(self) -> bytes:
        self._log(["exec-out", "screencap", "-p"])
        return self._screen().png

    # ---------- ввод ----------

    def tap(self, x: int, y: int) -> None:
        self._log(["shell", "input", "tap", str(int(x)), str(int(y))])
        self._advance("tap")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
        self._log(["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(int(ms))])
        self._advance("swipe")

    def drag(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
        self._log(["shell", "input", "motionevent", "DOWN", str(x1), str(y1)])
        self._log(["shell", "input", "motionevent", "MOVE", str(x2), str(y2)])
        self._log(["shell", "input", "motionevent", "UP", str(x2), str(y2)])
        self._advance("drag")

    def back(self) -> None:
        self._log(["shell", "input", "keyevent", str(KEYCODE_BACK)])
        self._advance("back")

    def home(self) -> None:
        self._log(["shell", "input", "keyevent", str(KEYCODE_HOME)])
        self._advance("home")

    def type_text(self, text: str) -> None:
        if not text:
            return
        self._log(["shell", "input", "text", text])

    # ---------- пакеты ----------

    def launch(self, package: str) -> None:
        self._log(["shell", "monkey", "-p", package, "-c", LAUNCHER_CATEGORY, "1"])
        target = self._role("game")
        if target is None:
            for record in self._steps:
                screen = self._screen_for(str(record["screen"]))
                if screen.foreground == package:
                    target = str(record["screen"])
                    break
        if target is not None:
            self._enter(target)

    def restart(self, package: str) -> None:
        self._log(["shell", "am", "force-stop", package])
        self.launch(package)

    def open_store_page(self, package: str) -> None:
        url = STORE_PAGE_URL.format(package=package)
        self._log(["shell", "am", "force-stop", self.store_package])
        self._log(["shell", "am", "start", "-a", VIEW_ACTION, "-d", url, "-p", self.store_package])
        target = self._role("store_page")
        if target is not None:
            self._enter(target)

    def package_version_code(self, package: str) -> int | None:
        self._log(["shell", "pm", "list", "packages", "-3"])
        if package == self.store_package:
            return STORE_VER_CODE
        return self._installed.get(package)

    def uninstall(self, package: str) -> None:
        self._log(["shell", "pm", "uninstall", package])
        self._installed.pop(package, None)

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        self._closed = True

    # ---------- служебное ----------

    def _screen_for(self, screen_id: str) -> Screen:
        """Экран по идентификатору, не меняя текущего: нужно для поиска по пакету."""
        stem = self.catalog_dir / screen_id
        xml_path = stem.with_suffix(".xml")
        raw = xml_path.read_text(encoding="utf-8") if xml_path.is_file() else ""
        return ui.make_screen(b"", raw)

    @property
    def current_screen(self) -> str:
        return self._current
