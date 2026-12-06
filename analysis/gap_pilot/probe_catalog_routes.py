"""Пилот этапа 0: маршруты с префиксом /catalog и разбор страницы поиска.

Бандл описывает маршруты без префикса, а сайт отдаёт их из /catalog.
Проверяем тематики, фильтр по тематике, разработчика и то, чем на самом деле
является /catalog/search.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.fetcher import FetchError, Fetcher, NotFound  # noqa: E402

PKG = "com.supercell.clashofclans"
DEV = "bjg5z5"

PATHS = [
    "/catalog/tag/golovolomki-1",
    "/catalog/tag/golovolomki-1/page-2",
    "/catalog/games/puzzle/tag-1",
    "/catalog/games/puzzle/tag-1/page-2",
    "/catalog/developer/" + DEV,
    f"/catalog/app/{PKG}/reviews",
    f"/catalog/app/{PKG}/versions",
    f"/catalog/app/{PKG}/restrictions",
]

SEARCH_VARIANTS = [
    "/catalog/search",
    "/catalog/search?query=clash",
    "/catalog/search?text=clash",
    "/catalog/search?q=clash",
    "/catalog/search?query=zzzzz",
]


def summary(html: str) -> dict:
    stream = parser.rsc_stream(html)
    packages = list(dict.fromkeys(re.findall(r'"packageName":"([^"]+)"', stream)))
    return {
        "packages": len(packages),
        "first": packages[:3],
        "totalElements": re.findall(r'"totalElements":(\d+)', stream)[:1],
        "totalPages": re.findall(r'"totalPages":(\d+)', stream)[:1],
        "pageSize": re.findall(r'"pageSize":(\d+)', stream)[:1],
    }


def enclosing_key(stream: str, needle: str) -> str:
    i = stream.find(needle)
    if i < 0:
        return "нет"
    return stream[max(0, i - 300):i + 60].replace("\n", " ")


def main() -> None:
    fetcher = Fetcher()
    try:
        print("=== маршруты с префиксом /catalog ===")
        for path in PATHS:
            try:
                html = fetcher.get(path)
            except NotFound:
                print(f"  {path}: 404")
                continue
            except FetchError as e:
                print(f"  {path}: ошибка {e}")
                continue
            print(f"  {path}: {summary(html)}")

        print("\n=== варианты параметров поиска ===")
        for path in SEARCH_VARIANTS:
            try:
                html = fetcher.get(path)
            except (NotFound, FetchError) as e:
                print(f"  {path}: {type(e).__name__} {e}")
                continue
            s = summary(html)
            print(f"  {path}: packages={s['packages']} first={s['first']} total={s['totalElements']}")
            if path.endswith("query=clash"):
                stream = parser.rsc_stream(html)
                print("    контекст totalElements: …" + enclosing_key(stream, '"totalElements":') + "…")
    finally:
        fetcher.close()
        print("\nстатистика:", fetcher.stats)


if __name__ == "__main__":
    main()
