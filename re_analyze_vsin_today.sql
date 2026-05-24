delete from temp.picks where result is null and created_at=modified_at and created_at::date=now()::date;
