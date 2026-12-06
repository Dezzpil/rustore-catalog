import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


def _env_path(name: str, default: str) -> str:
    return os.path.expanduser(os.environ.get(name, default))


@dataclass
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "DATABASE_URL", "postgresql://rustore:rustore@localhost:5433/rustore"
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


    # --- Разбор игр: очередь, устройство, агент ---
    # Воркер с adb и qodercli живёт только на хосте; API эти настройки читает,
    # чтобы отдавать кадры из каталога сессий и показывать состояние очереди.
    analysis_enabled: bool = field(default_factory=lambda: _env_bool("ANALYSIS_ENABLED", False))
    analysis_session_dir: str = field(default_factory=lambda: _env_path("ANALYSIS_SESSION_DIR", "var/analysis"))
    analysis_device_driver: str = field(default_factory=lambda: os.environ.get("ANALYSIS_DEVICE_DRIVER", "adb"))
    analysis_adb_path: str = field(
        default_factory=lambda: _env_path("ANALYSIS_ADB_PATH", "~/.local/opt/android-sdk/platform-tools/adb")
    )
    analysis_qodercli_path: str = field(
        default_factory=lambda: _env_path("ANALYSIS_QODERCLI_PATH", "~/.local/bin/qodercli")
    )
    analysis_devices: list[str] = field(default_factory=lambda: _env_list("ANALYSIS_DEVICES"))
    analysis_avds: list[str] = field(default_factory=lambda: _env_list("ANALYSIS_AVDS"))
    analysis_allow_emulator: bool = field(default_factory=lambda: _env_bool("ANALYSIS_ALLOW_EMULATOR", False))
    analysis_device_policy: str = field(
        default_factory=lambda: os.environ.get("ANALYSIS_DEVICE_POLICY", "phone_first")
    )
    analysis_max_parallel: int = field(default_factory=lambda: _env_int("ANALYSIS_MAX_PARALLEL", 1))
    analysis_store_package: str = field(
        default_factory=lambda: os.environ.get("ANALYSIS_STORE_PACKAGE", "ru.vk.store")
    )
    analysis_allowed_hosts: list[str] = field(
        default_factory=lambda: _env_list("ANALYSIS_ALLOWED_HOSTS", "apps.rustore.ru,www.rustore.ru")
    )
    analysis_package_allowlist: list[str] = field(
        default_factory=lambda: _env_list("ANALYSIS_PACKAGE_ALLOWLIST")
    )
    analysis_android_user: int = field(default_factory=lambda: _env_int("ANALYSIS_ANDROID_USER", 0))
    analysis_install_timeout: int = field(default_factory=lambda: _env_int("ANALYSIS_INSTALL_TIMEOUT", 900))
    analysis_boot_timeout: int = field(default_factory=lambda: _env_int("ANALYSIS_BOOT_TIMEOUT", 300))
    analysis_heartbeat_sec: int = field(default_factory=lambda: _env_int("ANALYSIS_HEARTBEAT_SEC", 15))
    analysis_stale_sec: int = field(default_factory=lambda: _env_int("ANALYSIS_STALE_SEC", 180))
    analysis_min_battery: int = field(default_factory=lambda: _env_int("ANALYSIS_MIN_BATTERY", 25))
    analysis_min_free_mb: int = field(default_factory=lambda: _env_int("ANALYSIS_MIN_FREE_MB", 1500))
    analysis_allow_cellular: bool = field(default_factory=lambda: _env_bool("ANALYSIS_ALLOW_CELLULAR", False))
    # Владелец держит игры на телефоне сам: удаление чужой установки запускало
    # повторный поход в RuStore (прогон №9), поэтому по умолчанию не удаляем ничего.
    analysis_uninstall_after: bool = field(default_factory=lambda: _env_bool("ANALYSIS_UNINSTALL_AFTER", False))
    # Личный телефон с платёжным средством: страница стора — чужой интерфейс с
    # реальными ценами. В RuStore ходим только по явной просьбе владельца.
    analysis_allow_store_navigation: bool = field(
        default_factory=lambda: _env_bool("ANALYSIS_ALLOW_STORE_NAVIGATION", False)
    )
    analysis_off_limits_packages: list[str] = field(
        default_factory=lambda: _env_list(
            "ANALYSIS_OFF_LIMITS_PACKAGES",
            "ru.vk.store,com.android.vending,com.sec.android.app.samsungapps,"
            "com.huawei.appmarket,com.xiaomi.market,com.android.chrome,org.mozilla.firefox",
        )
    )
    analysis_evidence_max_mb: int = field(default_factory=lambda: _env_int("ANALYSIS_EVIDENCE_MAX_MB", 2))
    # Зрительный канал: пиксели кадра читает локальная модель, агент получает только текст.
    # Файлы var/analysis/<job>/ агенту не открываются — Read остаётся запрещён.
    analysis_vision_enabled: bool = field(default_factory=lambda: _env_bool("ANALYSIS_VISION_ENABLED", True))
    analysis_vision_base_url: str = field(
        default_factory=lambda: os.environ.get("ANALYSIS_VISION_BASE_URL", "http://127.0.0.1:11434")
    )
    analysis_vision_model: str = field(
        default_factory=lambda: os.environ.get("ANALYSIS_VISION_MODEL", "ministral-3:8b")
    )
    analysis_vision_timeout_sec: int = field(default_factory=lambda: _env_int("ANALYSIS_VISION_TIMEOUT_SEC", 90))
    analysis_vision_max_chars: int = field(default_factory=lambda: _env_int("ANALYSIS_VISION_MAX_CHARS", 2000))
    analysis_vision_allow_remote: bool = field(
        default_factory=lambda: _env_bool("ANALYSIS_VISION_ALLOW_REMOTE", False)
    )
    # Координаты надписей на кадре: зрительный канал читает текст, но не умеет
    # говорить, где он лежит. tesseract живёт в пользовательском каталоге — root не нужен.
    analysis_tesseract_path: str = field(
        default_factory=lambda: _env_path("ANALYSIS_TESSERACT_PATH", "tesseract")
    )
    analysis_tessdata_prefix: str = field(
        default_factory=lambda: os.environ.get("ANALYSIS_TESSDATA_PREFIX", "")
    )
    analysis_tesseract_lang: str = field(default_factory=lambda: os.environ.get("ANALYSIS_TESSERACT_LANG", "rus"))
    # Бюджеты времени учитывают зрительный канал: переписка кадра измерялась в
    # 17,7 с на локальной модели, поэтому скан — это ~20 жестов и ~10 кадров, а не 300 секунд.
    analysis_scan_time_budget_sec: int = field(
        default_factory=lambda: _env_int("ANALYSIS_SCAN_TIME_BUDGET_SEC", 600)
    )
    analysis_scan_action_budget: int = field(default_factory=lambda: _env_int("ANALYSIS_SCAN_ACTION_BUDGET", 60))
    analysis_deep_dive_time_budget_sec: int = field(
        default_factory=lambda: _env_int("ANALYSIS_DEEP_DIVE_TIME_BUDGET_SEC", 2400)
    )
    analysis_deep_dive_action_budget: int = field(
        default_factory=lambda: _env_int("ANALYSIS_DEEP_DIVE_ACTION_BUDGET", 250)
    )
    analysis_agent_timeout_sec: int = field(default_factory=lambda: _env_int("ANALYSIS_AGENT_TIMEOUT_SEC", 3300))
    analysis_agent_max_output_tokens: int = field(
        default_factory=lambda: _env_int("ANALYSIS_AGENT_MAX_OUTPUT_TOKENS", 8000)
    )
    analysis_max_attempts: int = field(default_factory=lambda: _env_int("ANALYSIS_MAX_ATTEMPTS", 3))
    analysis_taxonomy_version: str = field(
        default_factory=lambda: os.environ.get("ANALYSIS_TAXONOMY_VERSION", "2026.12")
    )
    analysis_network_policy: str = field(
        default_factory=lambda: os.environ.get("ANALYSIS_NETWORK_POLICY", "game_only")
    )
    analysis_tick_sec: float = field(default_factory=lambda: _env_float("ANALYSIS_TICK_SEC", 5))
    analysis_draft_rebuild_min: int = field(default_factory=lambda: _env_int("ANALYSIS_DRAFT_REBUILD_MIN", 360))


settings = Settings()
