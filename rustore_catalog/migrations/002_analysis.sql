-- Очередь разбора игр: черновик кандидатов, задачи, результаты, доказательства,
-- пул устройств, таксономия механик и единый рубильник.
-- Файл идемпотентен: повторное применение ничего не меняет и ничего не удаляет.

-- Черновик очереди: кандидаты, посчитанные системой и ждущие решения владельца.
-- Очередь не собирается автопилотом: в работу строка уходит только после утверждения.
CREATE TABLE IF NOT EXISTS analysis_drafts (
    id           BIGSERIAL PRIMARY KEY,
    package_name TEXT NOT NULL REFERENCES games(package_name) ON DELETE CASCADE,
    mode         TEXT NOT NULL CHECK (mode IN ('scan','deep_dive')),
    state        TEXT NOT NULL DEFAULT 'suggested' CHECK (state IN ('suggested','approved','dismissed')),
    score        NUMERIC,                      -- сумма взвешенных частей, см. CANDIDATE_WEIGHTS
    score_parts  JSONB NOT NULL DEFAULT '{}',  -- части скоринга и исходные числа карточки
    reasons      TEXT[] NOT NULL DEFAULT '{}', -- человекочитаемые причины для карточки
    computed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at   TIMESTAMPTZ,                  -- когда владелец решил: утвердил или отклонил
    UNIQUE (package_name, mode)
);

-- Постоянный список работы. К crawl_runs не привязан: это не однократный обход,
-- а очередь, которую можно пополнять и разбирать в любом порядке.
CREATE TABLE IF NOT EXISTS analysis_jobs (
    id                BIGSERIAL PRIMARY KEY,
    package_name      TEXT NOT NULL REFERENCES games(package_name),
    mode              TEXT NOT NULL CHECK (mode IN ('scan','deep_dive')),
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending','running','done','failed','blocked','skipped','cancelled')),
    origin            TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('draft','manual','cli')),
    priority          INTEGER NOT NULL DEFAULT 0,
    attempts          INTEGER NOT NULL DEFAULT 0,
    error             TEXT,
    blocked_reason    TEXT CHECK (blocked_reason IN (
                          'forced_login','region_locked','device_incompatible','no_install_button',
                          'store_client_missing','not_enough_storage','device_locked','battery_low',
                          'cellular_only','multiplayer_discovered','timeout',
                          -- исходы установки, которые порождает слой устройства
                          'install_interrupted','store_client_crashed','package_out_of_allowlist')),
    depends_on_job_id BIGINT REFERENCES analysis_jobs(id), -- deep_dive не стартует без готового scan
    device_serial     TEXT,
    claimed_at        TIMESTAMPTZ,
    started_at        TIMESTAMPTZ,
    finished_at       TIMESTAMPTZ,
    heartbeat_at      TIMESTAMPTZ,             -- пишет каждый вызов playctl: сторож осиротевших running
    time_budget_sec   INTEGER,
    action_budget     INTEGER,
    actions_used      INTEGER NOT NULL DEFAULT 0,
    budget_started_at TIMESTAMPTZ,
    taxonomy_version  TEXT,
    network_policy    TEXT,
    installed_by_job  BOOLEAN NOT NULL DEFAULT false,
    target_ver_code   BIGINT,
    earliest_at       TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Одна открытая задача на игру и режим: повторная постановка в очередь не нужна
CREATE UNIQUE INDEX IF NOT EXISTS analysis_jobs_open_uq ON analysis_jobs(package_name, mode)
    WHERE status IN ('pending','running');
CREATE INDEX IF NOT EXISTS analysis_jobs_pending_idx ON analysis_jobs(priority DESC, id)
    WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS analysis_jobs_running_idx ON analysis_jobs(heartbeat_at)
    WHERE status = 'running';

-- Релиз таксономии механик: набор slug'ов, на котором считались результаты.
-- Портфель сравним только внутри одного релиза, поэтому версия закрепляется за задачей.
CREATE TABLE IF NOT EXISTS taxonomy_releases (
    version     TEXT PRIMARY KEY,
    released_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    note        TEXT,
    tag_ids     TEXT[] NOT NULL DEFAULT '{}',
    tag_count   INTEGER NOT NULL DEFAULT 0
);

-- Справочник механик. Агент предлагает новые slug'и со статусом proposed,
-- в релиз они попадают только после решения владельца.
CREATE TABLE IF NOT EXISTS mechanic_tags (
    id                    TEXT PRIMARY KEY,   -- slug: match3, deckbuilder
    name                  TEXT NOT NULL,
    definition            TEXT,
    parent_id             TEXT,               -- slug родительской механики
    aliases               TEXT[] NOT NULL DEFAULT '{}',
    status                TEXT NOT NULL DEFAULT 'proposed'
                          CHECK (status IN ('approved','proposed','retired')),
    proposed_by_result_id BIGINT,             -- результат, который предложил тег
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_at           TIMESTAMPTZ
);

