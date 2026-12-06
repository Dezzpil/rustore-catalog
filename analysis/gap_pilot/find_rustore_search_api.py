"""Пилот этапа 0: полный проход по бандлам RuStore в поисках поискового API.

Первый проход по 12 бандлам ничего не дал, поэтому скачиваем все и смотрим
контекст вокруг слов search/query и любые внешние хосты.
"""

import re
import sys
from collections import Counter
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog.config import settings  # noqa: E402
from rustore_catalog.fetcher import Fetcher  # noqa: E402

CONTEXT_WORDS = ["searchQuery", "searchApps", "searchResponse", "appsResponse", "query="]
HOST_RE = re.compile(r"https://[a-z0-9.\-]+\.[a-z]{2,}")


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
        hosts: Counter[str] = Counter()
        contexts: dict[str, list[str]] = {w: [] for w in CONTEXT_WORDS}
        total = 0
        for src in srcs:
            url = src if src.startswith("http") else settings.base_url + src
            try:
                body = client.get(url).text
            except httpx.HTTPError as e:
                print(f"  пропуск {src}: {e}")
                continue
            total += 1
            for h in HOST_RE.findall(body):
                hosts[h] += 1
            for word in CONTEXT_WORDS:
                for m in re.finditer(re.escape(word), body):
                    if len(contexts[word]) >= 4:
                        break
                    a, b = max(0, m.start() - 120), min(len(body), m.end() + 120)
                    contexts[word].append(body[a:b].replace("\n", " "))
        print(f"скачано бандлов: {total} из {len(srcs)}")
        print("\n=== внешние хосты ===")
        for h, n in hosts.most_common(40):
            print(f"  {n:5d}  {h}")
        print("\n=== контекст вокруг поисковых слов ===")
        for word, items in contexts.items():
            print(f"\n--- {word} ({len(items)}) ---")
            for c in items:
                print("   …" + c + "…")
    finally:
        client.close()
        fetcher.close()
        print("\nстатистика:", fetcher.stats)


if __name__ == "__main__":
    main()
