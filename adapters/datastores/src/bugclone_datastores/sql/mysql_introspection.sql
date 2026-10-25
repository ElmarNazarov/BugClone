-- BugClone MySQL 8 introspection (bugclone.mysql-introspection.v1).
-- One read-only information_schema SELECT over the current database, returning a single JSON
-- document; no user values are interpolated. Arrays are unordered and sorted by the adapter.
SELECT JSON_OBJECT(
  'format', 'bugclone.mysql-introspection.v1',
  'server_version', VERSION(),
  'database', DATABASE(),
  'tables', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'name', t.TABLE_NAME,
      'type', t.TABLE_TYPE,
      'engine', t.ENGINE,
      'rows', t.TABLE_ROWS,
      'create_options', t.CREATE_OPTIONS
    ))
    FROM information_schema.TABLES AS t
    WHERE t.TABLE_SCHEMA = DATABASE()
  ), JSON_ARRAY()),
  'columns', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'table', c.TABLE_NAME,
      'name', c.COLUMN_NAME,
      'position', c.ORDINAL_POSITION,
      'default', c.COLUMN_DEFAULT,
      'nullable', c.IS_NULLABLE,
      'data_type', c.DATA_TYPE,
      'column_type', c.COLUMN_TYPE,
      'char_length', c.CHARACTER_MAXIMUM_LENGTH,
      'precision', c.NUMERIC_PRECISION,
      'scale', c.NUMERIC_SCALE,
      'extra', c.EXTRA,
      'generation_expression', c.GENERATION_EXPRESSION
    ))
    FROM information_schema.COLUMNS AS c
    WHERE c.TABLE_SCHEMA = DATABASE()
  ), JSON_ARRAY()),
  'constraints', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'table', tc.TABLE_NAME,
      'name', tc.CONSTRAINT_NAME,
      'type', tc.CONSTRAINT_TYPE,
      'enforced', tc.ENFORCED
    ))
    FROM information_schema.TABLE_CONSTRAINTS AS tc
    WHERE tc.TABLE_SCHEMA = DATABASE()
  ), JSON_ARRAY()),
  'key_columns', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'table', k.TABLE_NAME,
      'constraint', k.CONSTRAINT_NAME,
      'column', k.COLUMN_NAME,
      'position', k.ORDINAL_POSITION,
      'ref_schema', k.REFERENCED_TABLE_SCHEMA,
      'ref_table', k.REFERENCED_TABLE_NAME,
      'ref_column', k.REFERENCED_COLUMN_NAME
    ))
    FROM information_schema.KEY_COLUMN_USAGE AS k
    WHERE k.TABLE_SCHEMA = DATABASE()
  ), JSON_ARRAY()),
  'referential', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'table', rc.TABLE_NAME,
      'name', rc.CONSTRAINT_NAME,
      'delete_rule', rc.DELETE_RULE,
      'update_rule', rc.UPDATE_RULE,
      'match_option', rc.MATCH_OPTION
    ))
    FROM information_schema.REFERENTIAL_CONSTRAINTS AS rc
    WHERE rc.CONSTRAINT_SCHEMA = DATABASE()
  ), JSON_ARRAY()),
  'checks', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'table', tc.TABLE_NAME,
      'name', cc.CONSTRAINT_NAME,
      'clause', cc.CHECK_CLAUSE,
      'enforced', tc.ENFORCED
    ))
    FROM information_schema.CHECK_CONSTRAINTS AS cc
    JOIN information_schema.TABLE_CONSTRAINTS AS tc
      ON tc.CONSTRAINT_SCHEMA = cc.CONSTRAINT_SCHEMA
     AND tc.CONSTRAINT_NAME = cc.CONSTRAINT_NAME
     AND tc.CONSTRAINT_TYPE = 'CHECK'
    WHERE cc.CONSTRAINT_SCHEMA = DATABASE()
  ), JSON_ARRAY()),
  'indexes', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'table', s.TABLE_NAME,
      'name', s.INDEX_NAME,
      'non_unique', s.NON_UNIQUE,
      'seq', s.SEQ_IN_INDEX,
      'column', s.COLUMN_NAME,
      'expression', s.EXPRESSION,
      'sub_part', s.SUB_PART
    ))
    FROM information_schema.STATISTICS AS s
    WHERE s.TABLE_SCHEMA = DATABASE()
  ), JSON_ARRAY()),
  'triggers', COALESCE((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'table', tr.EVENT_OBJECT_TABLE,
      'name', tr.TRIGGER_NAME,
      'timing', tr.ACTION_TIMING,
      'event', tr.EVENT_MANIPULATION
    ))
    FROM information_schema.TRIGGERS AS tr
    WHERE tr.TRIGGER_SCHEMA = DATABASE()
  ), JSON_ARRAY())
) AS bugclone_introspection
