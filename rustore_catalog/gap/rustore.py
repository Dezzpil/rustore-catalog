"""Проверка RuStore: карточка по пакету и полнотекстовый поиск.

Поиск на сайте есть и пагинируется: `/catalog/search?query=…` и
`/catalog/search/page-N?query=…` (pageNumber в ответе начинается с нуля).
Выдача смешивает игры и приложения, поэтому фильтр по `appType` — наш.
"""

import logging
from urllib.parse import quote

from .. import parser
from ..fetcher import Fetcher, NotFound

log = logging.getLogger(__name__)

GAMES_APP_TYPE = "GAMES"


class RuStoreClient:
    """Обёртка над общим Fetcher: он сам держит паузу и проходит проверку WAF."""

    def __init__(self, fetcher: Fetcher | None = None):
        self.fetcher = fetcher or Fetcher()

    def close(self):
        self.fetcher.close()

    def card(self, package_name: str) -> dict | None:
        """Карточка игры. None — страницы нет; это не доказательство отсутствия игры."""
        try:
            html = self.fetcher.get(f"/catalog/app/{package_name}")
        except NotFound:
            return None
        return parser.parse_app_page(html, package_name)

    def category_page(self, category: str, page: int = 1) -> dict:
        if page < 1:
            raise ValueError("page starts at 1")
        path = f"/catalog/games/{quote(category, safe='')}" + (f"/page-{page}" if page > 1 else "")
        return parser.parse_list_page(self.fetcher.get(path))

    def search_page(self, query: str, page: int = 1) -> dict:
        if page < 1:
            raise ValueError("page starts at 1")
        path = "/catalog/search" + (f"/page-{page}" if page > 1 else "") + f"?query={quote(query)}"
        return parser.parse_search_page(self.fetcher.get(path))

    def search(self, query: str, max_pages: int = 1, games_only: bool = True) -> list[dict]:
        """Все игры из выдачи поиска, без повторов, с указанием страницы и позиции."""
        if max_pages < 1:
            return []
        found: dict[str, dict] = {}
        total_pages = None
        for page in range(1, max_pages + 1):
            if total_pages is not None and page > total_pages:
                break
            try:
                data = self.search_page(query, page)
            except NotFound:
                break
            if total_pages is None:
                total_pages = data.get("total_pages") or 1
            for position, app in enumerate(data["apps"], start=1):
                pkg = app.get("packageName")
                if not pkg or (games_only and app.get("appType") != GAMES_APP_TYPE):
                    continue
                found.setdefault(pkg, {
                    "package_name": pkg,
                    "app_name": app.get("appName"),
                    "company_name": app.get("companyName"),
                    "app_type": app.get("appType"),
                    "categories": app.get("appCategories"),
                    "downloads": app.get("downloads"),
                    "rating_avg": app.get("averageUserRating"),
                    "rating_votes": app.get("totalRatings"),
                    "price": app.get("price"),
                    "search_page": page,
                    "search_position": position,
                })
        return list(found.values())
