"""HTTP-клиент для www.rustore.ru.

Сайт стоит за WAF VK: при частых запросах он отвечает 302 на /challenge.html?hash429=...
Браузер проходит эту проверку сам: считает md5(hash429), добавляет его как key и получает
cookie solution429. Клиент делает то же самое, а при повторных срабатываниях делает паузу.
"""

import hashlib
import logging
import random
import time
from threading import Event
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from .config import settings

log = logging.getLogger(__name__)


class NotFound(Exception):
    pass


class FetchError(Exception):
    pass


class FetchCancelled(Exception):
    pass


class Fetcher:
    def __init__(self, delay: float | None = None, jitter: float | None = None, *, stop: Event | None = None):
        self.delay = settings.request_delay if delay is None else delay
        self.jitter = settings.request_jitter if jitter is None else jitter
        self.stop = stop
        self._last = 0.0
        self.stats = {"requests": 0, "challenges": 0, "backoffs": 0}
        self.client = httpx.Client(
            headers={
                "User-Agent": settings.user_agent,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
            },
            follow_redirects=False,
            timeout=settings.request_timeout,
        )

    def close(self):
        self.client.close()

    def _throttle(self):
        wait = self.delay + random.uniform(0, self.jitter) - (time.monotonic() - self._last)
        self._wait(max(0, wait))
        self._last = time.monotonic()

    def _wait(self, seconds: float):
        if self.stop is not None:
            if self.stop.wait(seconds):
                raise FetchCancelled()
        elif seconds > 0:
            time.sleep(seconds)

    def _request(self, url: str) -> httpx.Response:
        self._throttle()
        self.stats["requests"] += 1
        return self.client.get(url)

    def _solve_challenge(self, page_url: str, location: str) -> None:
        self.stats["challenges"] += 1
        challenge_url = urljoin(page_url, location)
        params = parse_qs(urlparse(challenge_url).query)
        hash429 = (params.get("hash429") or [""])[0]
        if not hash429:
            raise FetchError("challenge without hash429")
        key = hashlib.md5(hash429.encode()).hexdigest()
        sep = "&" if "?" in challenge_url else "?"
        resp = self._request(f"{challenge_url}{sep}key={key}")
        log.info("WAF challenge -> %s", resp.status_code)

    def get(self, path: str) -> str:
        """Возвращает HTML страницы. Сам проходит проверку WAF и повторяет при сбоях."""
        url = urljoin(settings.base_url, path)
        challenges_in_row = 0
        for attempt in range(1, settings.max_attempts * 3 + 1):
            try:
                resp = self._request(url)
            except httpx.HTTPError as e:
                log.warning("network error %s: %s", url, e)
                self._backoff(attempt)
                continue

            loc = resp.headers.get("location", "")
            if resp.status_code in (301, 302, 303, 307, 308) and "challenge.html" in loc:
                challenges_in_row += 1
                if challenges_in_row > 2:
                    # Проверка срабатывает подряд: сайт просит сбавить темп.
                    self._backoff(challenges_in_row)
                self._solve_challenge(url, loc)
                continue
            if resp.status_code in (301, 302, 307, 308) and loc:
                url = urljoin(url, loc)
                continue
            if resp.status_code == 404:
                raise NotFound(url)
            if resp.status_code == 429 or resp.status_code >= 500:
                self._backoff(attempt)
                continue
            if resp.status_code != 200:
                raise FetchError(f"{resp.status_code} {url}")
            return resp.text
        raise FetchError(f"gave up on {url}")

    def _backoff(self, n: int):
        self.stats["backoffs"] += 1
        pause = min(300, 15 * 2 ** min(n, 5)) + random.uniform(0, 5)
        log.warning("backoff %.0fs", pause)
        self._wait(pause)
