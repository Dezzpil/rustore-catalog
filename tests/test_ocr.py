"""Координаты надписей на кадре: разбор вывода tesseract и нечёткий поиск.

Живой tesseract в тестах не вызывается: проверяются разбор его вывода, слияние
вариантов предобработки и поиск надписи. Что кадр читается настоящим бинарником,
проверено на кадрах прогонов вручную.
"""

from __future__ import annotations

from rustore_catalog.analysis import ocr
from rustore_catalog.config import settings
from tests.fake_catalog import PNG_1X1

HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


def row(left: int, top: int, width: int, height: int, conf: float, text: str) -> str:
    return f"5\t1\t1\t1\t1\t1\t{left}\t{top}\t{width}\t{height}\t{conf}\t{text}"


def tsv(*rows: str) -> str:
    return "\n".join([HEADER, *rows]) + "\n"


def test_parse_tsv_reads_words_with_coordinates():
    words = ocr.parse_tsv(tsv(row(1320, 500, 348, 60, 96.5, "ЛАДНО")))

    assert len(words) == 1
    word = words[0]
    assert (word.text, word.x, word.y, word.w, word.h) == ("ЛАДНО", 1320, 500, 348, 60)
    assert word.conf == 96.5
    assert word.center == (1494, 530)


def test_parse_tsv_skips_junk():
    payload = tsv(
        row(10, 20, 30, 40, 80.0, "Слово"),
        "5\t1\t1\t1\t1\t1\t10\t20\t30",  # обрезанная строка
        row(10, 20, 30, 40, 80.0, "   "),  # пустой текст
        row(10, 20, 30, 40, -1, "минус"),  # tesseract так помечает не-слово
        row(10, 20, 0, 40, 80.0, "нулевая"),  # вырожденная ширина
        row("мусор", 20, 30, 40, 80.0, "числа"),  # не числа
    )

    assert [word.text for word in ocr.parse_tsv(payload)] == ["Слово"]


def test_parse_tsv_on_empty_payload():
    assert ocr.parse_tsv("") == ()
    assert ocr.parse_tsv(HEADER) == ()


def test_normalize_keeps_letters_and_digits_only():
    assert ocr.normalize("«Квас!»") == "КВАС"
    assert ocr.normalize("Черкани сюда") == "ЧЕРКАНИСЮДА"
    assert ocr.normalize("Уровень 8") == "УРОВЕНЬ8"
    assert ocr.normalize("") == ""
    assert ocr.normalize(None) == ""


def test_find_returns_exact_match_first():
    words = (
        ocr.Word("ЛАДНО", 1320, 500, 348, 60, 96.0),
        ocr.Word("ЛАДНО", 100, 500, 348, 60, 40.0),
        ocr.Word("МАГАЗИН", 100, 800, 300, 60, 99.0),
    )

    matches = ocr.find(words, "ЛАДНО")

    assert matches[0].ratio == 1.0
    assert matches[0].word.conf == 96.0
    assert all(match.word.text != "МАГАЗИН" for match in matches)


def test_find_tolerates_ocr_noise():
    words = (ocr.Word("ЛАДН0", 1320, 500, 348, 60, 70.0),)

    matches = ocr.find(words, "ЛАДНО")

    assert len(matches) == 1
    assert matches[0].ratio < 1.0


def test_find_boosts_substring_of_a_longer_label():
    words = (ocr.Word("ИГРАТЬ", 240, 1200, 600, 160, 90.0),)

    matches = ocr.find(words, "ИГРА")

    assert matches and matches[0].ratio >= 0.9


def test_find_respects_limit_and_empty_target():
    words = tuple(ocr.Word("ЛАДНО", 100 * i, 500, 50, 20, 90.0) for i in range(4))

    assert len(ocr.find(words, "ЛАДНО", limit=2)) == 2
    assert ocr.find(words, "") == ()
    assert ocr.find((), "ЛАДНО") == ()


def test_read_merges_variants_by_cell_keeping_best_confidence(monkeypatch):
    seen: list[str] = []

    def fake_run(binary, png, psm):
        seen.append(psm)
        if len(seen) == 1:
            return (ocr.Word("ЛАДНО", 1320, 500, 348, 60, 71.0),)
        return (
            ocr.Word("ЛАДНО", 1325, 505, 348, 60, 96.0),
            ocr.Word("Черкани", 800, 500, 300, 40, 80.0),
        )

    monkeypatch.setattr(ocr, "_binary", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(ocr, "_run", fake_run)

    result = ocr.read(PNG_1X1)

    assert result.error is None
    assert (result.width, result.height) == (1, 1)
    assert seen == ["11", "3", "11", "11"]  # четыре варианта предобработки
    assert [(word.text, word.conf) for word in result.words] == [("Черкани", 80.0), ("ЛАДНО", 96.0)]


def test_read_without_binary_reports_error(monkeypatch):
    monkeypatch.setattr(settings, "analysis_tesseract_path", "/нет/такого/tesseract")

    result = ocr.read(PNG_1X1)

    assert result.words == ()
    assert "tesseract не найден" in (result.error or "")


def test_read_on_empty_and_broken_frame(monkeypatch):
    monkeypatch.setattr(ocr, "_binary", lambda: "/usr/bin/tesseract")

    assert ocr.read(b"").error == "кадр пуст"
    assert (ocr.read(b"not a png").error or "").startswith("кадр не подготовлен")
