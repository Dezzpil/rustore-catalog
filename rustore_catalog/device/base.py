"""Типы слоя устройства и исключения.

Драйвер — единственный способ говорить с телефоном. Всё, что выше (`store.py`,
`playctl.py`, фейковый драйвер), работает только через `DeviceDriver`, поэтому
подмена `ANALYSIS_DEVICE_DRIVER=adb|fake` не затрагивает ни один вызов.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Node:
    """Узел из `uiautomator dump`.

    `ancestors` — имена классов предков от корня к узлу, без самого узла:
    по ним коммерческий узел (предок `WebView`/`AdView`/`NativeAd`) отличается
    от обычной кнопки приложения.
    """

    text: str
    desc: str
    resource_id: str
    class_name: str
    package: str
    clickable: bool
    password: bool
    bounds: tuple[int, int, int, int]
    ancestors: tuple[str, ...]


@dataclass(frozen=True)
class Screen:
    """Снимок экрана вместе с иерархией узлов.

    `xml` пустеет, если дамп не снялся: на экране блокировки, на `FLAG_SECURE`
    и на системных диалогах `uiautomator` отвечает `ERROR: null root node`.
    """

    png: bytes
    xml: str
    nodes: tuple[Node, ...]
    texts: tuple[str, ...]
    foreground: str
    width: int
    height: int


@dataclass(frozen=True)
class DeviceState:
    """Состояние устройства для охранок перед установкой."""

    serial: str
    android_release: str
    width: int
    height: int
    density: int
    battery_pct: int
    wifi: bool
    free_mb: int
    locked: bool


class DeviceError(RuntimeError):
    """Любая ошибка слоя устройства."""


class AdbError(DeviceError):
    """Команда adb не выполнилась, отвалилась по таймауту или вернула мусор."""


class PackageNotAllowed(DeviceError):
    """Пакет вне allowlist: слой adb не выпускает такую команду на устройство."""


@runtime_checkable
class DeviceDriver(Protocol):
    """Контракт драйвера: на нём пишутся `playctl.py` и фейковый драйвер."""

    serial: str

    def state(self) -> DeviceState: ...

    def dump(self) -> Screen: ...

    def screenshot(self) -> bytes: ...

    def tap(self, x: int, y: int) -> None: ...

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None: ...

    def drag(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None: ...

    def back(self) -> None: ...

    def home(self) -> None: ...

    def type_text(self, text: str) -> None: ...

    def launch(self, package: str) -> None: ...

    def restart(self, package: str) -> None: ...

    def set_network(self, on: bool) -> dict: ...

    def network_state(self) -> dict: ...

    def open_store_page(self, package: str) -> None: ...

    def package_version_code(self, package: str) -> int | None: ...

    def uninstall(self, package: str) -> None: ...

    def close(self) -> None: ...
