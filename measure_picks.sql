SELECT AVG(CASE WHEN result = true THEN 1 ELSE 0 END ) *100 as pct_right 
FROM temp.picks WHERE result is not null
-- ORDER BY score, modified_at DESC 
LIMIT 20;