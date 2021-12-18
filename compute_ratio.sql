CREATE OR REPLACE FUNCTION compute_ratio()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $BODY$
BEGIN
    NEW.ratio = CASE WHEN (NEW.wager_sum>0) THEN NEW.big_bet / NEW.wager_sum ELSE 0 END;
    NEW.ratio_t = CASE WHEN (NEW.ou_cash>0) THEN NEW.big_bet_t / NEW.ou_cash ELSE 0 END;
    NEW.correct_bb = CASE WHEN (NEW.big_bet*NEW.cover>0) THEN 1 ELSE 0 END;
    NEW.correct_bbt =  CASE WHEN (NEW.big_bet_t*NEW.cover_t>0) THEN 1 ELSE 0 END;
    RETURN NEW;
END
$BODY$;

CREATE TRIGGER computed_ratio
BEFORE INSERT OR UPDATE
ON sports.data
FOR EACH ROW
EXECUTE PROCEDURE compute_ratio();

