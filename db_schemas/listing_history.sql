CREATE TABLE IF NOT EXISTS listing_history (
    player_id       TEXT        NOT NULL,
    deadline        TIMESTAMPTZ NOT NULL,
    name            TEXT,
    position        TEXT,
    age             INTEGER,
    quality         TEXT,
    potential       TEXT,
    estimated_value BIGINT,
    asking_price    BIGINT,
    bids_count      INTEGER,
    bids_avg        BIGINT,
    captured_at     TIMESTAMPTZ NOT NULL,
    sale_price      BIGINT,
    sale_date       DATE,
    buyer_team      TEXT,
    buyer_team_id   TEXT,
    checked_at      TIMESTAMPTZ,  -- last sale lookup
    status          TEXT        NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'sold', 'unsold')),
    PRIMARY KEY (player_id, deadline)
);
ALTER TABLE listing_history ADD COLUMN IF NOT EXISTS buyer_team TEXT, ADD COLUMN IF NOT EXISTS buyer_team_id TEXT;
CREATE INDEX IF NOT EXISTS idx_listing_history_open ON listing_history(deadline) WHERE status = 'open';
ALTER TABLE listing_history ENABLE ROW LEVEL SECURITY;  -- เขียนได้เฉพาะ service key
DROP POLICY IF EXISTS "anon read" ON listing_history;
CREATE POLICY "anon read" ON listing_history FOR SELECT TO anon USING (true);  -- หน้า /bid-insights
