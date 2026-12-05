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
    i = stream.find('"appsResponse":{')
    if i < 0:
        raise ValueError("appsResponse not found")
    resp, _ = _decoder.raw_decode(stream, i + len('"appsResponse":'))
    return {
        "page": resp.get("pageNumber"),
        "page_size": resp.get("pageSize"),
        "total": resp.get("totalElements"),
        "total_pages": resp.get("totalPages"),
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
