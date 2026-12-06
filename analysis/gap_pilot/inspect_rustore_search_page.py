"""Пилот этапа 0: выясняем, как устроен поиск на www.rustore.ru.

Страница /catalog/search отвечает 200, но одинаковыми пакетами на разные запросы —
значит, имя параметра другое. Смотрим, что есть в HTML и в потоке RSC.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.fetcher import Fetcher  # noqa: E402

KEYWORDS = ["search", "query", "Поиск", "поиск", "appsResponse", "totalElements"]


def show_context(stream: str, pattern: str, limit: int = 12) -> None:
    print(f"--- вхождения {pattern!r} ---")
    seen = 0
    for m in re.finditer(re.escape(pattern), stream, re.I):
        a, b = max(0, m.start() - 90), min(len(stream), m.end() + 90)
        print("   …" + stream[a:b].replace("\n", " ") + "…")
        seen += 1
        if seen >= limit:
            print(f"   (ещё {len(re.findall(re.escape(pattern), stream, re.I)) - seen})")
            break
    if not seen:
        print("   нет")


def main() -> None:
    fetcher = Fetcher()
    try:
        html = fetcher.get("/catalog/search")
        stream = parser.rsc_stream(html)
        print(f"html={len(html)} stream={len(stream)}")
        print()
        print("=== ссылки и формы в HTML ===")
        for m in sorted(set(re.findall(r'(?:href|action)="([^"]*search[^"]*)"', html, re.I))):
            print("  ", m)
        print()
        print("=== строки вида /api/... в HTML ===")
        for m in sorted(set(re.findall(r'"(/[a-zA-Z0-9_\-/]*api[a-zA-Z0-9_\-/]*)"', html)))[:40]:
            print("  ", m)
        print()
        for kw in ("searchQuery", "query", "appsResponse", "totalElements", "search"):
            show_context(stream, kw, limit=6)
            print()
    finally:
        fetcher.close()
        print("статистика:", fetcher.stats)


if __name__ == "__main__":
    main()
