// SPDX-License-Identifier: Apache-2.0
//! Resolved, index-based view of a `DatasetSchema`. Construction rejects structurally
//! inconsistent schemas (unknown referenced tables/columns, duplicate names) with
//! `SCHEMA_MISMATCH`.

use std::collections::{HashMap, HashSet};

use protocol::{Column, ColumnKind, DatasetSchema, EngineFailure, EngineResult, Table};

#[derive(Debug, Clone)]
pub struct FkInfo {
    pub id: usize,
    pub name: String,
    /// Child (referencing) table.
    pub table: usize,
    pub cols: Vec<usize>,
    /// Parent (referenced) table.
    pub ref_table: usize,
    pub ref_cols: Vec<usize>,
    pub deferrable: bool,
    /// At least one child column may be NULL (MATCH SIMPLE: such a row is not checked).
    pub nullable: bool,
}

impl FkInfo {
    pub fn is_self(&self) -> bool {
        self.table == self.ref_table
    }
}

#[derive(Debug, Clone)]
pub struct TableInfo {
    pub name: String,
    pub col_index: HashMap<String, usize>,
    pub pk: Vec<usize>,
    pub uniques: Vec<(String, Vec<usize>)>,
    /// Outgoing foreign keys (this table is the child).
    pub fks: Vec<usize>,
    /// Foreign keys referencing this table.
    pub incoming: Vec<usize>,
    /// Effective NOT NULL (declared not-null or part of the primary key).
    pub not_null: Vec<bool>,
    /// Columns that carry row identity or references: PK, FK child columns, columns referenced by
    /// other tables' FKs and unique-constraint columns. Never simplified or mutated freely.
    pub key_cols: Vec<bool>,
}

#[derive(Debug)]
pub struct SchemaIndex<'s> {
    pub schema: &'s DatasetSchema,
    pub tables: Vec<TableInfo>,
    pub by_name: HashMap<String, usize>,
    pub fks: Vec<FkInfo>,
}

fn mismatch(msg: String, table: &str) -> EngineFailure {
    EngineFailure::schema(msg).detail("table", table.to_string())
}

impl<'s> SchemaIndex<'s> {
    pub fn new(schema: &'s DatasetSchema) -> EngineResult<Self> {
        let mut by_name = HashMap::new();
        let mut tables = Vec::with_capacity(schema.tables.len());
        for (ti, t) in schema.tables.iter().enumerate() {
            if by_name.insert(t.name.clone(), ti).is_some() {
                return Err(mismatch(format!("duplicate table {}", t.name), &t.name));
            }
            let mut col_index = HashMap::new();
            for (ci, c) in t.columns.iter().enumerate() {
                if col_index.insert(c.name.clone(), ci).is_some() {
                    return Err(mismatch(format!("duplicate column {}.{}", t.name, c.name), &t.name));
                }
            }
            let resolve = |cols: &[String], what: &str| -> EngineResult<Vec<usize>> {
                let mut out = Vec::with_capacity(cols.len());
                let mut seen = HashSet::new();
                for c in cols {
                    let i = *col_index.get(c).ok_or_else(|| {
                        mismatch(format!("{what} of {} references unknown column {c}", t.name), &t.name).detail("column", c.clone())
                    })?;
                    if !seen.insert(i) {
                        return Err(mismatch(format!("{what} of {} repeats column {c}", t.name), &t.name));
                    }
                    out.push(i);
                }
                Ok(out)
            };
            let pk = resolve(&t.primary_key, "primary key")?;
            let mut uniques = Vec::new();
            for u in &t.uniques {
                uniques.push((u.name.clone(), resolve(&u.columns, &format!("unique {}", u.name))?));
            }
            let mut not_null: Vec<bool> = t.columns.iter().map(|c| !c.nullable).collect();
            for &c in &pk {
                not_null[c] = true;
            }
            let mut key_cols = vec![false; t.columns.len()];
            for &c in &pk {
                key_cols[c] = true;
            }
            for (_, cols) in &uniques {
                for &c in cols {
                    key_cols[c] = true;
                }
            }
            tables.push(TableInfo {
                name: t.name.clone(),
                col_index,
                pk,
                uniques,
                fks: Vec::new(),
                incoming: Vec::new(),
                not_null,
                key_cols,
            });
        }
        let mut fks = Vec::new();
        for (ti, t) in schema.tables.iter().enumerate() {
            let mut names = HashSet::new();
            for fk in &t.foreign_keys {
                if !names.insert(fk.name.clone()) {
                    return Err(mismatch(format!("duplicate foreign key {} on {}", fk.name, t.name), &t.name));
                }
                let ref_table = *by_name.get(&fk.ref_table).ok_or_else(|| {
                    mismatch(format!("foreign key {} of {} references unknown table {}", fk.name, t.name, fk.ref_table), &t.name)
                        .detail("constraint", fk.name.clone())
                })?;
                if fk.columns.len() != fk.ref_columns.len() {
                    return Err(mismatch(
                        format!(
                            "foreign key {} of {} has {} columns but {} referenced columns",
                            fk.name,
                            t.name,
                            fk.columns.len(),
                            fk.ref_columns.len()
                        ),
                        &t.name,
                    )
                    .detail("constraint", fk.name.clone()));
                }
                let mut cols = Vec::new();
                for c in &fk.columns {
                    cols.push(*tables[ti].col_index.get(c).ok_or_else(|| {
                        mismatch(format!("foreign key {} of {} uses unknown column {c}", fk.name, t.name), &t.name)
                            .detail("constraint", fk.name.clone())
                    })?);
                }
                let mut ref_cols = Vec::new();
                for c in &fk.ref_columns {
                    ref_cols.push(*tables[ref_table].col_index.get(c).ok_or_else(|| {
                        mismatch(format!("foreign key {} of {} references unknown column {}.{c}", fk.name, t.name, fk.ref_table), &t.name)
                            .detail("constraint", fk.name.clone())
                    })?);
                }
                let nullable = cols.iter().any(|&c| !tables[ti].not_null[c]);
                let id = fks.len();
                fks.push(FkInfo { id, name: fk.name.clone(), table: ti, cols, ref_table, ref_cols, deferrable: fk.deferrable, nullable });
            }
        }
        for fk in &fks {
            tables[fk.table].fks.push(fk.id);
            tables[fk.ref_table].incoming.push(fk.id);
            for &c in &fk.cols {
                tables[fk.table].key_cols[c] = true;
            }
            for &c in &fk.ref_cols {
                tables[fk.ref_table].key_cols[c] = true;
            }
        }
        Ok(SchemaIndex { schema, tables, by_name, fks })
    }

