// SPDX-License-Identifier: Apache-2.0
//! Deterministic synthetic schemas and fixtures for property tests and benchmarks. Everything is
//! derived from a `u64` seed through SplitMix64, so failures reproduce exactly.

use std::collections::BTreeMap;

use protocol::{Column, ColumnKind, DatasetSchema, Fixture, FixtureValue, ForeignKey, Row, Table};

/// SplitMix64 generator (public domain reference algorithm).
#[derive(Debug, Clone)]
pub struct SplitMix(pub u64);

impl SplitMix {
    pub fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }

    pub fn below(&mut self, n: u64) -> u64 {
        if n == 0 {
            0
        } else {
            self.next_u64() % n
        }
    }

    pub fn chance(&mut self, permille: u64) -> bool {
        self.below(1000) < permille
    }
}

#[derive(Debug, Clone, Copy)]
pub struct SchemaSpec {
    pub tables: usize,
    /// Probability (per mille) of a foreign key from table i to each earlier table.
    pub fk_permille: u64,
    pub self_ref_permille: u64,
    pub composite_permille: u64,
    /// Probability of a deferrable back reference creating a multi-table cycle.
    pub cycle_permille: u64,
}

impl Default for SchemaSpec {
    fn default() -> Self {
        SchemaSpec { tables: 4, fk_permille: 500, self_ref_permille: 250, composite_permille: 250, cycle_permille: 150 }
    }
}

fn col(name: &str, kind: ColumnKind, nullable: bool) -> Column {
    Column::new(name, kind, nullable)
}

pub fn table_name(i: usize) -> String {
    format!("public.t{i}")
}

/// Random schema: integer PKs (some composite `(id, k)`), nullable FKs to earlier tables
/// (composite where the parent PK is composite), optional self references and deferrable back
/// references.
pub fn random_schema(seed: u64, spec: SchemaSpec) -> DatasetSchema {
    let mut g = SplitMix(seed ^ 0x5eed_5c4e_a000_0001);
    let composite: Vec<bool> = (0..spec.tables).map(|_| g.chance(spec.composite_permille)).collect();
    let mut tables = Vec::new();
    for i in 0..spec.tables {
        let mut columns = vec![col("id", ColumnKind::Integer, false)];
        let mut pk = vec!["id".to_string()];
        if composite[i] {
            columns.push(col("k", ColumnKind::Integer, false));
            pk.push("k".into());
        }
        columns.push(col("v", ColumnKind::Integer, true));
        columns.push(col("s", ColumnKind::Text, true));
        let mut fks = Vec::new();
        let add_ref = |columns: &mut Vec<Column>, fks: &mut Vec<ForeignKey>, j: usize, prefix: &str, deferrable: bool| {
            let mut cols = vec![format!("{prefix}{j}")];
            columns.push(col(&cols[0], ColumnKind::Integer, true));
            let mut refs = vec!["id".to_string()];
            if composite[j] {
                let k = format!("{prefix}{j}_k");
                columns.push(col(&k, ColumnKind::Integer, true));
                cols.push(k);
                refs.push("k".into());
            }
            fks.push(ForeignKey {
                name: format!("fk_{i}_{prefix}{j}"),
                columns: cols,
                ref_table: table_name(j),
                ref_columns: refs,
                deferrable,
                initially_deferred: false,
                on_delete: "NO ACTION".into(),
            });
        };
        for j in 0..i {
            if g.chance(spec.fk_permille) {
                add_ref(&mut columns, &mut fks, j, "r", false);
            }
        }
        if g.chance(spec.self_ref_permille) {
            add_ref(&mut columns, &mut fks, i, "p", false);
        }
        for j in (i + 1)..spec.tables {
            if g.chance(spec.cycle_permille) {
                add_ref(&mut columns, &mut fks, j, "b", true);
            }
        }
        tables.push(Table {
            name: table_name(i),
            columns,
            primary_key: pk,
            uniques: Vec::new(),
            foreign_keys: fks,
            checks: Vec::new(),
            row_estimate: None,
            unsupported: Vec::new(),
        });
    }
    DatasetSchema { schema_version: Default::default(), engine: Default::default(), tables, unsupported: Vec::new() }
}

/// Random fixture for a `random_schema` schema with `0..=max_rows` rows per table (exactly
/// `rows_per_table` when given). References point at existing rows (self references only to
/// earlier rows); `orphan_permille` injects dangling references.
pub fn random_fixture(schema: &DatasetSchema, seed: u64, max_rows: usize, exact_rows: Option<usize>, orphan_permille: u64) -> Fixture {
    let mut g = SplitMix(seed ^ 0xf1c7_0e5d_0000_0002);
    let counts: Vec<usize> = schema.tables.iter().map(|_| exact_rows.unwrap_or_else(|| g.below(max_rows as u64 + 1) as usize)).collect();
    let mut tables = BTreeMap::new();
    for (ti, t) in schema.tables.iter().enumerate() {
        let composite = t.primary_key.len() == 2;
        let mut rows = Vec::with_capacity(counts[ti]);
        for r in 0..counts[ti] {
            let id = (r + 1) as i64;
            let mut row: Row = BTreeMap::new();
            row.insert("id".into(), FixtureValue::Int(id));
            if composite {
                row.insert("k".into(), FixtureValue::Int(1));
            }
            row.insert("v".into(), if g.chance(200) { FixtureValue::Null } else { FixtureValue::Int(g.below(100) as i64) });
            row.insert("s".into(), if g.chance(200) { FixtureValue::Null } else { FixtureValue::Str(format!("s{}", g.below(50))) });
            for fk in &t.foreign_keys {
                let parent = schema.tables.iter().position(|x| x.name == fk.ref_table).unwrap_or(0);
                let is_self = parent == ti;
                let available = if is_self { r } else { counts[parent] };
                let value = if g.chance(250) || available == 0 {
                    None
                } else if g.chance(orphan_permille) {
                    Some(9_999_999)
                } else {
                    Some((g.below(available as u64) + 1) as i64)
                };
                for (ci, c) in fk.columns.iter().enumerate() {
                    let v = match value {
                        None => FixtureValue::Null,
                        Some(v) => FixtureValue::Int(if ci == 0 { v } else { 1 }),
                    };
                    row.insert(c.clone(), v);
                }
            }
            rows.push(row);
        }
        if !rows.is_empty() || g.chance(500) {
            tables.insert(t.name.clone(), rows);
        }
    }
    Fixture { tables, ..Default::default() }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deterministic() {
        let s1 = random_schema(7, SchemaSpec::default());
        let s2 = random_schema(7, SchemaSpec::default());
        assert_eq!(s1, s2);
        let f1 = random_fixture(&s1, 3, 10, None, 0);
        let f2 = random_fixture(&s1, 3, 10, None, 0);
        assert_eq!(f1, f2);
        crate::SchemaIndex::new(&s1).unwrap();
    }
}
