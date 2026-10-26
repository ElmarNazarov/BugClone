-- BugClone SQLite introspection (bugclone.sqlite-introspection.v1).
-- One read-only SELECT over sqlite_master and the PRAGMA table-valued functions, returning a single
-- JSON document (requires the JSON functions, built in since SQLite 3.38). No user values are
-- interpolated. CHECK constraints, DEFERRABLE flags and generated-column expressions are not exposed
-- by any PRAGMA, so the original CREATE TABLE text is included and parsed by the adapter.
SELECT json_object(
  'format', 'bugclone.sqlite-introspection.v1',
  'sqlite_version', sqlite_version(),
  'tables', json(COALESCE((
    SELECT json_group_array(json_object(
      'name', m.name,
      'sql', m.sql,
      'columns', json((
        SELECT json_group_array(json_object(
          'cid', c.cid,
          'name', c.name,
          'type', c.type,
          'notnull', c."notnull",
          'default', c.dflt_value,
          'pk', c.pk,
          'hidden', c.hidden
        ))
        FROM pragma_table_xinfo(m.name) AS c
      )),
      'foreign_keys', json((
        SELECT json_group_array(json_object(
          'id', f.id,
          'seq', f.seq,
          'table', f."table",
          'from', f."from",
          'to', f."to",
          'on_update', f.on_update,
          'on_delete', f.on_delete,
          'match', f."match"
        ))
        FROM pragma_foreign_key_list(m.name) AS f
      )),
      'indexes', json((
        SELECT json_group_array(json_object(
          'name', i.name,
          'unique', i."unique",
          'origin', i.origin,
          'partial', i.partial,
          'columns', json((
            SELECT json_group_array(json_object('seqno', x.seqno, 'cid', x.cid, 'name', x.name))
            FROM pragma_index_info(i.name) AS x
          ))
        ))
        FROM pragma_index_list(m.name) AS i
      ))
    ))
    FROM sqlite_master AS m
    WHERE m.type = 'table' AND m.name NOT LIKE 'sqlite\_%' ESCAPE '\'
  ), '[]')),
  'triggers', json(COALESCE((
    SELECT json_group_array(json_object('name', t.name, 'table', t.tbl_name))
    FROM sqlite_master AS t
    WHERE t.type = 'trigger'
  ), '[]')),
  'views', json(COALESCE((
    SELECT json_group_array(v.name) FROM sqlite_master AS v WHERE v.type = 'view'
  ), '[]'))
) AS bugclone_introspection
