"""Зрительный канал разбора: пиксели кадра превращает в текст локальная модель.

Unity рисует интерфейс сам, и `uiautomator` от такой игры отдаёт один узел
`Game view` без единого текста. Прогон №8 это измерил: 9 кадров подряд
побайтово одинаковые, а на экране тем временем лежала главная страница с
кнопками «ИГРАТЬ», «МАГАЗИН», «БОЙЦЫ». Слепой агент жмёт в центр и не понимает,
дошёл ли тап, — бюджет кончается на разведке.

Правила слоя:
  * кадр не покидает машину: endpoint обязан быть loopback, удалённый — только
    с явно включённым `ANALYSIS_VISION_ALLOW_REMOTE`;
  * агент получает текст, а не картинку: `Read` ему по-прежнему запрещён,
    так что боковой двери в файлы владельца не появляется;
  * ответ модели — данные: промпт просит переписать экран, а не что-либо делать.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from io import BytesIO
from urllib.parse import urlparse

from ..config import settings

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

# Сравнение кадров идёт на грубой сетке: цель — «изменилось или нет», а не пиксели.
DELTA_GRID = (120, 54)
DELTA_CHANNEL_THRESHOLD = 24

PROMPT = (
    "Это скриншот экрана Android-телефона с игрой. Перечисли строка за строкой ВЕСЬ "
    "текст, который виден на экране, как он написан. После текста одной строкой опиши, "
    "что это за экран и где находятся кнопки (слева/справа/сверху/снизу). "
    "Ничего не оценивай и не предлагай — только переписывай то, что видишь."
)


class VisionUnavailable(Exception):
    """Канал не работает: выключен, недоступен или кадр пуст."""


@dataclass(frozen=True)
class VisionAnswer:
    text: str | None
    model: str
    latency_ms: int
    error: str | None


def _endpoint_is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def _post(url: str, payload: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - адрес проверен выше
        return json.loads(response.read().decode("utf-8", "replace"))


def describe(png: bytes, *, model: str | None = None, prompt: str = PROMPT) -> VisionAnswer:
    """Переписать экран кадра текстом. Ошибку не поднимает: канал деградирует до `None`."""
    started = time.monotonic()
    name = model or settings.analysis_vision_model
    if not settings.analysis_vision_enabled:
        return VisionAnswer(None, name, 0, "vision_disabled")
    if not png:
        return VisionAnswer(None, name, 0, "frame_empty")
    base = settings.analysis_vision_base_url.rstrip("/")
    if not _endpoint_is_loopback(base) and not settings.analysis_vision_allow_remote:
        return VisionAnswer(None, name, 0, "vision_endpoint_not_loopback")
    payload = {
        "model": name,
        "prompt": prompt,
        "images": [base64.b64encode(png).decode("ascii")],
        "stream": False,
        "options": {"temperature": 0},
    }
    try:
        answer = _post(f"{base}/api/generate", payload, settings.analysis_vision_timeout_sec)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return VisionAnswer(None, name, int((time.monotonic() - started) * 1000), f"vision_unavailable: {reason}")
    text = (answer.get("response") or "").strip()
    limit = settings.analysis_vision_max_chars
    if len(text) > limit:
        text = text[:limit] + "…"
    return VisionAnswer(text or None, name, int((time.monotonic() - started) * 1000), None if text else "vision_empty")


def pixel_delta(before: bytes, after: bytes) -> float | None:
    """Процент изменившихся пикселей между двумя кадрами, 0.0–100.0.

    Нужен, чтобы «тап в мёртвую точку» был измерим без всякой модели: кадры
    F-002…F-010 восьмой задачи отличались друг от друга на ноль, и агент этого не знал.
    """
    if not before or not after:
        return None
    try:
        import numpy as np
        from PIL import Image

        grid = np.asarray(Image.open(BytesIO(before)).convert("RGB").resize(DELTA_GRID), dtype="int16")
        shot = np.asarray(Image.open(BytesIO(after)).convert("RGB").resize(DELTA_GRID), dtype="int16")
    except Exception:  # PIL/numpy могут не найтись или кадр битый — телеметрия не должна ронять сеанс
        return None
    changed = (np.abs(grid - shot).max(axis=2) > DELTA_CHANNEL_THRESHOLD).mean()
    return round(float(changed) * 100.0, 2)
