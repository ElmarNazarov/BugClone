-- BugClone PostgreSQL introspection (bugclone.pg-introspection.v1).
-- One read-only catalog SELECT returning a single JSON document; no user values are interpolated.
WITH nsp AS (
  SELECT n.oid, n.nspname
  FROM pg_catalog.pg_namespace AS n
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
    AND n.nspname NOT LIKE 'pg\_temp\_%'
    AND n.nspname NOT LIKE 'pg\_toast\_temp\_%'
    AND NOT EXISTS (
      SELECT 1 FROM pg_catalog.pg_depend AS d
      WHERE d.classid = 'pg_catalog.pg_namespace'::pg_catalog.regclass AND d.objid = n.oid AND d.deptype = 'e'
    )
),
rel AS (
  SELECT c.oid, n.nspname, c.relname, c.relkind, c.reltuples, c.relispartition, c.relrowsecurity
  FROM pg_catalog.pg_class AS c
  JOIN nsp AS n ON n.oid = c.relnamespace
  WHERE c.relkind IN ('r', 'p', 'f', 'm')
    AND NOT EXISTS (
      SELECT 1 FROM pg_catalog.pg_depend AS d
      WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass AND d.objid = c.oid AND d.deptype = 'e'
    )
)
SELECT pg_catalog.json_build_object(
  'format', 'bugclone.pg-introspection.v1',
  'server_version_num', pg_catalog.current_setting('server_version_num')::integer,
  'relations', COALESCE((
    SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
      'schema', r.nspname,
      'name', r.relname,
      'kind', r.relkind,
      'row_estimate', r.reltuples::bigint,
      'is_partition', r.relispartition,
      'row_security', r.relrowsecurity,
      'partition_key', CASE WHEN r.relkind = 'p' THEN pg_catalog.pg_get_partkeydef(r.oid) END,
      'inherits', COALESCE((
        SELECT pg_catalog.json_agg(pn.nspname || '.' || pc.relname ORDER BY inh.inhseqno)
        FROM pg_catalog.pg_inherits AS inh
        JOIN pg_catalog.pg_class AS pc ON pc.oid = inh.inhparent
        JOIN pg_catalog.pg_namespace AS pn ON pn.oid = pc.relnamespace
        WHERE inh.inhrelid = r.oid
      ), '[]'::json),
      'columns', COALESCE((
        SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
          'name', a.attname,
          'num', a.attnum,
          'not_null', a.attnotnull,
          'type', pg_catalog.format_type(a.atttypid, a.atttypmod),
          'type_name', t.typname,
          'type_schema', tn.nspname,
          'type_type', t.typtype,
          'type_category', t.typcategory,
          'typmod', a.atttypmod,
          'element_type', CASE WHEN t.typcategory = 'A' THEN pg_catalog.format_type(t.typelem, NULL) END,
          'domain_base_type', CASE WHEN t.typtype = 'd' THEN pg_catalog.format_type(t.typbasetype, t.typtypmod) END,
          'domain_base_name', bt.typname,
          'domain_base_schema', bn.nspname,
          'domain_base_typtype', bt.typtype,
          'domain_base_typmod', CASE WHEN t.typtype = 'd' THEN t.typtypmod END,
          'default', pg_catalog.pg_get_expr(ad.adbin, ad.adrelid, true),
          'identity', a.attidentity,
          'generated', a.attgenerated
        ) ORDER BY a.attnum)
        FROM pg_catalog.pg_attribute AS a
        JOIN pg_catalog.pg_type AS t ON t.oid = a.atttypid
        JOIN pg_catalog.pg_namespace AS tn ON tn.oid = t.typnamespace
        LEFT JOIN pg_catalog.pg_type AS bt ON t.typtype = 'd' AND bt.oid = t.typbasetype
        LEFT JOIN pg_catalog.pg_namespace AS bn ON bn.oid = bt.typnamespace
        LEFT JOIN pg_catalog.pg_attrdef AS ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
        WHERE a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped
      ), '[]'::json),
      'constraints', COALESCE((
        SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
          'name', con.conname,
          'type', con.contype,
          'deferrable', con.condeferrable,
          'deferred', con.condeferred,
          'validated', con.convalidated,
          'columns', (
            SELECT pg_catalog.json_agg(ka.attname ORDER BY k.ord)
            FROM pg_catalog.unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
            JOIN pg_catalog.pg_attribute AS ka ON ka.attrelid = con.conrelid AND ka.attnum = k.attnum
          ),
          'ref_schema', fn.nspname,
          'ref_table', fc.relname,
          'ref_columns', (
            SELECT pg_catalog.json_agg(fa.attname ORDER BY k.ord)
            FROM pg_catalog.unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
            JOIN pg_catalog.pg_attribute AS fa ON fa.attrelid = con.confrelid AND fa.attnum = k.attnum
          ),
          'on_delete', con.confdeltype,
          'on_update', con.confupdtype,
          'match', con.confmatchtype,
          'definition', pg_catalog.pg_get_constraintdef(con.oid, true)
        ) ORDER BY con.conname)
        FROM pg_catalog.pg_constraint AS con
        LEFT JOIN pg_catalog.pg_class AS fc ON fc.oid = con.confrelid
        LEFT JOIN pg_catalog.pg_namespace AS fn ON fn.oid = fc.relnamespace
        WHERE con.conrelid = r.oid
      ), '[]'::json),
      'indexes', COALESCE((
        SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
          'name', ic.relname,
          'unique', i.indisunique,
          'primary', i.indisprimary,
          'columns', (
            SELECT pg_catalog.json_agg(ia.attname ORDER BY k.ord)
            FROM pg_catalog.unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
            LEFT JOIN pg_catalog.pg_attribute AS ia ON ia.attrelid = i.indrelid AND ia.attnum = k.attnum
            WHERE k.ord <= i.indnkeyatts
          ),
          'has_expressions', i.indexprs IS NOT NULL,
          'predicate', pg_catalog.pg_get_expr(i.indpred, i.indrelid, true),
          'constraint', (
            SELECT ixc.conname FROM pg_catalog.pg_constraint AS ixc
            WHERE ixc.conindid = i.indexrelid AND ixc.conrelid = i.indrelid
            ORDER BY ixc.conname LIMIT 1
          ),
          'definition', pg_catalog.pg_get_indexdef(i.indexrelid)
        ) ORDER BY ic.relname)
        FROM pg_catalog.pg_index AS i
        JOIN pg_catalog.pg_class AS ic ON ic.oid = i.indexrelid
        WHERE i.indrelid = r.oid
      ), '[]'::json),
      'triggers', COALESCE((
        SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
          'name', tg.tgname,
          'enabled', tg.tgenabled,
          'constraint_trigger', tg.tgconstraint <> 0,
          'definition', pg_catalog.pg_get_triggerdef(tg.oid, true)
        ) ORDER BY tg.tgname)
        FROM pg_catalog.pg_trigger AS tg
        WHERE tg.tgrelid = r.oid AND NOT tg.tgisinternal
      ), '[]'::json),
      'rules', COALESCE((
        SELECT pg_catalog.json_agg(rw.rulename ORDER BY rw.rulename)
        FROM pg_catalog.pg_rewrite AS rw
        WHERE rw.ev_class = r.oid AND rw.rulename <> '_RETURN'
      ), '[]'::json),
      'policies', COALESCE((
        SELECT pg_catalog.json_agg(pol.polname ORDER BY pol.polname)
        FROM pg_catalog.pg_policy AS pol
        WHERE pol.polrelid = r.oid
      ), '[]'::json)
    ) ORDER BY r.nspname, r.relname)
    FROM rel AS r
  ), '[]'::json),
  'sequences', COALESCE((
    SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
      'schema', n.nspname,
      'name', c.relname,
      'type', pg_catalog.format_type(s.seqtypid, NULL),
      'start', s.seqstart,
      'increment', s.seqincrement,
      'min', s.seqmin,
      'max', s.seqmax,
      'cycle', s.seqcycle,
      'owned_by', (
        SELECT pg_catalog.json_build_object(
          'schema', dn.nspname, 'table', dc.relname, 'column', da.attname, 'deptype', d.deptype
        )
        FROM pg_catalog.pg_depend AS d
        JOIN pg_catalog.pg_class AS dc ON dc.oid = d.refobjid
        JOIN pg_catalog.pg_namespace AS dn ON dn.oid = dc.relnamespace
        JOIN pg_catalog.pg_attribute AS da ON da.attrelid = d.refobjid AND da.attnum = d.refobjsubid
        WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.objid = c.oid
          AND d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.deptype IN ('a', 'i')
        ORDER BY d.deptype, dn.nspname, dc.relname, da.attname
        LIMIT 1
      )
    ) ORDER BY n.nspname, c.relname)
    FROM pg_catalog.pg_sequence AS s
    JOIN pg_catalog.pg_class AS c ON c.oid = s.seqrelid
    JOIN nsp AS n ON n.oid = c.relnamespace
  ), '[]'::json),
  'enums', COALESCE((
    SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
      'schema', n.nspname,
      'name', t.typname,
      'labels', COALESCE((
        SELECT pg_catalog.json_agg(e.enumlabel ORDER BY e.enumsortorder)
        FROM pg_catalog.pg_enum AS e WHERE e.enumtypid = t.oid
      ), '[]'::json)
    ) ORDER BY n.nspname, t.typname)
    FROM pg_catalog.pg_type AS t
    JOIN pg_catalog.pg_namespace AS n ON n.oid = t.typnamespace
    WHERE t.typtype = 'e'
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  ), '[]'::json),
  'domains', COALESCE((
    SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
      'schema', n.nspname,
      'name', t.typname,
      'base_type', pg_catalog.format_type(t.typbasetype, t.typtypmod),
      'not_null', t.typnotnull,
      'default', t.typdefault,
      'checks', COALESCE((
        SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
          'name', dc.conname, 'definition', pg_catalog.pg_get_constraintdef(dc.oid, true)
        ) ORDER BY dc.conname)
        FROM pg_catalog.pg_constraint AS dc
        WHERE dc.contypid = t.oid AND dc.contype = 'c'
      ), '[]'::json)
    ) ORDER BY n.nspname, t.typname)
    FROM pg_catalog.pg_type AS t
    JOIN pg_catalog.pg_namespace AS n ON n.oid = t.typnamespace
    WHERE t.typtype = 'd'
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  ), '[]'::json),
  'extensions', COALESCE((
    SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
      'name', x.extname, 'version', x.extversion, 'schema', xn.nspname
    ) ORDER BY x.extname)
    FROM pg_catalog.pg_extension AS x
    JOIN pg_catalog.pg_namespace AS xn ON xn.oid = x.extnamespace
  ), '[]'::json),
  'views', COALESCE((
    SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
      'schema', n.nspname, 'name', c.relname, 'kind', c.relkind
    ) ORDER BY n.nspname, c.relname)
    FROM pg_catalog.pg_class AS c
    JOIN nsp AS n ON n.oid = c.relnamespace
    WHERE c.relkind = 'v'
  ), '[]'::json),
  'event_triggers', COALESCE((
    SELECT pg_catalog.json_agg(et.evtname ORDER BY et.evtname) FROM pg_catalog.pg_event_trigger AS et
  ), '[]'::json)
) AS bugclone_introspection
