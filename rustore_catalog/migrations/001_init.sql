-- Справочник жанров (категорий) RuStore
CREATE TABLE IF NOT EXISTS categories (
    id          TEXT PRIMARY KEY,          -- нормализованный id в нижнем регистре: puzzle, boardandcard
    source_id   TEXT NOT NULL,             -- id как в RuStore: boardAndCard
    name        TEXT,                      -- «Головоломки»
    icon_url    TEXT,
    total_games INTEGER,                   -- totalElements из последнего обхода списка
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Справочник тематик (seoTags RuStore: «Автомобили», «Гиперказуальная игра»)
CREATE TABLE IF NOT EXISTS tags (
    id     INTEGER PRIMARY KEY,
    label  TEXT NOT NULL
);

-- Игра: последнее известное состояние карточки
CREATE TABLE IF NOT EXISTS games (
    package_name       TEXT PRIMARY KEY,
    app_id             BIGINT,
    name               TEXT NOT NULL,
    url                TEXT NOT NULL,
    short_description  TEXT,
    full_description   TEXT,
    whats_new          TEXT,
    company_name       TEXT,
    public_company_id  TEXT,
    main_category      TEXT REFERENCES categories(id),
    price              NUMERIC,
    age_rating         TEXT,
    file_size          BIGINT,
    version_name       TEXT,
    min_android        TEXT,
    device_types       TEXT[],
    app_updated_at     TIMESTAMPTZ,
    icon_url           TEXT,
    video_url          TEXT,
    screenshots        JSONB NOT NULL DEFAULT '[]',
    labels             JSONB NOT NULL DEFAULT '[]',
    rating_avg         NUMERIC(4,2),
    rating_votes       INTEGER,
    downloads_text     TEXT,               -- как на сайте: «до 100 тыс»
    downloads_min      BIGINT,             -- «100 тыс +» -> 100000; «до 100 тыс» -> NULL
    downloads_max      BIGINT,             -- «до 100 тыс» -> 100000; «100 тыс +» -> NULL
    downloads_bucket   BIGINT,             -- ключ сортировки: «100 тыс +» = 100000, «до 100 тыс» = 99999
    weekly_downloads   INTEGER,
    monthly_downloads  INTEGER,
    raw                JSONB,              -- исходный объект app со страницы
    first_seen_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    detail_fetched_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS games_main_category_idx ON games(main_category);
CREATE INDEX IF NOT EXISTS games_monthly_idx ON games(monthly_downloads DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS game_categories (
    package_name TEXT REFERENCES games(package_name) ON DELETE CASCADE,
    category_id  TEXT REFERENCES categories(id),
    PRIMARY KEY (package_name, category_id)
);

CREATE TABLE IF NOT EXISTS game_tags (
    package_name TEXT REFERENCES games(package_name) ON DELETE CASCADE,
    tag_id       INTEGER REFERENCES tags(id),
    PRIMARY KEY (package_name, tag_id)
);

-- Запуски сборщика
CREATE TABLE IF NOT EXISTS crawl_runs (
    id                 SERIAL PRIMARY KEY,
    started_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at        TIMESTAMPTZ,
    status             TEXT NOT NULL DEFAULT 'running',   -- running | stopped | finished | failed
    max_pages          INTEGER,                           -- лимит страниц на жанр, 0 = все
    params             JSONB NOT NULL DEFAULT '{}'
);

-- Очередь задач: позволяет прерывать и продолжать обход
CREATE TABLE IF NOT EXISTS crawl_tasks (
    id          BIGSERIAL PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES crawl_runs(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,            -- categories | list | detail
    key         TEXT NOT NULL,            -- для list: "puzzle:3", для detail: package_name
    priority    INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending | running | done | failed | gone
    attempts    INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, kind, key)
);
CREATE INDEX IF NOT EXISTS crawl_tasks_pending_idx ON crawl_tasks(run_id, status, priority DESC, id);

-- Место игры в списке «популярные» жанра в конкретном запуске
CREATE TABLE IF NOT EXISTS category_rankings (
    run_id       INTEGER REFERENCES crawl_runs(id) ON DELETE CASCADE,
    category_id  TEXT REFERENCES categories(id),
    position     INTEGER NOT NULL,        -- 1 = самая популярная
    package_name TEXT NOT NULL,
    PRIMARY KEY (run_id, category_id, position)
);
CREATE INDEX IF NOT EXISTS category_rankings_pkg_idx ON category_rankings(package_name);

-- История метрик игры по запускам
CREATE TABLE IF NOT EXISTS game_snapshots (
    run_id            INTEGER REFERENCES crawl_runs(id) ON DELETE CASCADE,
    package_name      TEXT REFERENCES games(package_name) ON DELETE CASCADE,
    captured_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    rating_avg        NUMERIC(4,2),
    rating_votes      INTEGER,
    downloads_text    TEXT,
    downloads_bucket  BIGINT,
    weekly_downloads  INTEGER,
    monthly_downloads INTEGER,
    version_name      TEXT,
    PRIMARY KEY (run_id, package_name)
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    name       TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
