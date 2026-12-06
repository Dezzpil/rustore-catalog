"""Зрительный канал: кадр → текст на локальной модели, без чтения файлов агентом.

Сеть не используется: `vision._post` подменяется моком. Отдельно проверяется
охранка «кадр не уезжает с машины» и пиксельная телеметрия, которая считает
изменения прямо по байтам PNG.
"""

import base64
import io
import urllib.error

import pytest
from PIL import Image

from rustore_catalog.analysis import vision
from rustore_catalog.config import settings


def png(color=(10, 20, 30), size=(240, 120)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def loopback(monkeypatch):
    monkeypatch.setattr(settings, "analysis_vision_enabled", True)
    monkeypatch.setattr(settings, "analysis_vision_base_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "analysis_vision_model", "test-vision")
    monkeypatch.setattr(settings, "analysis_vision_timeout_sec", 30)
    monkeypatch.setattr(settings, "analysis_vision_max_chars", 2000)
    monkeypatch.setattr(settings, "analysis_vision_allow_remote", False)


def test_disabled_channel_returns_null_not_zero(monkeypatch):
    monkeypatch.setattr(settings, "analysis_vision_enabled", False)
    answer = vision.describe(png())
    assert answer.text is None
    assert answer.error == "vision_disabled"


def test_empty_frame_is_not_sent(monkeypatch):
    calls = []
    monkeypatch.setattr(vision, "_post", lambda *a, **k: calls.append(a))
    answer = vision.describe(b"")
    assert answer.error == "frame_empty"
    assert calls == []


def test_remote_endpoint_refused_without_explicit_permission(monkeypatch):
    monkeypatch.setattr(settings, "analysis_vision_base_url", "https://cloud.example/vision")
    calls = []
    monkeypatch.setattr(vision, "_post", lambda *a, **k: calls.append(a))
    answer = vision.describe(png())
    assert answer.error == "vision_endpoint_not_loopback"
    assert calls == []


def test_remote_endpoint_allowed_when_owner_opts_in(monkeypatch):
    monkeypatch.setattr(settings, "analysis_vision_base_url", "https://cloud.example/vision")
    monkeypatch.setattr(settings, "analysis_vision_allow_remote", True)
    sent = {}

    def fake_post(url, payload, timeout):
        sent.update(url=url, payload=payload, timeout=timeout)
        return {"response": "ок"}

    monkeypatch.setattr(vision, "_post", fake_post)
    assert vision.describe(png()).text == "ок"
    assert sent["url"] == "https://cloud.example/vision/api/generate"
    assert base64.b64decode(sent["payload"]["images"][0]) == png()
    assert sent["payload"]["stream"] is False


def test_describe_passes_the_frame_and_returns_text(monkeypatch):
    seen = {}

    def fake_post(url, payload, timeout):
        seen["url"] = url
        seen["model"] = payload["model"]
        seen["prompt"] = payload["prompt"]
        return {"response": "  ИГРАТЬ\nМАГАЗИН  "}

    monkeypatch.setattr(vision, "_post", fake_post)
    answer = vision.describe(png())
    assert answer.text == "ИГРАТЬ\nМАГАЗИН"
    assert answer.error is None
    assert answer.model == "test-vision"
    assert seen["url"] == "http://127.0.0.1:11434/api/generate"
    assert "переписывай" in seen["prompt"]


def test_long_answer_is_cut(monkeypatch):
    monkeypatch.setattr(settings, "analysis_vision_max_chars", 10)
    monkeypatch.setattr(vision, "_post", lambda *a, **k: {"response": "д" * 40})
    assert vision.describe(png()).text == "д" * 10 + "…"


def test_empty_answer_is_reported_as_unknown(monkeypatch):
    monkeypatch.setattr(vision, "_post", lambda *a, **k: {"response": "   "})
    answer = vision.describe(png())
    assert answer.text is None
    assert answer.error == "vision_empty"


@pytest.mark.parametrize("failure", [urllib.error.URLError("отказ"), OSError("таймаут"), ValueError("битый json")])
def test_transport_failure_degrades_to_error(monkeypatch, failure):
    def boom(*args, **kwargs):
        raise failure

    monkeypatch.setattr(vision, "_post", boom)
    answer = vision.describe(png())
    assert answer.text is None
    assert answer.error.startswith("vision_unavailable:")


# ---------- пиксельная телеметрия ----------


def test_pixel_delta_zero_on_identical_frames():
    frame = png()
    assert vision.pixel_delta(frame, frame) == 0.0


def test_pixel_delta_detects_a_changed_screen():
    assert vision.pixel_delta(png((10, 20, 30)), png((220, 210, 200))) > 90.0


def test_pixel_delta_ignores_a_tiny_flicker():
    first = png((100, 100, 100))
    second = Image.open(io.BytesIO(first)).convert("RGB")
    second.putpixel((5, 5), (105, 105, 105))
    buffer = io.BytesIO()
    second.save(buffer, format="PNG")
    assert vision.pixel_delta(first, buffer.getvalue()) == 0.0


@pytest.mark.parametrize("before, after", [(b"", b"x"), (b"x", b""), (b"", b"")])
def test_pixel_delta_needs_two_frames(before, after):
    assert vision.pixel_delta(before, after) is None


def test_pixel_delta_on_a_broken_frame_returns_none():
    assert vision.pixel_delta(b"\x89PNG not really", b"\x89PNG not really") is None
