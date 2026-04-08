WITH DoubleHeaderCTE AS (
    SELECT 
        ctid, -- PostgreSQL's internal unique row identifier
        ROW_NUMBER() OVER (
            PARTITION BY date, home_team, away_team 
            ORDER BY ctid
        ) as game_number
    FROM sports.data
)
UPDATE sports.data
SET date = date + INTERVAL '4 hours'
WHERE ctid IN (
    SELECT ctid 
    FROM DoubleHeaderCTE 
    WHERE game_number = 2
);