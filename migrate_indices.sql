-- migrate_indices.sql
CREATE INDEX IF NOT EXISTS idx_pm_account ON player_matches(account_id);
CREATE INDEX IF NOT EXISTS idx_matches_start_time ON matches(start_time);
CREATE INDEX IF NOT EXISTS idx_pm_hero ON player_matches(hero_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pm_match_account_slot ON player_matches(match_id, account_id, player_slot);