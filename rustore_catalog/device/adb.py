"""Единственное место, где вызывается `adb`.

Правила слоя:
  * каждый argv собирается списком, без shell-интерполяции;
  * каждая команда пишется полным argv в `var/analysis/<job>/adb.log`
    (имя job — из env `PLAYCTL_JOB_ID`); не записалось — команда не выполняется;
  * allowlist пакетов держит этот слой, а не промпт: `am start`, `monkey`,
    `input`, `pm uninstall` вне `{job_package, ANALYSIS_STORE_PACKAGE,
    com.android.systemui}` дают `PackageNotAllowed`.

Команда `input` пакета не несёт — только координаты и текст, поэтому allowlist
к ней неприменим; отказ набирать текст при активном сторе и при фокусе на узле
с `password="true"` держит `playctl`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from ..analysis.paths import ensure_private
from ..config import settings
from . import ui
from .base import AdbError, DeviceState, PackageNotAllowed, Screen

log = logging.getLogger(__name__)

SYSTEMUI_PACKAGE = "com.android.systemui"
STORE_PAGE_HOST = "apps.rustore.ru"
STORE_PAGE_URL = "https://apps.rustore.ru/app/{package}"
LAUNCHER_CATEGORY = "android.intent.category.LAUNCHER"
VIEW_ACTION = "android.intent.action.VIEW"

DEFAULT_TIMEOUT = 30.0
DUMP_TIMEOUT = 60.0

KEYCODE_HOME = 3
KEYCODE_BACK = 4

# Перетаскивание через интерполированные motionevent: один DOWN, несколько MOVE, один UP.
DRAG_STEPS = 6
DRAG_MIN_STEP_SEC = 0.02
DRAG_DOWN_SEC = 0.15
DRAG_UP_SEC = 0.2

_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")
_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_VERSION_CODE_RE = re.compile(r"versionCode=(\d+)")
_OVERRIDE_SIZE_RE = re.compile(r"Override size:\s*(\d+)x(\d+)")
_PHYSICAL_SIZE_RE = re.compile(r"Physical size:\s*(\d+)x(\d+)")
_CUR_SIZE_RE = re.compile(r"\bcur=(\d+)x(\d+)")
_OVERRIDE_DENSITY_RE = re.compile(r"Override density:\s*(\d+)")
_PHYSICAL_DENSITY_RE = re.compile(r"Physical density:\s*(\d+)")
_BATTERY_LEVEL_RE = re.compile(r"^\s*level:\s*(\d+)", re.MULTILINE)
_LOCKSCREEN_RE = re.compile(r"m(?:Showing|Dreaming)Lockscreen=true")
_ACTIVE_NETWORK_RE = re.compile(r"Active default network:\s*(.*)$", re.MULTILINE)
_FOCUS_RE = re.compile(r"mCurrentFocus=Window\{[^}]*\s([A-Za-z0-9_.]+)/")
_DF_ROW_RE = re.compile(r"^\s*(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)%\s+(\S+)\s*$", re.MULTILINE)

_PACKAGE_FLAGS = ("-p", "--package")
_PM_VERBS = ("uninstall", "clear", "path", "install")
_AM_VERBS = ("force-stop", "kill", "start")


def _default_log_path() -> Path:
    """`var/analysis/<job>/adb.log`; без `PLAYCTL_JOB_ID` — каталог `adhoc`."""
    job = re.sub(r"[^A-Za-z0-9_.-]", "_", os.environ.get("PLAYCTL_JOB_ID", "").strip()) or "adhoc"
    return Path(settings.analysis_session_dir) / job / "adb.log"


class AdbDriver:
    """Драйвер устройства поверх `adb -s <serial>`."""

    def __init__(
        self,
        serial: str,
        job_package: str,
        *,
        adb_path: str | None = None,
        log_path: Path | None = None,
    ) -> None:
        if not _SERIAL_RE.match(serial or ""):
            raise AdbError(f"недопустимый серийный номер устройства: {serial!r}")
        self.serial = serial
        self.job_package = job_package
        self.adb_path = adb_path or settings.analysis_adb_path
        self.log_path = Path(log_path) if log_path is not None else _default_log_path()
        self._log_fh = None
        self._closed = False
        self._size: tuple[int, int] | None = None
        self._check_package(job_package)

    # ---------- allowlist ----------

    def _allowed(self) -> set[str]:
        return {self.job_package, settings.analysis_store_package, SYSTEMUI_PACKAGE}

    def _check_package(self, package: str) -> None:
        if not _PACKAGE_RE.match(package or ""):
            raise PackageNotAllowed(f"недопустимое имя пакета: {package!r}")
        if package not in self._allowed():
            raise PackageNotAllowed(f"пакет вне allowlist: {package}")

    def _guard_args(self, args: list[str]) -> None:
        """Вторая линия защиты: проверяет пакеты прямо в готовом argv."""
        if not args:
            return
        for index, token in enumerate(args):
            if token in _PACKAGE_FLAGS and index + 1 < len(args):
                self._check_package(args[index + 1])
        body = args[1:] if args[0] in ("shell", "exec-out") else args
        if len(body) < 3 or body[0] not in ("pm", "am", "dumpsys"):
            return
        head, verb, tail = body[0], body[1], body[-1]
        if (head == "pm" and verb in _PM_VERBS) or (head == "am" and verb in _AM_VERBS):
            if _PACKAGE_RE.match(tail):
                self._check_package(tail)
            elif "/" in tail and _PACKAGE_RE.match(tail.split("/", 1)[0]):
                self._check_package(tail.split("/", 1)[0])
        elif head == "dumpsys" and verb == "package" and _PACKAGE_RE.match(tail):
            self._check_package(tail)

    # ---------- журнал argv ----------

    def _handle(self):
        if self._log_fh is None:
            try:
                ensure_private(self.log_path.parent)
                self._log_fh = self.log_path.open("a", encoding="utf-8")
            except OSError as exc:
                raise AdbError(f"не удалось открыть {self.log_path}: {exc}") from exc
        return self._log_fh

    def _write_log(self, argv: list[str], **extra) -> None:
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "argv": argv}
        record.update(extra)
        try:
            handle = self._handle()
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
        except OSError as exc:
            raise AdbError(f"не удалось записать argv в {self.log_path}: {exc}") from exc

    # ---------- запуск adb ----------

    def _exec(
        self,
        args: list[str],
        *,
        timeout: float = DEFAULT_TIMEOUT,
        binary: bool = False,
        check: bool = True,
    ):
        if self._closed:
            raise AdbError("драйвер закрыт")
        argv = [self.adb_path, "-s", self.serial, *args]
        self._guard_args(args)
        self._write_log(argv)
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self._write_log(argv, error=f"{type(exc).__name__}: {exc}")
            raise AdbError(f"adb не выполнил {args!r}: {exc}") from exc
        stdout = proc.stdout or b""
        stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
        if proc.returncode != 0:
            self._write_log(argv, rc=proc.returncode, stderr=stderr[:500])
            if check:
                raise AdbError(f"adb вернул {proc.returncode} на {args!r}: {stderr[:200]}")
        return stdout if binary else stdout.decode("utf-8", "replace")

    # ---------- состояние ----------

    def _screen_size(self) -> tuple[int, int]:
        """Текущая геометрия экрана, а не физическая.

        `wm size` отвечает портретные 1080×2400, даже когда Unity повёрнул экран в
        2400×1080: тап по y=2000 уходит за край, adb возвращает 0, а игра ничего не
        заметила. Первый живой прогон на «Бабл Квас» истрачил бюджет именно так.
        """
        out = self._exec(["shell", "dumpsys", "window", "displays"], check=False)
        match = _CUR_SIZE_RE.search(out)
        if match:
            return int(match.group(1)), int(match.group(2))
        out = self._exec(["shell", "wm", "size"])
        match = _OVERRIDE_SIZE_RE.search(out) or _PHYSICAL_SIZE_RE.search(out)
        if not match:
            raise AdbError(f"не удалось разобрать `wm size`: {out[:200]!r}")
        return int(match.group(1)), int(match.group(2))

    def _density(self) -> int:
        out = self._exec(["shell", "wm", "density"])
        match = _OVERRIDE_DENSITY_RE.search(out) or _PHYSICAL_DENSITY_RE.search(out)
        if not match:
            raise AdbError(f"не удалось разобрать `wm density`: {out[:200]!r}")
        return int(match.group(1))

    def _battery_pct(self) -> int:
        out = self._exec(["shell", "dumpsys", "battery"])
        match = _BATTERY_LEVEL_RE.search(out)
        if not match:
            raise AdbError(f"не удалось разобрать `dumpsys battery`: {out[:200]!r}")
        return int(match.group(1))

    def _wifi_on(self) -> bool:
        return self._exec(["shell", "settings", "get", "global", "wifi_on"]).strip() == "1"

    def _free_mb(self) -> int:
        out = self._exec(["shell", "df", "-k", "/data"])
        for match in _DF_ROW_RE.finditer(out):
            if match.group(6).startswith("/data"):
                return int(match.group(4)) // 1024
        raise AdbError(f"не удалось разобрать `df -k /data`: {out[:200]!r}")

    def _locked(self) -> bool:
        out = self._exec(["shell", "dumpsys", "window", "policy"])
        return bool(_LOCKSCREEN_RE.search(out))

    def state(self) -> DeviceState:
        online = self._exec(["get-state"]).strip()
        if online != "device":
            raise AdbError(f"устройство {self.serial} недоступно: {online or 'нет ответа'}")
        width, height = self._screen_size()
        density = self._density()
        battery_pct = self._battery_pct()
        wifi = self._wifi_on()
        free_mb = self._free_mb()
        android_release = self._exec(["shell", "getprop", "ro.build.version.release"]).strip()
        locked = self._locked()
        self._size = (width, height)
        return DeviceState(
            serial=self.serial,
            android_release=android_release,
            width=width,
            height=height,
            density=density,
            battery_pct=battery_pct,
            wifi=wifi,
            free_mb=free_mb,
            locked=locked,
        )

    # ---------- экран ----------

    def _size_or_fetch(self) -> tuple[int, int]:
        # Геометрию перемеряем на каждом дампе: игра доворачивает экран в процессе,
        # и кэш с портретом снова начал бы тапать мимо.
        self._size = self._screen_size()
        return self._size

    def _focused_package(self) -> str:
        try:
            out = self._exec(["shell", "dumpsys", "window"], check=False)
        except AdbError:
            return ""
        match = _FOCUS_RE.search(out)
        return match.group(1) if match else ""

    def dump(self) -> Screen:
        try:
            raw = self._exec(["exec-out", "uiautomator", "dump", "/dev/tty"], timeout=DUMP_TIMEOUT, check=False)
        except AdbError as exc:
            log.warning("дамп %s не снят: %s", self.serial, exc)
            raw = ""
        try:
            png = self._exec(["exec-out", "screencap", "-p"], timeout=DUMP_TIMEOUT, binary=True, check=False)
        except AdbError as exc:
            log.warning("кадр %s не снят: %s", self.serial, exc)
            png = b""
        nodes = ui.parse_dump(raw)
        foreground = ui.foreground_package(nodes) or self._focused_package()
        width, height = self._size_or_fetch()
        return ui.make_screen(png, raw, foreground=foreground, width=width, height=height)

    def screenshot(self) -> bytes:
        try:
            return self._exec(["exec-out", "screencap", "-p"], timeout=DUMP_TIMEOUT, binary=True, check=False)
        except AdbError as exc:
            log.warning("кадр %s не снят: %s", self.serial, exc)
            return b""

    # ---------- ввод ----------

    @staticmethod
    def _coord(value: int) -> str:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"координата должна быть целым числом: {value!r}")
        if value < 0:
            raise ValueError(f"отрицательная координата: {value}")
        return str(value)

    def tap(self, x: int, y: int) -> None:
        self._exec(["shell", "input", "tap", self._coord(x), self._coord(y)])

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
        if isinstance(ms, bool) or not isinstance(ms, int) or ms <= 0:
            raise ValueError(f"длительность свайпа должна быть положительным числом: {ms!r}")
        self._exec(
            [
                "shell",
                "input",
                "swipe",
                self._coord(x1),
                self._coord(y1),
                self._coord(x2),
                self._coord(y2),
                str(ms),
            ]
        )

    def drag(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
        if isinstance(ms, bool) or not isinstance(ms, int) or ms <= 0:
            raise ValueError(f"длительность перетаскивания должна быть положительным числом: {ms!r}")
        step_sec = max(DRAG_MIN_STEP_SEC, ms / 1000.0 / DRAG_STEPS)
        self._exec(["shell", "input", "motionevent", "DOWN", self._coord(x1), self._coord(y1)])
        time.sleep(DRAG_DOWN_SEC)
        for step in range(1, DRAG_STEPS + 1):
            x = x1 + (x2 - x1) * step // DRAG_STEPS
            y = y1 + (y2 - y1) * step // DRAG_STEPS
            self._exec(["shell", "input", "motionevent", "MOVE", self._coord(x), self._coord(y)])
            time.sleep(step_sec)
        time.sleep(DRAG_UP_SEC)
        self._exec(["shell", "input", "motionevent", "UP", self._coord(x2), self._coord(y2)])

    def back(self) -> None:
        self._exec(["shell", "input", "keyevent", str(KEYCODE_BACK)])

    def home(self) -> None:
        self._exec(["shell", "input", "keyevent", str(KEYCODE_HOME)])

    def type_text(self, text: str) -> None:
        if not text:
            return
        if any(ord(char) < 32 for char in text):
            raise ValueError("текст с управляющими символами набрать нельзя")
        self._exec(["shell", "input", "text", text])

    # ---------- пакеты ----------

    def launch(self, package: str) -> None:
        self._check_package(package)
        self._exec(["shell", "monkey", "-p", package, "-c", LAUNCHER_CATEGORY, "1"])

    def restart(self, package: str) -> None:
        """Перезапуск процесса игры: проверка сохранения прогресса без потери данных.

        `force-stop` убивает процесс, но не трогает хранилище приложения — в отличие
        от `pm clear`, который стёр бы прогресс владельца.
        """
        self._check_package(package)
        self._exec(["shell", "am", "force-stop", package])
        self._exec(["shell", "monkey", "-p", package, "-c", LAUNCHER_CATEGORY, "1"])

    def set_network(self, on: bool) -> dict:
        """Wi-Fi и мобильные данные вместе: «играем без сети» и обратно.

        Значение не в том, что показала команда, а в том, что осталось на экране
        телефона после неё: на One UI `svc data disable` отдаёт 0 и не двигает
        `mobile_data`, поэтому «сеть выключена» без замера — это правдоподобная
        ложь, на которой агент пишет офлайн-проверку там, где игра была онлайн.
        Возвращает замеры до и после; воркер по ним же восстанавливает сеть.
        """
        before = self.network_state()
        for group, value in (("wifi", on), ("data", on)):
            self._exec(["shell", "svc", group, "enable" if on else "disable"], check=False)
        after = self.network_state()
        down = after["active_network"] is None
        return {"before": before, "after": after, "effective": down == (not on)}

    def network_state(self) -> dict:
        wifi = self._wifi_on()
        mobile = self._exec(
            ["shell", "settings", "get", "global", "mobile_data"], check=False
        ).strip() == "1"
        return {"wifi": wifi, "mobile_data": mobile, "active_network": self._active_network()}

    def _active_network(self) -> str | None:
        """Идентификатор активного транспорта; `None` — связи реально нет.

        `dumpsys connectivity` отвечает `Active default network: none`, когда ни один
        интерфейс не несёт трафик. Это единственный честный ответ на вопрос «офлайн
        или нет»: переключатели могут быть выключены, а маршрут — остаться.
        """
        out = self._exec(
            ["shell", "dumpsys", "connectivity", "|", "grep", "-m1", "Active default network"],
            check=False,
        )
        match = _ACTIVE_NETWORK_RE.search(out)
        if not match:
            return None
        value = match.group(1).strip()
        return None if value in ("", "none") else value

    def open_store_page(self, package: str) -> None:
        self._check_package(package)
        url = STORE_PAGE_URL.format(package=package)
        host = urlparse(url).hostname or ""
        if host not in settings.analysis_allowed_hosts:
            raise AdbError(f"хост {host} вне ANALYSIS_ALLOWED_HOSTS")
        self._check_package(settings.analysis_store_package)
        # Живой клиент стора глотает ссылку: `am start` отдаёт её текущему окну
        # («intent has been delivered to currently running top-most instance»), и
        # страница игры не открывается — остаётся домашняя. Остановленный клиент
        # обрабатывает ссылку с нуля и открывает нужную страницу.
        self._exec(
            ["shell", "am", "force-stop", settings.analysis_store_package],
            check=False,
        )
        self._exec(["shell", "am", "start", "-a", VIEW_ACTION, "-d", url, "-p", settings.analysis_store_package])

    def package_version_code(self, package: str) -> int | None:
        self._check_package(package)
        listing = self._exec(["shell", "pm", "list", "packages", "-3"])
        installed = {
            line.strip().removeprefix("package:")
            for line in listing.splitlines()
            if line.strip().startswith("package:")
        }
        if package not in installed:
            # Клиент стора может стоять как системное приложение и не попасть в `-3`.
            path = self._exec(["shell", "pm", "path", package], check=False)
            if "package:" not in path:
                return None
        dump = self._exec(["shell", "dumpsys", "package", package])
        match = _VERSION_CODE_RE.search(dump)
        return int(match.group(1)) if match else None

    def uninstall(self, package: str) -> None:
        self._check_package(package)
        self._exec(["shell", "pm", "uninstall", package])

    def close(self) -> None:
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except OSError:
                pass
            self._log_fh = None
        self._closed = True
