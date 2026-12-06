-- Модуль «Гэп Google Play → RuStore»: запуск сравнения, задачи, неизменяемые наблюдения,
-- оценки кандидатов, предложенные связи и журнал решений человека.
-- Файл идемпотентен: повторное применение ничего не меняет и ничего не удаляет.
-- Карточки Google Play в `games` не попадают: у таблиц модуля нет внешних ключей на каталог,
-- а найденные вне локального среза карточки RuStore хранятся здесь как наблюдения.

-- Запуск сравнения. Состав выборки и версии правил фиксируются на старте: завершённый
-- отчёт не должен меняться, когда каталог обновится.
CREATE TABLE IF NOT EXISTS gap_runs (
    id                BIGSERIAL PRIMARY KEY,
    status            TEXT NOT NULL DEFAULT 'planned'
                      CHECK (status IN ('planned','running','partial','finished','failed','cancelled')),
    scope             JSONB NOT NULL DEFAULT '{}',   -- жанры, хабы, глубина страниц
    lang              TEXT NOT NULL DEFAULT 'ru',
    country           TEXT NOT NULL DEFAULT 'ru',
    sources           JSONB NOT NULL DEFAULT '{}',   -- какие источники и какими версиями
    budget            JSONB NOT NULL DEFAULT '{}',   -- лимиты запросов, карточек, времени
    rule_versions     JSONB NOT NULL DEFAULT '{}',   -- версии алгоритмов сопоставления
    taxonomy_version  TEXT,                          -- релиз таксономии механик, если используется
    note              TEXT,
    started_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ
);

-- Задача внутри запуска. Ключ защищает от дублей при повторе: та же задача не ставится дважды.
CREATE TABLE IF NOT EXISTS gap_tasks (
    id           BIGSERIAL PRIMARY KEY,
    run_id       BIGINT NOT NULL REFERENCES gap_runs(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('discover','card','search','compute')),
    key          TEXT NOT NULL,                 -- "genre:GAME_PUZZLE", "card:com.x", "search:clash"
    input        JSONB NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','running','done','failed','cancelled')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    result       JSONB,
    started_at   TIMESTAMPTZ,
    finished_at  TIMESTAMPTZ,
    heartbeat_at TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, kind, key)
);
CREATE INDEX IF NOT EXISTS gap_tasks_pending_idx ON gap_tasks(run_id, status, id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS gap_tasks_running_idx ON gap_tasks(heartbeat_at) WHERE status = 'running';

-- Наблюдение: один факт получения данных из магазина. Только добавление.
-- `fetch_key` — идентификатор получения: повторная обработка того же события не создаёт
-- новое наблюдение, а новое получение (даже неизменившейся карточки) — создаёт.
-- `source_event_at` остаётся NULL, если время события у источника неизвестно: дата импорта
-- вместо него не подставляется.
CREATE TABLE IF NOT EXISTS gap_observations (
    id               BIGSERIAL PRIMARY KEY,
    store            TEXT NOT NULL CHECK (store IN ('google_play','rustore')),
    external_id      TEXT,                       -- appId в Google Play, package name в RuStore
    query            TEXT,                       -- для наблюдений поиска
    context          JSONB NOT NULL DEFAULT '{}',-- страна, язык, источник, позиция на странице
    fetch_key        TEXT NOT NULL,
    content_hash     TEXT,
    source_event_at  TIMESTAMPTZ,
    fetched_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    normalized       JSONB,
    raw              JSONB,
    provenance       JSONB NOT NULL DEFAULT '{}',-- откуда импорт: адаптер, версия, ручной ввод
    task_id          BIGINT REFERENCES gap_tasks(id) ON DELETE SET NULL,
    UNIQUE (store, fetch_key)
);
CREATE INDEX IF NOT EXISTS gap_observations_external_idx ON gap_observations(store, external_id);
CREATE INDEX IF NOT EXISTS gap_observations_query_idx ON gap_observations(store, query)
    WHERE query IS NOT NULL;

-- Оценка кандидата внутри запуска: профиль, признаки гэпа и честный статус проверки отсутствия.
-- `absence_state` никогда не получает «не найдено» из-за ошибки поиска.
CREATE TABLE IF NOT EXISTS gap_candidates (
    id             BIGSERIAL PRIMARY KEY,
    run_id         BIGINT NOT NULL REFERENCES gap_runs(id) ON DELETE CASCADE,
    gp_app_id      TEXT NOT NULL,
    observation_id BIGINT REFERENCES gap_observations(id),
    absence_state  TEXT NOT NULL DEFAULT 'not_checked'
                   CHECK (absence_state IN (
                       'not_checked',            -- внешняя проверка ещё не выполнялась
                       'not_found_in_local',     -- нет в локальной выборке, внешний поиск не выполнялся
                       'not_found_by_search',    -- поиск выполнен, его границы записаны
                       'check_limited',          -- ошибка, блокировка, неполная выдача, исчерпан бюджет
                       'found')),
    gap_flags      TEXT[] NOT NULL DEFAULT '{}', -- виды гэпа из плана, каждый со своим основанием
    profile        JSONB NOT NULL DEFAULT '{}',  -- механика, цикл, ограничения, тематика
    reasons        TEXT[] NOT NULL DEFAULT '{}',
    unknowns       TEXT[] NOT NULL DEFAULT '{}', -- что не проверено; «неизвестно» не даёт преимущества
    rule_versions  JSONB NOT NULL DEFAULT '{}',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, gp_app_id)
);
CREATE INDEX IF NOT EXISTS gap_candidates_flags_gin ON gap_candidates USING GIN(gap_flags);
CREATE INDEX IF NOT EXISTS gap_candidates_absence_idx ON gap_candidates(run_id, absence_state);

