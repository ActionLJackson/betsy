-- Alter temp.picks table to match temp.sql schema definition
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS expert_name text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop boolean;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sport varchar(3);
ALTER TABLE temp.picks ALTER COLUMN sport TYPE varchar(3);
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_openai real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_gemini real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS average_score real;

