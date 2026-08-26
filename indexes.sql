-- 1. Ultra-fast date range queries (Today, Yesterday, Last 3/7/14/30 days)
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sports_data_date 
ON sports.data (date DESC);

-- 2. Fast single-day lookups (WHERE date::date = '2026-08-20')
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sports_data_day 
ON sports.data (((date)::date));

-- 3. Composite Sport + Date filter (WHERE sport = 'MLB' AND date >= ...)
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sports_data_sport_date 
ON sports.data (sport, date DESC);

-- 4. Fast ID Lookups for Scrapers & Importers (Instant upserts)
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sports_data_dk_id 
ON sports.data (dk_id) WHERE dk_id IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sports_data_pk_id 
ON sports.data (pk_id) WHERE pk_id IS NOT NULL;

-- 5. Fast Grader / Live Status lookups
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sports_data_final 
ON sports.data (is_final, date DESC);
