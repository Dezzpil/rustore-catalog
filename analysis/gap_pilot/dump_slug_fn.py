"""Пилот этапа 0: как устроен slug тематики (функция X из модуля 50851)."""

import re
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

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
            for m in re.finditer(r"50851:", body):
                print(f"=== {src.rsplit('/', 1)[-1]} @ {m.start()} ===")
                print(body[m.start():m.start() + 1500].replace("\n", " "))
                print()
    finally:
        client.close()
        fetcher.close()


if __name__ == "__main__":
    main()
