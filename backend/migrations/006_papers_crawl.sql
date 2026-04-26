-- 006_papers_crawl.sql
-- Papers crawl tables (bioRxiv / medRxiv). Columns lifted from resxiv's
-- biorxiv_papers / medrxiv_papers, trimmed to what fusion search actually
-- reads. Heavy `jatsxml` blob dropped. Generated columns (has_abstract,
-- has_published_version) dropped — rebuild on demand if needed.

CREATE SCHEMA IF NOT EXISTS papers;

-- ── bioRxiv ─────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS papers.biorxiv (
    id                                BIGSERIAL PRIMARY KEY,
    doi                               TEXT NOT NULL UNIQUE,
    title                             TEXT NOT NULL,
    authors                           TEXT,
    author_corresponding              TEXT,
    author_corresponding_institution  TEXT,
    date                              DATE NOT NULL,
    version                           TEXT,
    type                              TEXT,
    category                          TEXT,
    server                            TEXT DEFAULT 'bioRxiv',
    abstract                          TEXT,
    license                           TEXT,
    published                         TEXT,
    funder                            TEXT,
    created_at                        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at                        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    fetch_date                        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    fetch_cursor                      INTEGER,
    is_duplicate                      BOOLEAN DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_biorxiv_date              ON papers.biorxiv (date DESC);
CREATE INDEX IF NOT EXISTS idx_biorxiv_category          ON papers.biorxiv (category);
CREATE INDEX IF NOT EXISTS idx_biorxiv_category_date     ON papers.biorxiv (category, date DESC);
CREATE INDEX IF NOT EXISTS idx_biorxiv_doi               ON papers.biorxiv (doi);
CREATE INDEX IF NOT EXISTS idx_biorxiv_corresp_author    ON papers.biorxiv (author_corresponding);
CREATE INDEX IF NOT EXISTS idx_biorxiv_fetch_date        ON papers.biorxiv (fetch_date);
CREATE INDEX IF NOT EXISTS idx_biorxiv_abstract_tsv      ON papers.biorxiv USING gin (to_tsvector('english', abstract));
CREATE INDEX IF NOT EXISTS idx_biorxiv_authors_tsv       ON papers.biorxiv USING gin (to_tsvector('english', authors));

-- ── medRxiv ─────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS papers.medrxiv (
    id                                BIGSERIAL PRIMARY KEY,
    doi                               TEXT NOT NULL UNIQUE,
    title                             TEXT NOT NULL,
    authors                           TEXT,
    author_corresponding              TEXT,
    author_corresponding_institution  TEXT,
    date                              DATE NOT NULL,
    version                           TEXT,
    type                              TEXT,
    category                          TEXT,
    server                            TEXT DEFAULT 'medRxiv',
    abstract                          TEXT,
    license                           TEXT,
    published                         TEXT,
    funder                            TEXT,
    created_at                        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at                        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    fetch_date                        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    fetch_cursor                      INTEGER,
    is_duplicate                      BOOLEAN DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_medrxiv_date              ON papers.medrxiv (date DESC);
CREATE INDEX IF NOT EXISTS idx_medrxiv_category          ON papers.medrxiv (category);
CREATE INDEX IF NOT EXISTS idx_medrxiv_category_date     ON papers.medrxiv (category, date DESC);
CREATE INDEX IF NOT EXISTS idx_medrxiv_doi               ON papers.medrxiv (doi);
CREATE INDEX IF NOT EXISTS idx_medrxiv_corresp_author    ON papers.medrxiv (author_corresponding);
CREATE INDEX IF NOT EXISTS idx_medrxiv_fetch_date        ON papers.medrxiv (fetch_date);
CREATE INDEX IF NOT EXISTS idx_medrxiv_abstract_tsv      ON papers.medrxiv USING gin (to_tsvector('english', abstract));
CREATE INDEX IF NOT EXISTS idx_medrxiv_authors_tsv       ON papers.medrxiv USING gin (to_tsvector('english', authors));

-- ── Crawler cursor table (tracks last successful fetch per server) ──────────

CREATE TABLE IF NOT EXISTS papers.crawl_state (
    server        TEXT PRIMARY KEY,        -- 'biorxiv' | 'medrxiv'
    cursor_date   DATE,                    -- last date successfully ingested
    last_run_at   TIMESTAMPTZ,
    last_ok       BOOLEAN DEFAULT TRUE,
    last_error    TEXT,
    rows_ingested BIGINT DEFAULT 0
);

INSERT INTO papers.crawl_state (server) VALUES ('biorxiv'), ('medrxiv')
    ON CONFLICT (server) DO NOTHING;
