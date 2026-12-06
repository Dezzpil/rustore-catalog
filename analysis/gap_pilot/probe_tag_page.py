"""Пилот этапа 0: структура страницы тематики /catalog/tag/{slug}-{id}."""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rustore_catalog import parser  # noqa: E402
from rustore_catalog.fetcher import Fetcher  # noqa: E402

_decoder = json.JSONDecoder()

PATHS = [
    "/catalog/tag/golovolomki-1",
    "/catalog/tag/golovolomki-1/page-2",
]


def candidates(stream: str) -> list[tuple[str, dict]]:
    out = []
    for m in re.finditer(r'\{"[a-zA-Z]+":', stream):
        try:
            obj, _ = _decoder.raw_decode(stream, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "totalElements" in obj:
            out.append((stream[max(0, m.start() - 100):m.start()], obj))
    return out


def main() -> None:
    fetcher = Fetcher()
    try:
        for path in PATHS:
            html = fetcher.get(path)
            stream = parser.rsc_stream(html)
            print(f"=== {path}: html={len(html)} stream={len(stream)} ===")
            found = candidates(stream)
            if not found:
                print("  объектов с totalElements нет")
            for prefix, obj in found[:3]:
                content = obj.get("content") or obj.get("apps") or []
                apps = [c for c in content if isinstance(c, dict) and c.get("packageName")]
                print(f"  ключи: {sorted(obj.keys())}")
                print(f"  page={obj.get('pageNumber')} size={obj.get('pageSize')} "
                      f"total={obj.get('totalElements')} pages={obj.get('totalPages')} "
                      f"content={len(content)} apps={len(apps)}")
                if apps:
                    print(f"  первое: {apps[0].get('packageName')!r} {apps[0].get('appName')!r} "
                          f"appType={apps[0].get('appType')!r}")
                print(f"  перед объектом: …{prefix.strip()[-90:]}…")
            print()
    finally:
        fetcher.close()
        print("статистика:", fetcher.stats)


if __name__ == "__main__":
    main()
