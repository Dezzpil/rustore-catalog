"""Координаты надписей на кадре: tesseract плюс предобработка.

Unity рисует интерфейс сам, `uiautomator` отдаёт один узел `Game view`, а
зрительный канал переписывает текст, но координаты выдумывает: на кадре формы
никнейма «Бабл Квас» модель вернула bounding box x 912..1488 вместо настоящих
1320..1668. Без координат агент жмёт мимо кнопки и сжигает бюджет.

На стилизованном шрифте tesseract слеп без предобработки: обычный запуск на том
же кадре не нашёл ни слова, а порог яркости и режим разреженного текста
(`--psm 11`) дали «ЛАДНО» в правильном месте. Поэтому кадр читается несколькими
вариантами, а слова сливаются по лучшей уверенности.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from difflib import SequenceMatcher
from io import BytesIO

from ..config import settings

# Клетка слияния: одно и то же слово из разных вариантов не должно дублироваться.
MERGE_CELL = 40
# Порог яркости для варианта с порогом: тёмная кнопка со светлым текстом.
BRIGHT_THRESHOLD = 180
MIN_RATIO = 0.72
TIMEOUT_SEC = 30
# Установка без root: `micromamba create -p ~/.local/opt/tesseract/env -c conda-forge tesseract`.
LOCAL_PREFIX = "~/.local/opt/tesseract/env"

_NORMALIZE_RE = re.compile(r"[^0-9A-Za-zА-Яа-яЁё]+")


@dataclass(frozen=True)
class Word:
    text: str
    x: int
    y: int
    w: int
    h: int
    conf: float

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.w // 2, self.y + self.h // 2)


@dataclass(frozen=True)
class Match:
    word: Word
    ratio: float


@dataclass(frozen=True)
class OcrResult:
    words: tuple[Word, ...]
    error: str | None
    width: int = 0
    height: int = 0


def normalize(text: str) -> str:
    """Буквы и цифры в верхнем регистре: OCR дописывает кавычки и скобки."""
    return _NORMALIZE_RE.sub("", text or "").upper()


def parse_tsv(payload: str) -> tuple[Word, ...]:
    """Слова из вывода `tesseract … tsv`; мусорные строки пропускаются."""
    words: list[Word] = []
    for line in payload.splitlines()[1:]:
        fields = line.split("\t")
        if len(fields) < 12:
            continue
        text = fields[11].strip()
        if not text:
            continue
        try:
            conf = float(fields[10])
            left, top, width, height = (int(fields[i]) for i in (6, 7, 8, 9))
        except ValueError:
            continue
        if conf < 0 or width <= 0 or height <= 0:
            continue
        words.append(Word(text=text, x=left, y=top, w=width, h=height, conf=conf))
    return tuple(words)


def _binary() -> str | None:
    """Путь к tesseract: настройка, затем PATH, затем пользовательский каталог без root."""
    candidates = [settings.analysis_tesseract_path]
    if settings.analysis_tesseract_path == "tesseract":
        candidates.append(f"{LOCAL_PREFIX}/bin/tesseract")
    for candidate in candidates:
        expanded = os.path.expanduser(candidate)
        if "/" in expanded:
            if os.path.isfile(expanded):
                return expanded
        else:
            found = shutil.which(expanded)
            if found:
                return found
    return None


def _env(binary: str) -> dict | None:
    prefix = settings.analysis_tessdata_prefix
    if not prefix:
        guess = os.path.join(os.path.dirname(os.path.dirname(binary)), "share", "tessdata")
        prefix = guess if os.path.isdir(guess) else ""
    if not prefix:
        return None
    env = dict(os.environ)
    env["TESSDATA_PREFIX"] = os.path.expanduser(prefix)
    return env


def _variants(png: bytes):
    """Прогоны по одному кадру: как есть и с порогом яркости, в двух режимах сегментации.

    `--psm 11` находит одиночные кнопки, `--psm 3` — плотный текст меню: на кадре
    формы никнейма первый режим дал «ЛАДНО», второй — подсказку поля «Черкани сюда».
    """
    from PIL import Image, ImageOps

    image = Image.open(BytesIO(png)).convert("RGB")
    gray = ImageOps.grayscale(image)
    bright = gray.point(lambda value: 255 if value > BRIGHT_THRESHOLD else 0)
    inverted = gray.point(lambda value: 0 if value > BRIGHT_THRESHOLD else 255)
    for prepared, psm in ((gray, "11"), (gray, "3"), (bright, "11"), (inverted, "11")):
        buffer = BytesIO()
        prepared.save(buffer, format="PNG")
        yield buffer.getvalue(), psm


def _run(binary: str, png: bytes, psm: str) -> tuple[Word, ...]:
    try:
        proc = subprocess.run(
            [binary, "stdin", "stdout", "-l", settings.analysis_tesseract_lang, "--psm", psm, "tsv"],
            input=png,
            capture_output=True,
            env=_env(binary),
            timeout=TIMEOUT_SEC,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ()
    if proc.returncode != 0:
        return ()
    return parse_tsv(proc.stdout.decode("utf-8", "replace"))


def read(png: bytes) -> OcrResult:
    """Все надписи кадра с координатами в пикселях кадра."""
    if not png:
        return OcrResult(words=(), error="кадр пуст")
    binary = _binary()
    if binary is None:
        return OcrResult(words=(), error=f"tesseract не найден: {settings.analysis_tesseract_path}")
    try:
        variants = list(_variants(png))
    except Exception as exc:  # PIL может не найтись или кадр битый
        return OcrResult(words=(), error=f"кадр не подготовлен: {exc}")

    best: dict[tuple[str, int, int], Word] = {}
    for payload, psm in variants:
        for word in _run(binary, payload, psm):
            key = (normalize(word.text), word.x // MERGE_CELL, word.y // MERGE_CELL)
            current = best.get(key)
            if current is None or word.conf > current.conf:
                best[key] = word

    from PIL import Image

    with Image.open(BytesIO(png)) as image:
        width, height = image.size
    return OcrResult(
        words=tuple(sorted(best.values(), key=lambda word: (word.y, word.x))),
        error=None,
        width=width,
        height=height,
    )


def find(words, target: str, *, limit: int = 5, min_ratio: float = MIN_RATIO) -> tuple[Match, ...]:
    """Надписи, похожие на искомую: OCR путает буквы, поэтому сравнение нечёткое."""
    wanted = normalize(target)
    if not wanted:
        return ()
    matches: list[Match] = []
    for word in words:
        got = normalize(word.text)
        if not got:
            continue
        ratio = SequenceMatcher(None, wanted, got).ratio()
        if (wanted in got or got in wanted) and min(len(wanted), len(got)) >= 3:
            ratio = max(ratio, 0.9)
        if ratio >= min_ratio:
            matches.append(Match(word=word, ratio=round(ratio, 3)))
    matches.sort(key=lambda match: (-match.ratio, -match.word.conf))
    return tuple(matches[: max(1, limit)])
