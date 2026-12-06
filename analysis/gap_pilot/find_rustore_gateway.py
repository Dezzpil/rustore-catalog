"""Пилот этапа 0: достаём из бандлов базовый URL веб-шлюза и список эндпоинтов.

В бандлах нашлись подсказки поиска `/v1/showcase/web/search/suggests?query=…`
и чипы с href `/search?query=…`. Нужно понять, какой хост у шлюза и какие
ещё есть эндпоинты поиска.
"""

import re
import sys
from collections import Counter
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog.config import settings  # noqa: E402
from rustore_catalog.fetcher import Fetcher  # noqa: E402

WORDS = ["webGateway", "showcase", "gateway", "/v1/", "/v2/"]


def main() -> None:
    fetcher = Fetcher()
    client = httpx.Client(
        headers={"User-Agent": settings.user_agent, "Accept-Language": "ru-RU,ru;q=0.9"},
        timeout=30,
        follow_redirects=True,
    )
    try:
        html = fetcher.get("/catalog/search")
        srcs = [s for s in dict.fromkeys(re.findall(r'<script[^>]+src="([^"]+)"', html)) if "_next/static" in s]
        bodies = []
        for src in srcs:
            url = src if src.startswith("http") else settings.base_url + src
            try:
                bodies.append((src, client.get(url).text))
            except httpx.HTTPError as e:
                print(f"  пропуск {src}: {e}")

        endpoints: Counter[str] = Counter()
        for _, body in bodies:
            for m in re.findall(r'"(/v[12]/[a-zA-Z0-9_\-/]+)"', body):
                endpoints[m] += 1
            for m in re.findall(r'"([a-zA-Z0-9_\-/]*showcase[a-zA-Z0-9_\-/]*)"', body):
                endpoints[m] += 1
        print("=== эндпоинты из бандлов ===")
        for p, n in endpoints.most_common(60):
            print(f"  {n:4d}  {p}")

        print("\n=== контекст вокруг webGateway/gateway ===")
        shown = 0
        for src, body in bodies:
            for word in ("webGateway", "gateway"):
                for m in re.finditer(word, body, re.I):
                    a, b = max(0, m.start() - 160), min(len(body), m.end() + 160)
                    print(f"  [{src.rsplit('/', 1)[-1]}] …" + body[a:b].replace("\n", " ") + "…")
                    shown += 1
                    if shown >= 12:
                        break
                if shown >= 12:
                    break
            if shown >= 12:
                break
    finally:
        client.close()
        fetcher.close()
        print("\nстатистика:", fetcher.stats)


if __name__ == "__main__":
    main()
