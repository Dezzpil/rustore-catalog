import json

import pytest

from rustore_catalog.fetcher import NotFound
from rustore_catalog.gap import gp, rustore


def rsc_html(*payloads: dict) -> str:
    """Минимальная страница Next.js: полезная нагрузка в потоке RSC."""
    parts = []
    for payload in payloads:
        text = json.dumps(payload, ensure_ascii=False)
        inner = json.dumps(text, ensure_ascii=False)[1:-1]
        parts.append(f'<script>self.__next_f.push([1,"{inner}"])</script>')
    return "".join(parts)


class FakeFetcher:
    def __init__(self, pages: dict[str, str], missing: set[str] | None = None):
        self.pages = pages
        self.missing = missing or set()
        self.requested: list[str] = []

    def get(self, path: str) -> str:
        self.requested.append(path)
        if path in self.missing:
            raise NotFound(path)
        return self.pages[path]

    def close(self):
        pass


class FakeResponse:
    def __init__(self, status_code: int, text: str):
        self.status_code = status_code
        self.text = text


class FakeHttpClient:
    def __init__(self, responses: dict[str, FakeResponse]):
        self.responses = responses
        self.requested: list[str] = []

    def get(self, url: str) -> FakeResponse:
        self.requested.append(url)
        return self.responses.get(url, FakeResponse(404, ""))


def search_payload(page: int, total_pages: int, apps: list[dict]) -> dict:
    return {
        "query": "match",
        "isTrend": False,
        "searchResult": {
            "content": apps,
            "pageNumber": page,
            "pageSize": 2,
            "searchQueryId": "abc123",
            "totalElements": 3,
            "totalPages": total_pages,
        },
    }


def app_entry(pkg: str, app_type: str = "GAMES") -> dict:
    return {
        "packageName": pkg,
        "appName": pkg,
        "companyName": "Издатель",
        "appType": app_type,
        "appCategories": [{"id": "puzzle", "name": "Головоломки"}],
        "downloads": "100 тыс +",
        "averageUserRating": 4.5,
        "totalRatings": 120,
        "price": 0,
    }


# ---------- Google Play ----------

def test_extract_ids_keeps_order_and_dedupes():
    html = (
        '<a href="/store/apps/details?id=com.b">b</a>'
        '<a href="/store/apps/details?id=com.a">a</a>'
        '<a href="/store/apps/details?id=com.b">b again</a>'
    )
    assert gp.extract_ids(html) == ["com.b", "com.a"]


def test_normalize_card_drops_real_installs():
    card = {
        "appId": "com.x",
        "title": "X",
        "installs": "500\xa0000\xa0000+",
        "minInstalls": 500_000_000,
        "realInstalls": 887_742_860,
        "ratings": 61_103_306,
        "score": 4.1,
        "offersIAP": True,
        "adSupported": False,
        "updated": 1794504010,
        "released": "30 сент. 2013\u202fг.",
    }
    out = gp.normalize_card(card)
    assert out["app_id"] == "com.x"
    assert out["installs_text"] == "500\xa0000\xa0000+"
    assert out["installs_min"] == 500_000_000
    assert out["ratings"] == 61_103_306
    assert out["released_raw"] == "30 сент. 2013\u202fг."
    assert "real_installs" not in out
    assert "realInstalls" not in out


def test_discover_records_source_and_position():
    genre_url = "https://play.google.com/store/apps/category/GAME_PUZZLE?hl=ru&gl=ru"
    hub_url = "https://play.google.com/store/games?hl=ru&gl=ru"
    client = FakeHttpClient({
        genre_url: FakeResponse(200, '<a href="/store/apps/details?id=com.a"></a>'
                                     '<a href="/store/apps/details?id=com.b"></a>'),
        hub_url: FakeResponse(200, '<a href="/store/apps/details?id=com.b"></a>'
                                   '<a href="/store/apps/details?id=com.c"></a>'),
    })
    found = gp.discover(genres=["GAME_PUZZLE"], hubs=True, client=client)
    by_id = {f["app_id"]: f for f in found}
    assert set(by_id) == {"com.a", "com.b", "com.c"}
    # повтор в хабе не переписывает источник: первый источник остаётся главным
    assert by_id["com.b"]["source_kind"] == "genre_page"
    assert by_id["com.b"]["source_ref"] == "GAME_PUZZLE"
    assert by_id["com.b"]["position"] == 2
    assert by_id["com.c"]["source_kind"] == "hub"
    assert by_id["com.c"]["position"] == 2