-- Предложенная связь карточек. Это вычисляемый результат: решение человека лежит в gap_decisions
-- и этим пересчётом не стирается.
CREATE TABLE IF NOT EXISTS gap_links (
    id                BIGSERIAL PRIMARY KEY,
    run_id            BIGINT NOT NULL REFERENCES gap_runs(id) ON DELETE CASCADE,
    gp_app_id         TEXT NOT NULL,
    rustore_package   TEXT NOT NULL,             -- без FK на games: карточка может быть вне каталога
    relation          TEXT NOT NULL CHECK (relation IN (
                          'same_package',       -- тот же пакет
                          'other_build',        -- подтверждённая другая сборка
                          'possible_match',     -- возможное совпадение, требует человека
                          'direct_analog',      -- совпадают механика и элемент игрового цикла
                          'related')),          -- смежная игра: общего жанра или темы мало
    confidence        TEXT CHECK (confidence IN ('high','medium','low')),
    evidence          JSONB NOT NULL DEFAULT '{}',
    evidence_hash     TEXT,
    algorithm_version TEXT,
    observation_id    BIGINT REFERENCES gap_observations(id),
    needs_recheck     BOOLEAN NOT NULL DEFAULT false, -- новые данные противоречат решению человека
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, gp_app_id, rustore_package)
);
CREATE INDEX IF NOT EXISTS gap_links_gp_idx ON gap_links(gp_app_id);
CREATE INDEX IF NOT EXISTS gap_links_rustore_idx ON gap_links(rustore_package);

-- Журнал решений человека. Только добавление: у решения стабильный ключ субъекта, поэтому
-- оно действует между запусками, а не привязано к run_id.
-- Отбор кандидата и подтверждение факта — разные действия, поэтому у них разный `kind`.
CREATE TABLE IF NOT EXISTS gap_decisions (
    id           BIGSERIAL PRIMARY KEY,
    subject_kind TEXT NOT NULL CHECK (subject_kind IN ('game','pair','mechanic_profile')),
    subject_key  TEXT NOT NULL,                  -- appId, "appId|package" или slug профиля
    kind         TEXT NOT NULL CHECK (kind IN ('candidate','link','fact')),
    verdict      TEXT NOT NULL CHECK (verdict IN ('confirmed','rejected','unsure')),
    claim        TEXT,                           -- для факта: что именно утверждается
    basis        TEXT,                           -- основание: ручная проверка, карточка, наблюдение
    note         TEXT,
    author       TEXT,
    evidence     JSONB NOT NULL DEFAULT '{}',    -- ссылки на наблюдения и результаты разбора
    applies_to   JSONB NOT NULL DEFAULT '{}',    -- версия/дата/хеш, к которым относится утверждение
    versions     JSONB NOT NULL DEFAULT '{}',    -- использованные версии правил и таксономии
    decided_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS gap_decisions_subject_idx ON gap_decisions(subject_kind, subject_key, kind, decided_at DESC, id DESC);

-- Связь вместе с последним решением человека. effective_state — то, что показывается в интерфейсе:
-- пересчёт не возвращает отклонённую связь в подтверждённые.
CREATE OR REPLACE VIEW v_gap_links AS
SELECT l.id,
       l.run_id,
       l.gp_app_id,
       l.rustore_package,
       l.relation,
       l.confidence,
       l.evidence,
       l.evidence_hash,
       l.algorithm_version,
       l.observation_id,
       l.needs_recheck,
       d.id          AS decision_id,
       d.verdict     AS human_verdict,
       d.decided_at  AS human_decided_at,
       CASE
           WHEN l.needs_recheck THEN 'needs_recheck'
           WHEN d.verdict = 'confirmed' THEN 'confirmed'
           WHEN d.verdict = 'rejected' THEN 'rejected'
           WHEN d.verdict = 'unsure' THEN 'unsure'
           ELSE 'proposed'
       END AS effective_state
FROM gap_links l
LEFT JOIN LATERAL (
    SELECT dd.id, dd.verdict, dd.decided_at
    FROM gap_decisions dd
    WHERE dd.subject_kind = 'pair'
      AND dd.subject_key = l.gp_app_id || '|' || l.rustore_package
      AND dd.kind = 'link'
    ORDER BY dd.decided_at DESC, dd.id DESC
    LIMIT 1
) d ON true;

-- Кандидаты с последним решением по отбору: «отобран» и «отклонён» не зависят от позиции строки.
CREATE OR REPLACE VIEW v_gap_candidates AS
SELECT c.id,
       c.run_id,
       c.gp_app_id,
       c.observation_id,
       c.absence_state,
       c.gap_flags,
       c.profile,
       c.reasons,
       c.unknowns,
       c.rule_versions,
       c.created_at,
       c.updated_at,
       d.id         AS decision_id,
       d.verdict    AS pick_verdict,
       d.decided_at AS pick_decided_at
FROM gap_candidates c
LEFT JOIN LATERAL (
    SELECT dd.id, dd.verdict, dd.decided_at
    FROM gap_decisions dd
    WHERE dd.subject_kind = 'game'
      AND dd.subject_key = c.gp_app_id
      AND dd.kind = 'candidate'
    ORDER BY dd.decided_at DESC, dd.id DESC
    LIMIT 1
) d ON true;
