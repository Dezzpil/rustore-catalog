from pathlib import Path

import pytest

from rustore_catalog import parser

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def app_html():
    return (FIX / "app_page.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def list_html():
    return (FIX / "category_page.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def search_html():
    return (FIX / "search_page.html").read_text(encoding="utf-8")


def test_app_page(app_html):
    app = parser.parse_app_page(app_html, "com.Playgineers.CarOutJam")
    assert app["appName"] == "Безумная парковка!"
    assert app["categories"] == ["puzzle", "casual"]
    assert app["rating"] == {"average": 4.36, "votes": 360}
    assert app["roundedDownloadsText"] == "до 100 тыс"
    assert app["weeklyDownloads"] > 0 and app["monthlyDownloads"] >= app["weeklyDownloads"]
    assert {t["label"] for t in app["seoTags"]} >= {"Автомобили", "Логическая игра"}
    # полное описание вынесено в отдельную строку RSC и должно подставиться целиком
    assert app["fullDescription"].startswith("Безумная парковка — логическая головоломка")
    assert app["fullDescription"].rstrip().endswith("Безумную парковку!")


def test_app_page_wrong_package(app_html):
    with pytest.raises(ValueError):
        parser.parse_app_page(app_html, "no.such.package")


def test_list_page(list_html):
    data = parser.parse_list_page(list_html)
    assert data["page"] == 0 and data["page_size"] == 36
    assert data["total"] > 1000 and data["total_pages"] > 10
    assert len(data["apps"]) == 36
    assert all("packageName" in a for a in data["apps"])


def test_categories(list_html):
    cats = parser.parse_categories(list_html)
    ids = {c["source_id"] for c in cats}
    assert {"puzzle", "action", "boardAndCard", "rolePlaying"} <= ids
    assert next(c for c in cats if c["source_id"] == "puzzle")["name"] == "Головоломки"


def test_search_page(search_html):
    data = parser.parse_search_page(search_html)
    assert data["query"] == "clash"
    assert data["page"] == 0 and data["page_size"] == 36
    assert data["total"] == 235 and data["total_pages"] == 7
    assert data["search_query_id"]
    assert len(data["apps"]) == 36
    assert all(a.get("packageName") for a in data["apps"])
    # выдача смешивает игры и приложения: фильтр по appType — на стороне вызывающего
    types = {a.get("appType") for a in data["apps"]}
    assert "GAMES" in types
    assert types - {"GAMES"}


def test_search_page_without_results(list_html):
    with pytest.raises(ValueError):
        parser.parse_search_page(list_html)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("до 100 тыс", {"min": None, "max": 100_000, "bucket": 99_999}),
        ("100 тыс +", {"min": 100_000, "max": None, "bucket": 100_000}),
        ("1,5 млн +", {"min": 1_500_000, "max": None, "bucket": 1_500_000}),
        ("до 500", {"min": None, "max": 500, "bucket": 499}),
        (None, {"min": None, "max": None, "bucket": None}),
    ],
)
def test_downloads(text, expected):
    assert parser.parse_downloads(text) == expected
