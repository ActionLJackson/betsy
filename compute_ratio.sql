CREATE OR REPLACE FUNCTION compute_ratio()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
AS $BODY$
BEGIN
    NEW.ratio = CASE WHEN (NEW.wager_sum>0) THEN abs(NEW.big_bet / NEW.wager_sum) ELSE 0 END;
    NEW.ratio_t = CASE WHEN (NEW.ou_cash>0) THEN abs(NEW.big_bet_t / NEW.ou_cash) ELSE 0 END;
    NEW.ratio_day = NEW.wager_sum / (SELECT x.wager_sum from sports.average_day x where x.date::date=NEW.date::date limit 1);
    NEW.ratio_day_t = NEW.ou_cash / (SELECT x.ou_cash from sports.average_day_total x where x.date::date=NEW.date::date limit 1);
    NEW.correct_bb = CASE WHEN (NEW.big_bet*NEW.cover>0) THEN 1 ELSE -1 END;
    NEW.correct_bbt =  CASE WHEN (NEW.big_bet_t*NEW.cover_t>0) THEN 1 ELSE -1 END;
    NEW.correct_lm = CASE WHEN (NEW.cover*(NEW.open-NEW.close)>0) THEN 1 ELSE CASE WHEN (NEW.cover*(NEW.close_t-NEW.open_t)=0) THEN 0 ELSE -1 END END;
    NEW.correct_lmt =  CASE WHEN (NEW.cover_t*(NEW.close_t-NEW.open_t)>0) THEN 1 ELSE CASE WHEN (NEW.cover_t*(NEW.close_t-NEW.open_t)=0) THEN 0 ELSE -1 END END;
    RETURN NEW;
END
$BODY$;

CREATE TRIGGER computed_ratio
BEFORE INSERT OR UPDATE
ON sports.data
FOR EACH ROW
EXECUTE PROCEDURE compute_ratio();

