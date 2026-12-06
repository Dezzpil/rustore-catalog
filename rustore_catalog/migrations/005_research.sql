CREATE TABLE IF NOT EXISTS researches (
    id BIGSERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    genres TEXT[] NOT NULL,
    seed_package TEXT,
    selected_package TEXT,
    stage TEXT NOT NULL CHECK (stage IN ('shortlist','collect','choose','deep','idea','complete')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS research_games (
    research_id BIGINT NOT NULL REFERENCES researches(id) ON DELETE CASCADE,
    package TEXT NOT NULL,
    card JSONB NOT NULL,
    eligibility TEXT NOT NULL CHECK (eligibility IN ('eligible','excluded','unknown','discovered','seed')),
    reasons TEXT[] NOT NULL DEFAULT '{}',
    candidate_note TEXT,
    PRIMARY KEY (research_id, package)
);

CREATE TABLE IF NOT EXISTS research_assets (
    id BIGSERIAL PRIMARY KEY,
    research_id BIGINT NOT NULL REFERENCES researches(id) ON DELETE CASCADE,
    mime TEXT NOT NULL,
    tool TEXT NOT NULL,
    caption TEXT NOT NULL,
    digest TEXT NOT NULL,
    data BYTEA NOT NULL,
    UNIQUE (research_id, digest, tool, caption)
);

CREATE TABLE IF NOT EXISTS research_cards (
    research_id BIGINT NOT NULL,
    package TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('found','empty','no_section','unavailable')),
    source TEXT NOT NULL,
    note TEXT NOT NULL,
    asset_id BIGINT REFERENCES research_assets(id),
    recommendations TEXT[] NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (research_id, package),
    FOREIGN KEY (research_id, package) REFERENCES research_games(research_id, package)
);

CREATE TABLE IF NOT EXISTS research_relations (
    research_id BIGINT NOT NULL,
    candidate TEXT NOT NULL,
    package TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (relation IN ('clone','analog','uncertain','unrelated')),
    note TEXT NOT NULL,
    PRIMARY KEY (research_id, candidate, package),
    FOREIGN KEY (research_id, candidate) REFERENCES research_games(research_id, package),
    FOREIGN KEY (research_id, package) REFERENCES research_games(research_id, package)
);

CREATE TABLE IF NOT EXISTS research_events (
    id BIGSERIAL PRIMARY KEY,
    research_id BIGINT NOT NULL REFERENCES researches(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    detail JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS research_events_history ON research_events (research_id, id);

CREATE TABLE IF NOT EXISTS research_targets (
    research_id BIGINT NOT NULL,
    package TEXT NOT NULL,
    position INTEGER NOT NULL,
    job_id BIGINT UNIQUE REFERENCES analysis_jobs(id),
    PRIMARY KEY (research_id, package),
    UNIQUE (research_id, position),
    FOREIGN KEY (research_id, package) REFERENCES research_games(research_id, package)
);

CREATE TABLE IF NOT EXISTS research_reports (
    id BIGSERIAL PRIMARY KEY,
    research_id BIGINT NOT NULL REFERENCES researches(id) ON DELETE CASCADE,
    content JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS research_reports_history ON research_reports (research_id, id DESC);

ALTER TABLE analysis_jobs ADD COLUMN IF NOT EXISTS research_id BIGINT REFERENCES researches(id);
