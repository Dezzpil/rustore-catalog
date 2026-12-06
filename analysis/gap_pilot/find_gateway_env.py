"""Пилот этапа 0: достаём реальные значения WEB_GATEWAY_URL и правила сборки URL поиска."""

import re
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.config import settings  # noqa: E402
from rustore_catalog.fetcher import Fetcher  # noqa: E402

ENV_KEYS = ["WEB_GATEWAY_URL", "SERVER_WEB_GATEWAY_URL", "DEEPLINK_URL", "STATS_URL", "WEB_SEARCH_EXPS"]


def main() -> None:
    fetcher = Fetcher()
    client = httpx.Client(
        headers={"User-Agent": settings.user_agent, "Accept-Language": "ru-RU,ru;q=0.9"},
        timeout=30,
        follow_redirects=True,
    )
    try:
        html = fetcher.get("/catalog/search")
        stream = parser.rsc_stream(html)
        print("=== значения env-конфига в потоке страницы ===")
        for key in ENV_KEYS:
            found = re.findall(r'"' + key + r'":"([^"]*)"', stream)
            print(f"  {key}: {found[:3] if found else 'нет в потоке'}")

        srcs = [s for s in dict.fromkeys(re.findall(r'<script[^>]+src="([^"]+)"', html)) if "_next/static" in s]
        print("\n=== контекст сборки URL с ?query= ===")
        for src in srcs:
            url = src if src.startswith("http") else settings.base_url + src
            body = client.get(url).text
            for m in re.finditer(r'\?query=', body):
                a, b = max(0, m.start() - 700), min(len(body), m.end() + 200)
                chunk = body[a:b]
                if "page-" in chunk or "catalog" in chunk:
                    print(f"\n[{src.rsplit('/', 1)[-1]}]\n…" + chunk.replace("\n", " ") + "…")
                    break
    finally:
        client.close()
        fetcher.close()
        print("\nстатистика:", fetcher.stats)


if __name__ == "__main__":
    main()
