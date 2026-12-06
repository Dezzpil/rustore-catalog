"""Пилот этапа 0: проверяем, как на самом деле отдаётся выдача поиска RuStore.

Из бандлов: маршрут search — `/search?...`, а листинг собирается как
`/<category>/page-N?query=…`. Проверяем варианты и публичный шлюз
web-api.rustore.ru, значение которого нашлось в потоке страницы.
"""

import json
import re
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.config import settings  # noqa: E402
from rustore_catalog.fetcher import FetchError, Fetcher, NotFound  # noqa: E402

GATEWAY = "https://web-api.rustore.ru"
KNOWN_PKG = "com.supercell.clashofclans"

PAGE_PATHS = [
    "/search?query=clash",
    "/search?q=clash",
    "/catalog/games?query=clash",
    "/catalog/games/page-1?query=clash",
    "/catalog/games/page-2?query=clash",
]

GATEWAY_PATHS = [
    "/v1/showcase/web/search/suggests?query=clash",
    "/v1/showcase/web/trends",
]


def summarize(html: str) -> dict:
    stream = parser.rsc_stream(html)
    packages = list(dict.fromkeys(re.findall(r'"packageName":"([^"]+)"', stream)))
    totals = re.findall(r'"totalElements":(\d+)', stream)
    return {
        "html": len(html),
        "stream": len(stream),
        "packages": len(packages),
        "first": packages[:4],
        "known_pkg": KNOWN_PKG in packages,
        "totalElements": totals[:2],
        "appsResponse": '"appsResponse"' in stream,
    }


def main() -> None:
    fetcher = Fetcher()
    client = httpx.Client(
        headers={"User-Agent": settings.user_agent, "Accept-Language": "ru-RU,ru;q=0.9"},
        timeout=30,
        follow_redirects=True,
    )
    try:
        print("=== страницы сайта ===")
        for path in PAGE_PATHS:
            try:
                html = fetcher.get(path)
            except NotFound:
                print(f"  {path}: 404")
                continue
            except FetchError as e:
                print(f"  {path}: ошибка {e}")
                continue
            print(f"  {path}: {summarize(html)}")

        print("\n=== публичный шлюз ===")
        for path in GATEWAY_PATHS:
            url = GATEWAY + path
            try:
                resp = client.get(url)
            except httpx.HTTPError as e:
                print(f"  {path}: сетевая ошибка {e}")
                continue
            body = resp.text[:400]
            print(f"  {path}: {resp.status_code} {resp.headers.get('content-type')}")
            print(f"    {body}")
    finally:
        client.close()
        fetcher.close()
        print("\nстатистика:", fetcher.stats)


if __name__ == "__main__":
    main()
