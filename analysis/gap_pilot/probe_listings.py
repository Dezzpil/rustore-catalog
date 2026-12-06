"""Пилот этапа 0: проверяем новые источники листингов RuStore.

Из карты маршрутов: `/app/{pkg}`, `/tag/{slug}-{id}`, `/games/{category}/tag-{id}`,
`/developer/{devId}`. Проверяем, что они отдают и есть ли пагинация.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.fetcher import FetchError, Fetcher, NotFound  # noqa: E402

PKG = "com.supercell.clashofclans"

LISTING_PATHS = [
    "/tag/golovolomki-1",
    "/tag/golovolomki-1/page-2",
    "/games/puzzle/tag-1",
    "/games/puzzle/tag-1/page-2",
    "/games/puzzle",
    "/games/puzzle/page-2",
]


def listing_summary(html: str) -> dict:
    stream = parser.rsc_stream(html)
    packages = list(dict.fromkeys(re.findall(r'"packageName":"([^"]+)"', stream)))
    return {
        "packages": len(packages),
        "first": packages[:3],
        "totalElements": re.findall(r'"totalElements":(\d+)', stream)[:2],
        "totalPages": re.findall(r'"totalPages":(\d+)', stream)[:2],
        "pageSize": re.findall(r'"pageSize":(\d+)', stream)[:2],
        "appsResponse": '"appsResponse"' in stream,
    }


def main() -> None:
    fetcher = Fetcher()
    try:
        for path in (f"/catalog/app/{PKG}", f"/app/{PKG}"):
            try:
                html = fetcher.get(path)
            except (NotFound, FetchError) as e:
                print(f"{path}: {type(e).__name__} {e}")
                continue
            try:
                app = parser.parse_app_page(html, PKG)
                print(
                    f"{path}: ok, appName={app.get('appName')!r}, "
                    f"publicCompanyId={app.get('publicCompanyId')!r}, "
                    f"seoTags={len(app.get('seoTags') or [])}, "
                    f"categories={app.get('categories')!r}"
                )
                dev = app.get("publicCompanyId")
            except ValueError as e:
                print(f"{path}: карточка не распарсилась: {e}")
                dev = None
        print()

        print("=== листинги ===")
        for path in LISTING_PATHS:
            try:
                html = fetcher.get(path)
            except NotFound:
                print(f"  {path}: 404")
                continue
            except FetchError as e:
                print(f"  {path}: ошибка {e}")
                continue
            print(f"  {path}: {listing_summary(html)}")

        if dev:
            print("\n=== разработчик ===")
            for path in (f"/developer/{dev}", f"/catalog/developer/{dev}"):
                try:
                    html = fetcher.get(path)
                except NotFound:
                    print(f"  {path}: 404")
                    continue
                except FetchError as e:
                    print(f"  {path}: ошибка {e}")
                    continue
                print(f"  {path}: {listing_summary(html)}")
    finally:
        fetcher.close()
        print("\nстатистика:", fetcher.stats)


if __name__ == "__main__":
    main()
