"""Пилот этапа 0: проверяем, автоматизируется ли поиск игры в RuStore.

Скрипт только читает публичные страницы и печатает, что именно отдаёт сайт.
Ничего не пишет в БД и не меняет файлы проекта.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.fetcher import FetchError, Fetcher, NotFound  # noqa: E402

QUERIES = ["clash of clans", "три в ряд"]

# Кандидаты путей поиска. Точный путь неизвестен: проверяем по очереди.
PATHS = [
    "/search?query={q}",
    "/search?text={q}",
    "/catalog/search?query={q}",
    "/search/{q}",
]


def probe(fetcher: Fetcher, path: str) -> None:
    try:
        html = fetcher.get(path)
    except NotFound:
        print(f"  {path!r}: 404")
        return
    except FetchError as e:
        print(f"  {path!r}: ошибка {e}")
        return

    stream = parser.rsc_stream(html)
    packages = re.findall(r'"packageName":"([^"]+)"', stream)
    uniq = list(dict.fromkeys(packages))
    markers = {
        "appsResponse": '"appsResponse"' in stream,
        "searchResponse": '"searchResponse"' in stream,
        "totalElements": '"totalElements"' in stream,
        "notFound": "ничего не найдено" in html.lower(),
    }
    print(f"  {path!r}: html={len(html)} stream={len(stream)}")
    print(f"    маркеры: {markers}")
    print(f"    уникальных packageName: {len(uniq)}; первые: {uniq[:5]}")


def main() -> None:
    fetcher = Fetcher()
    try:
        # Контроль: карточка игры точно существует и парсится.
        html = fetcher.get("/catalog/app/com.supercell.clashofclans")
        app = parser.parse_app_page(html, "com.supercell.clashofclans")
        print(f"контрольная карточка: {app.get('appName')!r}, "
              f"downloads={app.get('roundedDownloadsText')!r}")
        print()

        for query in QUERIES:
            q = query.replace(" ", "%20")
            print(f"запрос {query!r}:")
            for template in PATHS:
                probe(fetcher, template.format(q=q))
            print()
    finally:
        fetcher.close()
        print("статистика запросов:", fetcher.stats)


if __name__ == "__main__":
    main()
