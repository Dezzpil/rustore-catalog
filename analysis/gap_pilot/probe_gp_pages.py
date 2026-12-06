"""Пилот этапа 0: глубина страниц Google Play и структура HTML.

Вопросы:
  * какие ещё URL дают списки игр (чарты по жанрам, вкладки);
  * лежит ли в HTML категории что-то кроме ссылок (название, рейтинг, установки);
  * в каком порядке идут приложения на странице.
"""

import os
import re
import sys
from pathlib import Path

import httpx

PROXY = os.environ.get("GP_PROXY", "http://192.168.68.100:8889")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")

URLS = [
    "https://play.google.com/store/apps/category/GAME_PUZZLE?hl=ru&gl=ru",
    "https://play.google.com/store/apps/category/GAME_PUZZLE/top?hl=ru&gl=ru",
    "https://play.google.com/store/apps/top?hl=ru&gl=ru&category=GAME_PUZZLE",
    "https://play.google.com/store/games/top?hl=ru&gl=ru",
    "https://play.google.com/store/games?hl=ru&gl=ru&category=GAME_PUZZLE",
    "https://play.google.com/store/apps/category/GAME_PUZZLE?hl=ru&gl=ru&sort=rating",
]

MARKERS = [
    "AF_initDataCallback",
    "__INITIAL_STATE__",
    "ds:0",
    "batchexecute",
    "application/ld+json",
]


def main() -> None:
    client = httpx.Client(
        proxy=PROXY,
        headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"},
        timeout=40,
        follow_redirects=True,
    )
    saved = None
    try:
        for url in URLS:
            try:
                resp = client.get(url)
            except httpx.HTTPError as e:
                print(f"{url}\n  сетевая ошибка {e}")
                continue
            html = resp.text
            ids = re.findall(r"/store/apps/details\?id=([a-zA-Z0-9._]+)", html)
            uniq = list(dict.fromkeys(ids))
            print(f"{url}\n  {resp.status_code}, {len(html)} байт, ссылок {len(ids)}, "
                  f"уникальных {len(uniq)}, повторов {len(ids) - len(uniq)}")
            print(f"  первые 6: {uniq[:6]}")
            print(f"  маркеры: {[m for m in MARKERS if m in html]}")
            if saved is None and "GAME_PUZZLE" in url and resp.status_code == 200:
                saved = html
                Path("/tmp/gp_category.html").write_text(html, encoding="utf-8")

        if saved:
            print("\n=== структура сохранённой страницы категории ===")
            print(f"файл /tmp/gp_category.html, {len(saved)} байт")
            # ld+json блоки
            for m in re.finditer(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', saved, re.S):
                print("  ld+json:", m.group(1)[:300].replace("\n", " "))
            # сколько раз встречается известный пакет и есть ли рядом название
            probe_id = "com.dreamgames.royalmatch"
            i = saved.find(probe_id)
            print(f"\n  контекст вокруг {probe_id}:")
            if i >= 0:
                print("   …" + saved[max(0, i - 400):i + 400].replace("\n", " ") + "…")
            print(f"\n  вхождений 'com.dreamgames.royalmatch': {saved.count(probe_id)}")
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
