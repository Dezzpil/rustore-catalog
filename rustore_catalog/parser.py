"""Разбор страниц RuStore.

Сайт — Next.js (App Router). Данные страницы лежат в потоке React Server Components,
который вшит в HTML вызовами self.__next_f.push([1, "..."]). Внутри потока — обычные
JSON-объекты: appsResponse на страницах жанров, app на странице игры, categories в меню.
Длинные тексты вынесены в отдельные строки потока вида `4d:T<hex-длина>,<текст>`,
а в объекте на них ссылка "$4d".
"""

import json
import re

_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.S)
_decoder = json.JSONDecoder()


def rsc_stream(html: str) -> str:
    parts = _PUSH_RE.findall(html)
    return "".join(json.loads('"' + p + '"') for p in parts)


def _objects_at(stream: str, marker: str):
    """Все JSON-объекты, начинающиеся с marker (marker должен начинаться с '{' или '[')."""
    start = 0
    while True:
        i = stream.find(marker, start)
        if i < 0:
            return
        try:
            obj, end = _decoder.raw_decode(stream, i)
            yield obj
            start = end
        except json.JSONDecodeError:
            start = i + 1


def resolve_text_ref(stream: str, value):
    """Подставляет текст для ссылок вида "$4d"."""
    if not isinstance(value, str) or not re.fullmatch(r"\$[0-9a-f]+", value):
        return value
    ref = value[1:]
    m = re.search(r"(?:^|\n|\])" + ref + r":T([0-9a-f]+),", stream)
    if not m:
        return None
    length = int(m.group(1), 16)
    tail = stream[m.end():].encode("utf-8")[:length]
    return tail.decode("utf-8", errors="ignore")


def parse_categories(html: str) -> list[dict]:
    stream = rsc_stream(html)
    for i in [m.start() for m in re.finditer(r'"categories":\[\{"category"', stream)]:
        arr, _ = _decoder.raw_decode(stream, i + len('"categories":'))
        return [
            {"source_id": c["category"], "name": c.get("categoryName"), "icon_url": c.get("iconUrl")}
            for c in arr
        ]
    return []


def parse_list_page(html: str) -> dict:
    """Страница жанра: {page, page_size, total, total_pages, apps: [...]}."""
    stream = rsc_stream(html)
    resp, _ = _decode_value(stream, '"appsResponse":')
    if resp is None:
        raise ValueError("appsResponse not found")
    return {
        "page": resp.get("pageNumber"),
        "page_size": resp.get("pageSize"),
        "total": resp.get("totalElements"),
        "total_pages": resp.get("totalPages"),
        "apps": resp.get("content") or [],
    }


def _decode_value(stream: str, key: str, start: int = 0, end: int | None = None):
    """Значение ключа в окне потока: (значение, индекс конца) или (None, -1)."""
    i = stream.find(key, start, len(stream) if end is None else end)
    if i < 0:
        return None, -1
    j = i + len(key)
    while j < len(stream) and stream[j] in " \t\n":
        j += 1
    value, value_end = _decoder.raw_decode(stream, j)
    return value, value_end


def parse_search_page(html: str) -> dict:
    """Страница поиска: {query, page, page_size, total, total_pages, search_query_id, apps}.

    Выдача лежит в объекте `searchResult`, а исходный запрос — в обёртке рядом с ним.
    Пагинация — в пути (`/catalog/search/page-2?query=…`), pageNumber начинается с нуля.
    """
    stream = rsc_stream(html)
    key_at = stream.find('"searchResult":')
    if key_at < 0:
        raise ValueError("searchResult not found")
    resp, resp_end = _decode_value(stream, '"searchResult":', key_at)
    window = 2000
    query, _ = _decode_value(stream, '"query":', resp_end, min(len(stream), resp_end + window))
    if query is None:
        query, _ = _decode_value(stream, '"query":', max(0, key_at - window), key_at)
    return {
        "query": query,
        "page": resp.get("pageNumber"),
        "page_size": resp.get("pageSize"),
        "total": resp.get("totalElements"),
        "total_pages": resp.get("totalPages"),
        "search_query_id": resp.get("searchQueryId"),
        "apps": resp.get("content") or [],
    }


def parse_app_page(html: str, package_name: str) -> dict:
    """Страница игры: полный объект app со ссылками на тексты, подставленными в строки."""
    stream = rsc_stream(html)
    best = None
    for obj in _objects_at(stream, '{"appId":'):
        if obj.get("packageName") != package_name:
            continue
        if "roundedDownloadsText" in obj or "fullDescription" in obj:
            best = obj
            break
    if best is None:
        raise ValueError(f"app object not found for {package_name}")
    for key in ("fullDescription", "whatsNew", "shortDescription"):
        if key in best:
            best[key] = resolve_text_ref(stream, best[key])
    return best


_UNITS = {"тыс": 1_000, "млн": 1_000_000, "млрд": 1_000_000_000}


def parse_downloads(text: str | None) -> dict:
    """Скачивания из текста RuStore.

    «100 тыс +»  -> min=100000, max=None, bucket=100000
    «до 100 тыс» -> min=None,   max=100000, bucket=99999 (строго меньше 100 тыс)
    bucket — единый ключ для сортировки и фильтра «от N»."""
    out = {"min": None, "max": None, "bucket": None}
    if not text:
        return out
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(тыс|млн|млрд)?", text)
    if not m:
        return out
    value = int(float(m.group(1).replace(",", ".")) * _UNITS.get(m.group(2) or "", 1))
    if re.search(r"\bдо\b|менее|меньше", text):
        out.update(max=value, bucket=value - 1)
    else:
        out.update(min=value, bucket=value)
    return out


def card_preview(app: dict) -> dict:
    """Artwork and compact metrics for a store card."""
    prefix = "https://static.rustore.ru/"
    icon = app.get("iconUrl")
    files = sorted(app.get("fileUrls") or [], key=lambda item: item.get("ordinal") or 0)
    shots = [
        {"url": url} for item in files
        if item.get("type") == "SCREENSHOT" and (url := item.get("fileUrl")) and url.startswith(prefix)
    ]
    rating = app.get("rating") or {}
    fields = {
        "icon_url": icon if icon and icon.startswith(prefix) else None,
        "screenshots": shots[:3] or None,
        "monthly_downloads": app.get("monthlyDownloads"),
        "file_size": app.get("fileSize"),
        "age_rating": (app.get("ageRestriction") or {}).get("category"),
        "rating_avg": rating.get("average"),
        "rating_votes": rating.get("votes"),
    }
    return {key: value for key, value in fields.items() if value is not None}



def parse_recommendations(html: str, *, previews: bool = False) -> list[dict] | None:
    """RuStore's card carousel, in the order supplied to the page."""
    stream = rsc_stream(html)
    data, _ = _decode_value(stream, '"appsSimilar":')
    if not isinstance(data, dict) or not isinstance(data.get("apps"), list):
        return None
    apps = data["apps"]
    if any(not isinstance(app, dict) or not app.get("packageName") or not app.get("appName") for app in apps):
        raise ValueError("Неполные данные блока рекомендаций RuStore")
    return [
        {"package": app["packageName"], "name": app["appName"], **({"preview": card_preview(app)} if previews else {})}
        for app in apps
    ]
