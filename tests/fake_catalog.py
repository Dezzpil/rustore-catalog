"""Сборка каталога для фейкового драйвера.

Каталог — это `NNN.png`, `NNN.xml` и `events.jsonl`. Экраны можно задать строкой
XML или именем файла из `tests/fixtures`. Файлы собираются во временный каталог,
чтобы в репозитории не лежали бинарные кадры.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"

# Настоящий PNG в один пиксель: драйвер отдаёт байты, а `playctl` пишет их на диск
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

DEFAULT_DEVICE = {
    "serial": "fake-1",
    "android_release": "14",
    "width": 1080,
    "height": 2400,
    "density": 420,
    "battery_pct": 92,
    "wifi": True,
    "free_mb": 32000,
    "locked": False,
}


def node(
    text: str = "",
    *,
    desc: str = "",
    resource_id: str = "",
    cls: str = "android.widget.TextView",
    package: str = "com.example.tetris",
    clickable: bool = False,
    password: bool = False,
    focused: bool = False,
    bounds: str = "[0,0][1080,100]",
    index: int = 0,
) -> str:
    """Один узел дампа: ровно те атрибуты, которые читает парсер."""
    flag = lambda value: "true" if value else "false"  # noqa: E731
    return (
        f'<node index="{index}" text="{text}" content-desc="{desc}" resource-id="{resource_id}" '
        f'class="{cls}" package="{package}" clickable="{flag(clickable)}" password="{flag(password)}" '
        f'focused="{flag(focused)}" bounds="{bounds}" />'
    )


def hierarchy(*nodes: str) -> str:
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>\n"
        '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>\n"
    )


def build_catalog(directory, screens, device: dict | None = None, png: bytes = PNG_1X1) -> Path:
    """Записать каталог и вернуть путь к нему.

    Каждый экран — словарь с ключом `id` и либо `xml`, либо `fixture`.
    Остальные ключи (`role`, `advance_on`, `next`, `installs`) попадают в
    `events.jsonl` без изменений.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    events = [json.dumps({"device": device or DEFAULT_DEVICE}, ensure_ascii=False)]
    for screen in screens:
        screen_id = screen["id"]
        if screen.get("fixture"):
            xml = (FIXTURES / screen["fixture"]).read_text(encoding="utf-8")
        else:
            xml = screen["xml"]
        (directory / f"{screen_id}.xml").write_text(xml, encoding="utf-8")
        if screen.get("png", True):
            (directory / f"{screen_id}.png").write_bytes(png)
        record = {"screen": screen_id}
        for key in ("role", "advance_on", "next", "installs"):
            if key in screen:
                record[key] = screen[key]
        events.append(json.dumps(record, ensure_ascii=False))
    (directory / "events.jsonl").write_text("\n".join(events) + "\n", encoding="utf-8")
    return directory
