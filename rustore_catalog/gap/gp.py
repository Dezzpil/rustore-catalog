"""Сбор данных Google Play: независимая выборка и карточки игр.

Два разных источника, и их нельзя смешивать:

* выборка — страницы жанров и хаб игр (`/store/apps/category/GAME_*`, `/store/games`).
  Это то, что магазин показывает на странице жанра, а не рейтинг популярности:
  порядок сохраняем как «порядок на странице» и не называем его позицией в топе;
* карточка игры — `google-play-scraper` с закреплённой версией. Он ходит на
  `play.google.com` через urllib, поэтому прокси и таймаут задаём здесь.

Проверка TLS: библиотека при импорте подменяет `ssl._create_default_https_context`
на контекст без проверки сертификата. С прокси это недопустимо, поэтому после
импорта возвращаем стандартный контекст.
"""

import logging
import os
import re
import ssl
import time
from urllib.request import build_opener, install_opener

import httpx

log = logging.getLogger(__name__)

BASE_URL = "https://play.google.com"

# Игровые жанры, которые отдают страницу со списком игр (проверено пилотом:
# GAME_FAMILY отдаёт 404, GAME_CASINO в регионе ru приходит пустым).
GAME_GENRES = [
    "GAME_ACTION", "GAME_ADVENTURE", "GAME_ARCADE", "GAME_BOARD", "GAME_CARD",
    "GAME_CASUAL", "GAME_EDUCATIONAL", "GAME_MUSIC", "GAME_PUZZLE", "GAME_RACING",
    "GAME_ROLE_PLAYING", "GAME_SIMULATION", "GAME_SPORTS", "GAME_STRATEGY",
    "GAME_TRIVIA", "GAME_WORD",
]

HUB_PATHS = {"games": "/store/games"}

_ID_RE = re.compile(r"/store/apps/details\?id=([a-zA-Z0-9._]+)")

# Страница жанра иногда отдаётся с задержкой на рукопожатии: повторяем ограниченно.
_DISCOVER_ATTEMPTS = 3
_DISCOVER_PAUSE = 2.0

_configured = False


def proxy_from_env() -> str | None:
    return os.environ.get("GAP_GP_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")


def configure(timeout: float = 30.0, proxy: str | None = None) -> None:
    """Готовит окружение для google-play-scraper: прокси, таймаут, проверка TLS.

    Вызывается автоматически перед первым обращением к библиотеке.
    """
    global _configured
    proxy = proxy or proxy_from_env()
    if proxy:
        os.environ["https_proxy"] = proxy
        os.environ["http_proxy"] = proxy
        # Оппенер urllib кэшируется: пересобираем, чтобы он увидел прокси.
        install_opener(build_opener())

    import google_play_scraper.utils.request as gp_request

    ssl._create_default_https_context = ssl.create_default_context
    if not getattr(gp_request.urlopen, "_gap_timeout", False):
        original = gp_request.urlopen

        def urlopen_with_timeout(obj):
            return original(obj, timeout=timeout)

        urlopen_with_timeout._gap_timeout = True
        gp_request.urlopen = urlopen_with_timeout
    _configured = True


def extract_ids(html: str) -> list[str]:
    """Уникальные appId в порядке первого появления на странице."""
    return list(dict.fromkeys(_ID_RE.findall(html)))


def discover(genres: list[str] | None = None, lang: str = "ru", country: str = "ru",
             hubs: bool = True, client: httpx.Client | None = None) -> list[dict]:
    """Независимая выборка: игры со страниц жанров и хаба игр.

    Каждая запись: app_id, source_kind, source_ref, position (порядок на странице).
    """
    own_client = client is None
    client = client or httpx.Client(
        proxy=proxy_from_env(),
        headers={"Accept-Language": f"{lang}-{country.upper()},{lang};q=0.9"},
        timeout=40,
        follow_redirects=True,
    )
    found: dict[str, dict] = {}
    try:
        sources: list[tuple[str, str, str]] = [
            ("genre_page", genre, f"/store/apps/category/{genre}?hl={lang}&gl={country}")
            for genre in (GAME_GENRES if genres is None else genres)
        ]
        if hubs:
            sources += [
                ("hub", name, f"{path}?hl={lang}&gl={country}") for name, path in HUB_PATHS.items()
            ]
        for kind, ref, path in sources:
            resp = None
            for attempt in range(1, _DISCOVER_ATTEMPTS + 1):
                try:
                    resp = client.get(BASE_URL + path)
                except httpx.HTTPError as e:
                    log.warning("google play %s %s: попытка %s — %s", kind, ref, attempt, e)
                    if attempt == _DISCOVER_ATTEMPTS:
                        break
                    time.sleep(_DISCOVER_PAUSE * attempt)
            if resp is None:
                continue
            if resp.status_code != 200:
                log.info("google play %s %s: статус %s", kind, ref, resp.status_code)
                continue
            ids = extract_ids(resp.text)
            for position, app_id in enumerate(ids, start=1):
                found.setdefault(app_id, {
                    "app_id": app_id,
                    "source_kind": kind,
                    "source_ref": ref,
                    "position": position,
                })
    finally:
        if own_client:
            client.close()
    return list(found.values())


def search(query: str, lang: str = "ru", country: str = "ru", n_hits: int = 30) -> list[dict]:
    """Поиск Google Play. В выдаче нет счётчиков оценок — только то, что отдаёт страница."""
    if not _configured:
        configure()
    from google_play_scraper import search as gp_search

    return gp_search(query, lang=lang, country=country, n_hits=n_hits)


def card(app_id: str, lang: str = "ru", country: str = "ru") -> dict | None:
    """Карточка игры. None — страницы нет (404), это не «игры не существует»."""
    if not _configured:
        configure()
    from google_play_scraper import app as gp_app
    from google_play_scraper.exceptions import NotFoundError

    try:
        return gp_app(app_id, lang=lang, country=country)
    except NotFoundError:
        return None


def normalize_card(card: dict) -> dict:
    """Плоские поля карточки для хранения и сравнения.

    `realInstalls` сюда не попадает: это недокументированное поле, и как метрика
    спроса оно не используется. Полный ответ остаётся в сыром наблюдении.
    """
    return {
        "app_id": card.get("appId"),
        "title": card.get("title"),
        "developer": card.get("developer"),
        "developer_id": card.get("developerId"),
        "genre": card.get("genre"),
        "genre_id": card.get("genreId"),
        "score": card.get("score"),
        "ratings": card.get("ratings"),
        "reviews": card.get("reviews"),
        "installs_text": card.get("installs"),
        "installs_min": card.get("minInstalls"),
        "price": card.get("price"),
        "free": card.get("free"),
        "currency": card.get("currency"),
        "offers_iap": card.get("offersIAP"),
        "ad_supported": card.get("adSupported"),
        "content_rating": card.get("contentRating"),
        "released_raw": card.get("released"),
        "updated_ts": card.get("updated"),
        "version": card.get("version"),
        "summary": card.get("summary"),
        "description": card.get("description"),
        "url": card.get("url"),
    }