-- Результат одной попытки разбора. Сырой ответ агента лежит в raw целиком.
CREATE TABLE IF NOT EXISTS analysis_results (
    id                      BIGSERIAL PRIMARY KEY,
    job_id                  BIGINT NOT NULL REFERENCES analysis_jobs(id),
    attempt                 INTEGER NOT NULL DEFAULT 1,
    package_name            TEXT NOT NULL REFERENCES games(package_name),
    mode                    TEXT NOT NULL CHECK (mode IN ('scan','deep_dive')),
    status                  TEXT NOT NULL CHECK (status IN ('ok','partial')),
    taxonomy_version        TEXT REFERENCES taxonomy_releases(version),
    core_loop               TEXT,
    primary_mechanic        TEXT,
    mechanic_tags           TEXT[] NOT NULL DEFAULT '{}',
    unmapped_tags           TEXT[] NOT NULL DEFAULT '{}',
    monetization            TEXT,
    ad_formats              TEXT[] NOT NULL DEFAULT '{}',
    offline_playable        BOOLEAN,
    is_multiplayer_observed BOOLEAN,                    -- обратный канал для гейта мультиплеера; NULL = не проверяли
    mvp_size_class          TEXT CHECK (mvp_size_class IN ('xs','s','m','l','xl')),
    mvp_person_days         INTEGER,
    mvp_confidence          TEXT,
    coverage_percent        SMALLINT,
    evidence_count          INTEGER,
    duration_sec            INTEGER,
    actions_used            INTEGER,
    app_version_name        TEXT,
    app_ver_code            BIGINT,
    device_serial           TEXT,
    session_id              TEXT,
    transcript_path         TEXT,
    warnings                TEXT[] NOT NULL DEFAULT '{}',
    raw                     JSONB,             -- дословный ответ агента
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS analysis_results_mechanic_tags_gin ON analysis_results USING GIN(mechanic_tags);

-- Доказательства: кадры, дампы, выдержки транскрипта. Хранятся только те, на которые ссылается observed.
CREATE TABLE IF NOT EXISTS analysis_evidence (
    id              BIGSERIAL PRIMARY KEY,
    result_id       BIGINT NOT NULL REFERENCES analysis_results(id) ON DELETE CASCADE,
    evidence_id     TEXT NOT NULL,            -- F-003, U-011: то, чем агент ссылается на улику
    kind            TEXT NOT NULL CHECK (kind IN ('frame','uiautomator','transcript','note')),
    ordinal         INTEGER NOT NULL DEFAULT 0,
    path            TEXT,                     -- относительно корня разбора, не абсолютный
    caption         TEXT,
    claim_count     INTEGER NOT NULL DEFAULT 0,
    suppressed      BOOLEAN NOT NULL DEFAULT false, -- кадр не записан: на нём личные данные
    suppress_reason TEXT,
    UNIQUE (result_id, evidence_id)
);

-- Пул устройств: ёмкость очереди равна числу реально подключённых устройств.
CREATE TABLE IF NOT EXISTS analysis_devices (
    serial         TEXT PRIMARY KEY,
    kind           TEXT NOT NULL CHECK (kind IN ('phone','avd')),
    status         TEXT NOT NULL DEFAULT 'offline'
                   CHECK (status IN ('free','busy','offline','quarantine')),
    job_id         BIGINT,                    -- задача, которая сейчас держит устройство
    android_release TEXT,
    screen         TEXT,
    density        INTEGER,
    battery_pct    SMALLINT,
    wifi           BOOLEAN,
    last_seen_at   TIMESTAMPTZ
);

-- Единый рубильник: одна строка, id всегда истинный
CREATE TABLE IF NOT EXISTS analysis_control (
    id         BOOLEAN PRIMARY KEY DEFAULT true CHECK (id),
    paused     BOOLEAN NOT NULL DEFAULT false,
    note       TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Обратный индекс по тегам: нужен гейту мультиплеера и фильтру каталога
CREATE INDEX IF NOT EXISTS game_tags_tag_id_idx ON game_tags(tag_id);

-- Последний успешный результат по игре и режиму: основа портфеля
CREATE OR REPLACE VIEW v_analysis_latest AS
SELECT DISTINCT ON (r.package_name, r.mode) r.*
FROM analysis_results r
WHERE r.status = 'ok'
ORDER BY r.package_name, r.mode, r.created_at DESC, r.id DESC;
