"""Пилот этапа 0: полная карта маршрутов сайта из бандла.

Нужно понять, какие вообще есть источники листингов: жанры, тематики, подборки,
поиск. Печатаем объект маршрутов целиком.
"""

import re
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.config import settings  # noqa: E402
from rustore_catalog.fetcher import Fetcher  # noqa: E402


def main() -> None:
    fetcher = Fetcher()
    client = httpx.Client(
        headers={"User-Agent": settings.user_agent, "Accept-Language": "ru-RU,ru;q=0.9"},
        timeout=30,
        follow_redirects=True,
    )
    try:
        html = fetcher.get("/catalog/games")
        srcs = [s for s in dict.fromkeys(re.findall(r'<script[^>]+src="([^"]+)"', html)) if "_next/static" in s]
        for src in srcs:
            url = src if src.startswith("http") else settings.base_url + src
            body = client.get(url).text
            i = body.find('main:()=>"https://www.rustore.ru"')
            if i < 0:
                continue
            print(f"=== {src.rsplit('/', 1)[-1]} ===")
            print(body[i - 400:i + 2600].replace("\n", " "))
            break
        else:
            print("объект маршрутов не найден")
    finally:
        client.close()
        fetcher.close()


if __name__ == "__main__":
    main()
