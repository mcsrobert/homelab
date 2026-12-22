REINDEX INDEX clip_index;
REINDEX INDEX face_index;
SET vchordrq.probes = '1';
SET enable_seqscan = off;
DO $$
DECLARE
  probe record;
  executed jsonb;
  has_rows boolean;
BEGIN
  FOR probe IN SELECT * FROM (VALUES ('smart_search', 'clip_index'), ('face_search', 'face_index')) AS t(tab, idx) LOOP
    IF NOT EXISTS (
      SELECT FROM pg_index i
      JOIN pg_class c ON c.oid = i.indexrelid
      JOIN pg_am am ON am.oid = c.relam
      WHERE i.indrelid = probe.tab::regclass
        AND i.indexrelid = probe.idx::regclass
        AND am.amname = 'vchordrq'
    ) THEN
      RAISE EXCEPTION '% must be a vchordrq index on %', probe.idx, probe.tab;
    END IF;
    EXECUTE format('SELECT EXISTS (SELECT FROM %I)', probe.tab) INTO has_rows;
    IF NOT has_rows THEN
      RAISE NOTICE '% is empty, skipping scan of %', probe.tab, probe.idx;
      CONTINUE;
    END IF;
    EXECUTE format(
      'EXPLAIN (ANALYZE, FORMAT JSON) SELECT 1 FROM %I
       ORDER BY embedding <=> (SELECT embedding FROM %I LIMIT 1) LIMIT 5',
      probe.tab, probe.tab
    ) INTO executed;
    IF NOT jsonb_path_exists(
      executed,
      '$.** ? (@."Node Type" == "Index Scan" && @."Index Name" == $idx && @."Actual Rows" > 0)',
      jsonb_build_object('idx', probe.idx)
    ) THEN
      RAISE EXCEPTION '% did not return rows through the index', probe.idx;
    END IF;
    RAISE NOTICE '% returned rows through a vchordrq index scan', probe.idx;
  END LOOP;
END $$;
