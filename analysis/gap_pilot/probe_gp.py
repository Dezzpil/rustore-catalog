"""Пилот этапа 0: Google Play через прокси.

Проверяем три вещи:
  1. что умеет google-play-scraper 1.2.7 (в нём только app/permissions/reviews/search);
  2. какие поля реально заполняются в карточке и в выдаче поиска;
  3. отдают ли страницы чартов и категорий Google Play независимую выборку.

Прокси берётся из переменных окружения GP_PROXY / https_proxy.
"""

import json
import os
import re
import sys
from pathlib import Path

PROXY = os.environ.get("GP_PROXY", "http://192.168.68.100:8889")
os.environ.setdefault("https_proxy", PROXY)
os.environ.setdefault("http_proxy", PROXY)

sys.path.insert(0, "/tmp/gps_probe/src")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402
from google_play_scraper import app as gp_app  # noqa: E402
from google_play_scraper import search as gp_search  # noqa: E402

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")

CHART_URLS = [
    "https://play.google.com/store/apps/category/GAME_PUZZLE?hl=ru&gl=ru",
    "https://play.google.com/store/apps/category/GAME_CASUAL?hl=ru&gl=ru",
    "https://play.google.com/store/apps/collection/topselling_free?hl=ru&gl=ru",
    "https://play.google.com/store/apps/top?hl=ru&gl=ru",
    "https://play.google.com/store/games?hl=ru&gl=ru",
    "https://play.google.com/store/apps?hl=ru&gl=ru",
]

APP_FIELDS = [
    "appId", "title", "description", "summary", "developer", "developerId", "genre", "genreId",
    "score", "ratings", "reviews", "histogram", "installs", "minInstalls", "realInstalls",
    "price", "free", "currency", "offersIAP", "adSupported", "released", "updated", "version",
    "contentRating", "url",
]

SEARCH_QUERIES = ["clash of clans", "idle tycoon", "merge", "survivor io", "три в ряд"]


def probe_scraper() -> None:
    print("=== google-play-scraper: карточка ===")
    try:
        card = gp_app("com.supercell.clashofclans", lang="ru", country="ru")
    except Exception as e:  # noqa: BLE001
        print(f"  ошибка: {type(e).__name__}: {e}")
        return
    filled = {k: card.get(k) for k in APP_FIELDS if card.get(k) not in (None, "", [], {})}
    empty = [k for k in APP_FIELDS if k not in filled]
    print(f"  заполнено {len(filled)} из {len(APP_FIELDS)}; пустые: {empty}")
    for key in ("appId", "title", "developer", "developerId", "genre", "genreId", "score",
                "ratings", "reviews", "installs", "minInstalls", "realInstalls", "released",
                "updated", "version", "offersIAP", "adSupported", "contentRating"):
        print(f"    {key}: {card.get(key)!r}")
    print(f"  длина description: {len(card.get('description') or '')}")

    print("\n=== google-play-scraper: поиск ===")
    seen: set[str] = set()
    for q in SEARCH_QUERIES:
        try:
            hits = gp_search(q, lang="ru", country="ru", n_hits=30)
        except Exception as e:  # noqa: BLE001
            print(f"  {q!r}: ошибка {type(e).__name__}: {e}")
            continue
        ids = [h.get("appId") for h in hits]
        new = [i for i in ids if i not in seen]
        seen.update(ids)
        print(f"  {q!r}: {len(hits)} результатов, новых {len(new)}, всего уникальных {len(seen)}")
        if hits:
            print(f"    поля результата: {sorted(hits[0].keys())}")
            print(f"    первый: {hits[0].get('appId')!r} {hits[0].get('title')!r} "
                  f"score={hits[0].get('score')!r} installs={hits[0].get('installs')!r}")
        print(f"    содержит com.supercell.clashofclans: {'com.supercell.clashofclans' in ids}")

    print("\n=== google-play-scraper: несуществующий пакет ===")
    try:
        gp_app("com.definitely.not.existing.package.zzz", lang="ru", country="ru")
    except Exception as e:  # noqa: BLE001
        print(f"  {type(e).__name__}: {e}")


def probe_charts() -> None:
    print("\n=== страницы чартов и категорий (httpx через прокси) ===")
    client = httpx.Client(
        proxy=PROXY,
        headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"},
        timeout=40,
        follow_redirects=True,
    )
    try:
        for url in CHART_URLS:
            try:
                resp = client.get(url)
            except httpx.HTTPError as e:
                print(f"  {url}: сетевая ошибка {e}")
                continue
            html = resp.text
            ids = list(dict.fromkeys(re.findall(r"/store/apps/details\?id=([a-zA-Z0-9._]+)", html)))
            print(f"  {url}\n    {resp.status_code}, {len(html)} байт, "
                  f"уникальных appId в ссылках: {len(ids)}; первые: {ids[:5]}")
    finally:
        client.close()


if __name__ == "__main__":
    probe_scraper()
    probe_charts()
