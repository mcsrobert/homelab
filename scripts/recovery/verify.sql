SELECT pg_is_in_recovery(), pg_last_wal_replay_lsn(), pg_last_xact_replay_timestamp();
SELECT extname, extversion FROM pg_extension ORDER BY extname;
