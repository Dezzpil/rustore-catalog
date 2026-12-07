ALTER TABLE researches
    ADD COLUMN IF NOT EXISTS analysis_scope_confirmed BOOLEAN NOT NULL DEFAULT false;