    pub fn table(&self, name: &str) -> Option<usize> {
        self.by_name.get(name).copied()
    }

    pub fn def(&self, t: usize) -> &'s Table {
        &self.schema.tables[t]
    }

    pub fn column(&self, t: usize, c: usize) -> &'s Column {
        &self.schema.tables[t].columns[c]
    }

    pub fn kind(&self, t: usize, c: usize) -> ColumnKind {
        self.schema.tables[t].columns[c].ty.kind
    }

    pub fn col(&self, t: usize, name: &str) -> Option<usize> {
        self.tables[t].col_index.get(name).copied()
    }

    pub fn ncols(&self, t: usize) -> usize {
        self.schema.tables[t].columns.len()
    }

    /// Foreign key named `name` declared on table `t`.
    pub fn fk_on(&self, t: usize, name: &str) -> Option<usize> {
        self.tables[t].fks.iter().copied().find(|&f| self.fks[f].name == name)
    }

    /// Foreign keys matching `name` on any table; `table.fk` qualifies the table explicitly.
    pub fn fks_named(&self, name: &str) -> Vec<usize> {
        let direct: Vec<usize> = self.fks.iter().filter(|f| f.name == name).map(|f| f.id).collect();
        if !direct.is_empty() {
            return direct;
        }
        if let Some((tbl, fk)) = name.rsplit_once('.') {
            if let Some(t) = self.table(tbl) {
                if let Some(f) = self.fk_on(t, fk) {
                    return vec![f];
                }
            }
        }
        Vec::new()
    }

    /// Names of tables sorted lexicographically (canonical order for outputs).
    pub fn tables_by_name(&self) -> Vec<usize> {
        let mut v: Vec<usize> = (0..self.tables.len()).collect();
        v.sort_by(|a, b| self.tables[*a].name.cmp(&self.tables[*b].name));
        v
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn schema(json: &str) -> DatasetSchema {
        serde_json::from_str(json).unwrap()
    }

    // req: FR-28, T-07
    #[test]
    fn resolves_composite_fk() {
        let s = schema(
            r#"{"tables":[
              {"name":"p","columns":[{"name":"a","type":{"kind":"integer"},"nullable":false},{"name":"b","type":{"kind":"integer"},"nullable":false}],"primary_key":["a","b"]},
              {"name":"c","columns":[{"name":"id","type":{"kind":"integer"}},{"name":"x","type":{"kind":"integer"}},{"name":"y","type":{"kind":"integer"},"nullable":false}],
               "primary_key":["id"],
               "foreign_keys":[{"name":"c_p","columns":["x","y"],"ref_table":"p","ref_columns":["a","b"]}]}
            ]}"#,
        );
        let idx = SchemaIndex::new(&s).unwrap();
        let fk = &idx.fks[0];
        assert_eq!(fk.cols, vec![1, 2]);
        assert_eq!(fk.ref_cols, vec![0, 1]);
        assert!(fk.nullable);
        assert!(idx.tables[1].not_null[0], "pk column is implicitly not null");
        assert!(idx.tables[0].key_cols[0] && idx.tables[1].key_cols[1]);
        assert_eq!(idx.fks_named("c.c_p"), vec![0]);
    }

    #[test]
    fn rejects_inconsistent_schema() {
        let bad = [
            r#"{"tables":[{"name":"t","columns":[{"name":"a","type":{"kind":"integer"}}],"primary_key":["zz"]}]}"#,
            r#"{"tables":[{"name":"t","columns":[{"name":"a","type":{"kind":"integer"}}]},{"name":"t","columns":[{"name":"a","type":{"kind":"integer"}}]}]}"#,
            r#"{"tables":[{"name":"t","columns":[{"name":"a","type":{"kind":"integer"}}],"foreign_keys":[{"name":"f","columns":["a"],"ref_table":"nope","ref_columns":["a"]}]}]}"#,
            r#"{"tables":[{"name":"t","columns":[{"name":"a","type":{"kind":"integer"}}],"foreign_keys":[{"name":"f","columns":["a"],"ref_table":"t","ref_columns":["a","a"]}]}]}"#,
        ];
        for b in bad {
            let s = schema(b);
            let err = SchemaIndex::new(&s).unwrap_err();
            assert_eq!(err.code, protocol::EngineErrorCode::SchemaMismatch, "{b}");
        }
    }
}
