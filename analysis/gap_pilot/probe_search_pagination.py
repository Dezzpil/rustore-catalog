"""Пилот этапа 0: разбор выдачи поиска RuStore и пагинации.

Страница /catalog/search?query=… содержит объект с content, searchQueryId,
pageNumber, pageSize, totalElements, totalPages. Нужно:
  * вытащить объект целиком, а не считать packageName по всей странице;
  * понять, как листать страницы;
  * понять, можно ли ограничить выдачу играми.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.fetcher import FetchError, Fetcher, NotFound  # noqa: E402

_decoder = json.JSONDecoder()

PAGINATION = [
    "/catalog/search?query=clash",
    "/catalog/search?query=clash&page=2",
    "/catalog/search?query=clash&pageNumber=2",
    "/catalog/search/page-2?query=clash",
    "/catalog/search/games?query=clash",
    "/catalog/search/games/page-2?query=clash",
    "/catalog/search?query=clash&appType=GAMES",
    "/catalog/search?query=clash&type=games",
]

TAG_PAGINATION = [
    "/catalog/tag/golovolomki-1",
    "/catalog/tag/golovolomki-1/page-2",
]


def extract_listing(html: str) -> tuple[dict | None, str]:
    """Ищем объект выдачи вперёд по потоку: он начинается с {"content":…}.

    Возвращает объект и текст перед ним — по нему видно, каким ключом он обёрнут.
    """
    stream = parser.rsc_stream(html)
    for m in re.finditer(r'\{"content":', stream):
        try:
            obj, _ = _decoder.raw_decode(stream, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and ("totalElements" in obj or "searchQueryId" in obj):
            return obj, stream[max(0, m.start() - 120):m.start()]
    return None, ""


def describe(path: str, obj: dict | None, prefix: str = "") -> None:
    if obj is None:
        print(f"  {path}: объект выдачи не найден")
        return
    if prefix:
        print(f"    перед объектом: …{prefix.strip()}…")
    content = obj.get("content") or []
    keys = sorted(obj.keys())
    apps = [c for c in content if isinstance(c, dict) and c.get("packageName")]
    print(
        f"  {path}: page={obj.get('pageNumber')} size={obj.get('pageSize')} "
        f"total={obj.get('totalElements')} pages={obj.get('totalPages')} "
        f"content={len(content)} apps={len(apps)}"
    )
    print(f"    ключи объекта: {keys}")
    if apps:
        first = apps[0]
        print(f"    первое приложение: pkg={first.get('packageName')!r} name={first.get('appName')!r} "
              f"cat={first.get('appCategories')!r}")
        print(f"    поля приложения: {sorted(first.keys())[:25]}")


def main() -> None:
    fetcher = Fetcher()
    try:
        print("=== пагинация поиска ===")
        for path in PAGINATION:
            try:
                html = fetcher.get(path)
            except NotFound:
                print(f"  {path}: 404")
                continue
            except FetchError as e:
                print(f"  {path}: ошибка {e}")
                continue
            obj, prefix = extract_listing(html)
            describe(path, obj, prefix)

        print("\n=== пагинация тематики ===")
        for path in TAG_PAGINATION:
            try:
                html = fetcher.get(path)
            except (NotFound, FetchError) as e:
                print(f"  {path}: {type(e).__name__} {e}")
                continue
            obj, prefix = extract_listing(html)
            describe(path, obj, prefix)
    finally:
        fetcher.close()
        print("\nстатистика:", fetcher.stats)


if __name__ == "__main__":
    main()
