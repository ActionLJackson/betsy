-- Alter temp.picks table to match temp.sql schema definition
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS expert_name text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop boolean;
ALTER TABLE temp.picks ALTER COLUMN sport TYPE varchar(3);
