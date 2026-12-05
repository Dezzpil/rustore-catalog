import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "DATABASE_URL", "postgresql://rustore:rustore@localhost:5432/rustore"
        )
    )
    base_url: str = field(default_factory=lambda: os.environ.get("RUSTORE_BASE_URL", "https://www.rustore.ru"))
    # Пауза между запросами к RuStore, секунды. Ниже ~1 с сайт начинает чаще включать проверку.
    request_delay: float = field(default_factory=lambda: _env_float("CRAWL_DELAY", 1.2))
    request_jitter: float = field(default_factory=lambda: _env_float("CRAWL_JITTER", 0.6))
    request_timeout: float = field(default_factory=lambda: _env_float("CRAWL_TIMEOUT", 30))
    max_attempts: int = field(default_factory=lambda: _env_int("CRAWL_MAX_ATTEMPTS", 4))
    # Сколько страниц «популярных» брать на жанр (36 игр на странице). 0 = все страницы.
    max_pages: int = field(default_factory=lambda: _env_int("CRAWL_MAX_PAGES", 10))
    # Ограничение списка жанров, через запятую (пусто = все)
    categories: list[str] = field(
        default_factory=lambda: [c.strip() for c in os.environ.get("CRAWL_CATEGORIES", "").split(",") if c.strip()]
    )
    user_agent: str = field(
        default_factory=lambda: os.environ.get(
            "CRAWL_USER_AGENT",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        )
    )


settings = Settings()
