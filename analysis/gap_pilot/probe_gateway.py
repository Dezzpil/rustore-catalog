"""Пилот этапа 0: что умеет публичный шлюз web-api.rustore.ru.

Подсказки поиска уже отдают packageName. Проверяем, есть ли полноценная выдача,
сколько результатов отдают подсказки и как они ведут себя на механических запросах.
"""

import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog.config import settings  # noqa: E402

GATEWAY = "https://web-api.rustore.ru"

CANDIDATE_PATHS = [
    "/v1/showcase/web/search/apps?query=clash",
    "/v1/showcase/web/search/results?query=clash",
    "/v1/showcase/web/search?query=clash",
    "/v1/showcase/web/apps?query=clash",
    "/v1/showcase/web/categories",
    "/v1/showcase/web/app/com.supercell.clashofclans",
]

SUGGEST_QUERIES = ["clash of clans", "три в ряд", "idle tycoon", "survivor", "merge", "zxcvq"]


def get(client: httpx.Client, path: str):
    try:
        resp = client.get(GATEWAY + path)
    except httpx.HTTPError as e:
        return None, f"сетевая ошибка {e}"
    return resp, None


def main() -> None:
    client = httpx.Client(
        headers={
            "User-Agent": settings.user_agent,
            "Accept": "application/json",
            "Accept-Language": "ru-RU,ru;q=0.9",
        },
        timeout=30,
        follow_redirects=True,
    )
    try:
        print("=== кандидаты эндпоинтов ===")
        for path in CANDIDATE_PATHS:
            resp, err = get(client, path)
            if err:
                print(f"  {path}: {err}")
                continue
            body = resp.text[:200].replace("\n", " ")
            print(f"  {path}: {resp.status_code} {resp.headers.get('content-type')} | {body}")

        print("\n=== подсказки: сколько результатов и что внутри ===")
        for q in SUGGEST_QUERIES:
            resp, err = get(client, f"/v1/showcase/web/search/suggests?query={q}")
            if err:
                print(f"  {q!r}: {err}")
                continue
            try:
                data = resp.json()
            except json.JSONDecodeError:
                print(f"  {q!r}: не JSON ({resp.status_code}) {resp.text[:120]}")
                continue
            suggests = data.get("suggests") or []
            with_pkg = [s for s in suggests if s.get("packageName")]
            print(f"  {q!r}: {resp.status_code}, подсказок {len(suggests)}, с packageName {len(with_pkg)}")
            for s in suggests[:6]:
                print(f"      text={s.get('text')!r} pkg={s.get('packageName')!r} ver={s.get('versionId')!r}")
    finally:
        client.close()


if __name__ == "__main__":
    main()
