BEGIN READ ONLY;
SELECT pg_is_in_recovery(), pg_last_wal_replay_lsn(), pg_last_xact_replay_timestamp();
SELECT count(*) AS assets FROM public.asset;
SELECT id, "originalPath" FROM public.asset ORDER BY id LIMIT 5;
ROLLBACK;
