SELECT (CASE WHEN result = true THEN 1 ELSE 0 END ) as win, (CASE WHEN result = false THEN -1 ELSE 0 END ) as lost, score 
FROM temp.picks WHERE score > 0 and result is not null
ORDER BY modified_at DESC 
LIMIT 20;