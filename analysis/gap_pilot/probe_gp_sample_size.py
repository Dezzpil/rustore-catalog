"""Пилот этапа 0: сколько игр Google Play реально даёт независимая выборка.

Собираем id со страниц всех игровых жанров и с хаба игр, считаем пересечения.
Это и есть верхняя граница «бесплатной» независимой выборки без обхода API.
"""

import os
import re
import time
from pathlib import Path

import httpx

PROXY = os.environ.get("GP_PROXY", "http://192.168.68.100:8889")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")

GENRES = [
    "GAME_ACTION", "GAME_ADVENTURE", "GAME_ARCADE", "GAME_BOARD", "GAME_CARD",
    "GAME_CASINO", "GAME_CASUAL", "GAME_EDUCATIONAL", "GAME_FAMILY", "GAME_MUSIC",
    "GAME_PUZZLE", "GAME_RACING", "GAME_ROLE_PLAYING", "GAME_SIMULATION", "GAME_SPORTS",
    "GAME_STRATEGY", "GAME_TRIVIA", "GAME_WORD",
]

EXTRA = [
    "https://play.google.com/store/games?hl=ru&gl=ru",
    "https://play.google.com/store/apps?hl=ru&gl=ru",
]

ID_RE = re.compile(r"/store/apps/details\?id=([a-zA-Z0-9._]+)")


def main() -> None:
    client = httpx.Client(
        proxy=PROXY,
        headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"},
        timeout=40,
        follow_redirects=True,
    )
    per_source: dict[str, list[str]] = {}
    try:
        for genre in GENRES:
            url = f"https://play.google.com/store/apps/category/{genre}?hl=ru&gl=ru"
            try:
                resp = client.get(url)
            except httpx.HTTPError as e:
                print(f"{genre}: сетевая ошибка {e}")
                continue
            ids = list(dict.fromkeys(ID_RE.findall(resp.text)))
            per_source[genre] = ids
            print(f"{genre}: {resp.status_code}, уникальных {len(ids)}")
            time.sleep(1.0)
        for url in EXTRA:
            resp = client.get(url)
            ids = list(dict.fromkeys(ID_RE.findall(resp.text)))
            per_source[url.rsplit("/", 1)[-1].split("?")[0]] = ids
            print(f"{url}: {resp.status_code}, уникальных {len(ids)}")
            time.sleep(1.0)
    finally:
        client.close()

    all_ids: set[str] = set()
    for ids in per_source.values():
        all_ids.update(ids)
    print(f"\nвсего уникальных id: {len(all_ids)}")
    counts = sorted(((len(ids), name) for name, ids in per_source.items()), reverse=True)
    print("по источникам:", counts)
    # пересечения: сколько id встречается сразу в нескольких жанрах
    freq: dict[str, int] = {}
    for ids in per_source.values():
        for i in ids:
            freq[i] = freq.get(i, 0) + 1
    multi = [i for i, n in freq.items() if n > 1]
    print(f"id в нескольких источниках: {len(multi)}")
    Path("/tmp/gp_sample_ids.txt").write_text("\n".join(sorted(all_ids)), encoding="utf-8")
    print("список сохранён в /tmp/gp_sample_ids.txt")


if __name__ == "__main__":
    main()