def test_discover_skips_unavailable_sources():
    client = FakeHttpClient({})
    assert gp.discover(genres=["GAME_FAMILY"], hubs=False, client=client) == []


# ---------- RuStore ----------

def test_search_collects_games_across_pages():
    page1 = rsc_html(search_payload(0, 2, [app_entry("com.a"), app_entry("com.app", "MAIN")]))
    page2 = rsc_html(search_payload(1, 2, [app_entry("com.c"), app_entry("com.a")]))
    fetcher = FakeFetcher({
        "/catalog/search?query=match": page1,
        "/catalog/search/page-2?query=match": page2,
    })
    client = rustore.RuStoreClient(fetcher)

    found = client.search("match", max_pages=2)

    assert [f["package_name"] for f in found] == ["com.a", "com.c"]
    assert found[0]["search_page"] == 1 and found[0]["search_position"] == 1
    assert found[1]["search_page"] == 2 and found[1]["search_position"] == 1
    assert fetcher.requested == [
        "/catalog/search?query=match",
        "/catalog/search/page-2?query=match",
    ]


def test_search_respects_max_pages_and_keeps_non_games_on_request():
    page1 = rsc_html(search_payload(0, 2, [app_entry("com.a"), app_entry("com.app", "MAIN")]))
    fetcher = FakeFetcher({"/catalog/search?query=match": page1})
    client = rustore.RuStoreClient(fetcher)

    assert [f["package_name"] for f in client.search("match", max_pages=1)] == ["com.a"]
    assert [f["package_name"] for f in client.search("match", max_pages=1, games_only=False)] == [
        "com.a", "com.app",
    ]


def test_search_stops_after_last_page():
    page1 = rsc_html(search_payload(0, 1, [app_entry("com.a")]))
    fetcher = FakeFetcher({"/catalog/search?query=match": page1})
    client = rustore.RuStoreClient(fetcher)

    assert [f["package_name"] for f in client.search("match", max_pages=5)] == ["com.a"]
    assert fetcher.requested == ["/catalog/search?query=match"]


def test_search_page_rejects_zero_page():
    client = rustore.RuStoreClient(FakeFetcher({}))
    with pytest.raises(ValueError):
        client.search_page("match", page=0)


def test_category_page_uses_paginated_genre_path():
    data = search_payload(1, 3, [app_entry("com.a")])["searchResult"]
    fetcher = FakeFetcher({"/catalog/games/puzzle/page-2": rsc_html({"appsResponse": data})})
    client = rustore.RuStoreClient(fetcher)

    result = client.category_page("puzzle", 2)

    assert result["page"] == 1
    assert result["total_pages"] == 3
    assert result["apps"][0]["packageName"] == "com.a"
    with pytest.raises(ValueError):
        client.category_page("puzzle", 0)


def test_card_returns_none_when_page_missing():
    fetcher = FakeFetcher({}, missing={"/catalog/app/com.gone"})
    client = rustore.RuStoreClient(fetcher)
    assert client.card("com.gone") is None


def test_card_parses_app_page():
    html = rsc_html({
        "appId": 123,
        "packageName": "com.x",
        "appName": "Игра",
        "roundedDownloadsText": "до 100 тыс",
        "categories": ["puzzle"],
    })
    client = rustore.RuStoreClient(FakeFetcher({"/catalog/app/com.x": html}))
    app = client.card("com.x")
    assert app["appName"] == "Игра"
    assert app["roundedDownloadsText"] == "до 100 тыс"
