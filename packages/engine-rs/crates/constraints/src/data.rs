//! Column-indexed view of a fixture, foreign-key row links and the global row graph used by
//! closure and reduction.

use std::borrow::Borrow;
use std::collections::{BTreeMap, HashMap};

use protocol::{Deadline, EngineFailure, EngineResult, Fixture, FixtureValue, Row, RowRef};

use crate::schema::SchemaIndex;
use crate::values::{key_atom, KeyAtom};

pub static NULL_VALUE: FixtureValue = FixtureValue::Null;

/// `[table][row][column]` cells in schema column order; `None` = column absent from the row.
#[derive(Debug, Clone, Default)]
pub struct Dataset<V> {
    pub tables: Vec<Vec<Vec<Option<V>>>>,
}

impl<V: Borrow<FixtureValue>> Dataset<V> {
    pub fn rows(&self, t: usize) -> usize {
        self.tables[t].len()
    }

    /// Cell value; absent cells read as NULL.
    pub fn value(&self, t: usize, r: usize, c: usize) -> &FixtureValue {
        match &self.tables[t][r][c] {
            Some(v) => v.borrow(),
            None => &NULL_VALUE,
        }
    }

    pub fn present(&self, t: usize, r: usize, c: usize) -> bool {
        self.tables[t][r][c].is_some()
    }

    pub fn total_rows(&self) -> usize {
        self.tables.iter().map(Vec::len).sum()
    }
}

impl Dataset<FixtureValue> {
    pub fn empty(idx: &SchemaIndex) -> Self {
        Dataset { tables: vec![Vec::new(); idx.tables.len()] }
    }

    pub fn set(&mut self, t: usize, r: usize, c: usize, v: FixtureValue) {
        self.tables[t][r][c] = Some(v);
    }

    /// Convert to a fixture containing every non-empty table (absent cells stay absent).
    pub fn to_fixture(&self, idx: &SchemaIndex) -> Fixture {
        let mut tables = BTreeMap::new();
        for (t, rows) in self.tables.iter().enumerate() {
            if rows.is_empty() {
                continue;
            }
            let out: Vec<Row> = rows
                .iter()
                .map(|row| {
                    row.iter().enumerate().filter_map(|(c, v)| v.as_ref().map(|v| (idx.column(t, c).name.clone(), v.clone()))).collect()
                })
                .collect();
            tables.insert(idx.tables[t].name.clone(), out);
        }
        Fixture { tables, ..Default::default() }
    }

    /// Owned copy of a borrowed dataset.
    pub fn from_borrowed(d: &Dataset<&FixtureValue>) -> Self {
        Dataset { tables: d.tables.iter().map(|rows| rows.iter().map(|row| row.iter().map(|v| v.cloned()).collect()).collect()).collect() }
    }
}

/// A fixture resolved against a schema.
#[derive(Debug)]
pub struct Loaded<'f> {
    pub data: Dataset<&'f FixtureValue>,
    /// Fixture tables that the schema does not declare (sorted).
    pub unknown_tables: Vec<String>,
    /// `(table, row, column name)` of cells whose column the table does not declare.
    pub unknown_columns: Vec<(usize, usize, String)>,
    /// Original fixture rows per schema table (empty when the fixture has none).
    pub source: Vec<&'f [Row]>,
}

pub fn load<'f>(idx: &SchemaIndex, fixture: &'f Fixture, deadline: &Deadline) -> EngineResult<Loaded<'f>> {
    let mut data = Dataset { tables: vec![Vec::new(); idx.tables.len()] };
    let mut source: Vec<&'f [Row]> = vec![&[]; idx.tables.len()];
    let mut unknown_tables = Vec::new();
    let mut unknown_columns = Vec::new();
    for (name, rows) in &fixture.tables {
        let Some(t) = idx.table(name) else {
            unknown_tables.push(name.clone());
            continue;
        };
        source[t] = rows.as_slice();
        let ncols = idx.ncols(t);
        let mut out = Vec::with_capacity(rows.len());
        for (r, row) in rows.iter().enumerate() {
            deadline.tick()?;
            let mut cells: Vec<Option<&'f FixtureValue>> = vec![None; ncols];
            for (col, v) in row {
                match idx.col(t, col) {
                    Some(c) => cells[c] = Some(v),
                    None => unknown_columns.push((t, r, col.clone())),
                }
            }
            out.push(cells);
        }
        data.tables[t] = out;
    }
    Ok(Loaded { data, unknown_tables, unknown_columns, source })
}

impl Loaded<'_> {
    pub fn require_known(&self) -> EngineResult<()> {
        if let Some(t) = self.unknown_tables.first() {
            return Err(EngineFailure::schema(format!("fixture table {t} is not part of the schema"))
                .detail("table", t.clone())
                .detail("unknown_tables", self.unknown_tables.len()));
        }
        Ok(())
    }
}

/// Compressed adjacency lists.
#[derive(Debug, Clone, Default)]
pub struct Csr {
    pub offsets: Vec<u32>,
    pub targets: Vec<u32>,
}

impl Csr {
    pub fn of(&self, i: usize) -> &[u32] {
        let (a, b) = (self.offsets[i] as usize, self.offsets[i + 1] as usize);
        &self.targets[a..b]
    }

    pub fn len(&self) -> usize {
        self.offsets.len().saturating_sub(1)
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Build from `(source, target)` pairs over `n` sources.
    pub fn from_pairs(n: usize, mut pairs: Vec<(u32, u32)>) -> Csr {
        pairs.sort_unstable();
        pairs.dedup();
        let mut offsets = vec![0u32; n + 1];
        for &(s, _) in &pairs {
            offsets[s as usize + 1] += 1;
        }
        for i in 0..n {
            offsets[i + 1] += offsets[i];
        }
        let targets = pairs.into_iter().map(|(_, t)| t).collect();
        Csr { offsets, targets }
    }

    pub fn transpose(&self, n_targets: usize) -> Csr {
        let mut pairs = Vec::with_capacity(self.targets.len());
        for s in 0..self.len() {
            for &t in self.of(s) {
                pairs.push((t, s as u32));
            }
        }
        Csr::from_pairs(n_targets, pairs)
    }
}

/// Normalized key of row `r` of table `t` over `cols`, read through the kinds of `kind_cols` of
/// table `kind_t` (the referenced side for foreign keys). `None` if any cell is NULL.
pub fn key_of<V: Borrow<FixtureValue>>(
    idx: &SchemaIndex,
    data: &Dataset<V>,
    t: usize,
    r: usize,
    cols: &[usize],
    kind_t: usize,
    kind_cols: &[usize],
) -> Option<Vec<KeyAtom>> {
    let mut key = Vec::with_capacity(cols.len());
    for (i, &c) in cols.iter().enumerate() {
        let a = key_atom(idx.kind(kind_t, kind_cols[i]), data.value(t, r, c));
        if a.is_null() {
            return None;
        }
        key.push(a);
    }
    Some(key)
}

/// Index of table `t` rows by their (non-null) values in `cols`.
pub fn index_rows<V: Borrow<FixtureValue>>(
    idx: &SchemaIndex,
    data: &Dataset<V>,
    t: usize,
    cols: &[usize],
    deadline: &Deadline,
) -> EngineResult<HashMap<Vec<KeyAtom>, Vec<u32>>> {
    let mut map: HashMap<Vec<KeyAtom>, Vec<u32>> = HashMap::with_capacity(data.rows(t));
    for r in 0..data.rows(t) {
        deadline.tick()?;
        if let Some(k) = key_of(idx, data, t, r, cols, t, cols) {
            map.entry(k).or_default().push(r as u32);
        }
    }
    Ok(map)
}

/// For foreign key `fk`: child row -> matching parent rows.
pub fn fk_links<V: Borrow<FixtureValue>>(idx: &SchemaIndex, data: &Dataset<V>, fk: usize, deadline: &Deadline) -> EngineResult<Csr> {
    let f = &idx.fks[fk];
    let parents = index_rows(idx, data, f.ref_table, &f.ref_cols, deadline)?;
    let mut pairs = Vec::new();
    for r in 0..data.rows(f.table) {
        deadline.tick()?;
        if let Some(k) = key_of(idx, data, f.table, r, &f.cols, f.ref_table, &f.ref_cols) {
            if let Some(ps) = parents.get(&k) {
                for &p in ps {
                    pairs.push((r as u32, p));
                }
            }
        }
    }
    Ok(Csr::from_pairs(data.rows(f.table), pairs))
}

/// Global row graph: every row gets a global id `offset[table] + row`.
#[derive(Debug, Clone)]
pub struct RowGraph {
    pub offsets: Vec<usize>,
    pub total: usize,
    /// gid -> parent gids (all foreign keys)
    pub parents: Csr,
    /// gid -> child gids
    pub children: Csr,
    /// gid -> (child gid, fk id) pairs, CSR offsets (used for `include_children_via`)
    child_edge_offsets: Vec<u32>,
    child_edge_targets: Vec<(u32, u32)>,
}

impl RowGraph {
    pub fn build<V: Borrow<FixtureValue>>(idx: &SchemaIndex, data: &Dataset<V>, deadline: &Deadline) -> EngineResult<Self> {
        let mut offsets = Vec::with_capacity(idx.tables.len() + 1);
        let mut total = 0usize;
        for t in 0..idx.tables.len() {
            offsets.push(total);
            total += data.rows(t);
        }
        offsets.push(total);
        if total > u32::MAX as usize {
            return Err(EngineFailure::budget("fixture exceeds 4294967295 rows"));
        }
        let mut pairs = Vec::new();
        let mut labelled: Vec<(u32, u32, u32)> = Vec::new();
        for f in &idx.fks {
            let links = fk_links(idx, data, f.id, deadline)?;
            for r in 0..links.len() {
                let child = (offsets[f.table] + r) as u32;
                for &p in links.of(r) {
                    let parent = (offsets[f.ref_table] + p as usize) as u32;
                    pairs.push((child, parent));
                    labelled.push((parent, child, f.id as u32));
                }
            }
        }
        let parents = Csr::from_pairs(total, pairs);
        let children = parents.transpose(total);
        labelled.sort_unstable();
        labelled.dedup();
        let mut child_edge_offsets = vec![0u32; total + 1];
        for &(p, _, _) in &labelled {
            child_edge_offsets[p as usize + 1] += 1;
        }
        for i in 0..total {
            child_edge_offsets[i + 1] += child_edge_offsets[i];
        }
        let child_edge_targets = labelled.into_iter().map(|(_, c, f)| (c, f)).collect();
        Ok(RowGraph { offsets, total, parents, children, child_edge_offsets, child_edge_targets })
    }

    /// `(child gid, fk id)` pairs of the rows referencing `gid`, sorted.
    pub fn child_edges(&self, gid: usize) -> &[(u32, u32)] {
        let (a, b) = (self.child_edge_offsets[gid] as usize, self.child_edge_offsets[gid + 1] as usize);
        &self.child_edge_targets[a..b]
    }

    pub fn gid(&self, t: usize, r: usize) -> usize {
        self.offsets[t] + r
    }

    pub fn locate(&self, gid: usize) -> (usize, usize) {
        let t = match self.offsets.binary_search(&gid) {
            Ok(mut i) => {
                // skip empty tables sharing the same offset
                while i + 1 < self.offsets.len() && self.offsets[i + 1] == gid {
                    i += 1;
                }
                i
            }
            Err(i) => i - 1,
        };
        (t, gid - self.offsets[t])
    }

    /// Mark the upward closure (all ancestors through foreign keys) of `seeds` in `mark`.
    pub fn up_closure(&self, seeds: impl IntoIterator<Item = usize>, mark: &mut [bool]) {
        let mut stack: Vec<usize> = Vec::new();
        for s in seeds {
            if !mark[s] {
                mark[s] = true;
                stack.push(s);
            }
        }
        while let Some(g) = stack.pop() {
            for &p in self.parents.of(g) {
                let p = p as usize;
                if !mark[p] {
                    mark[p] = true;
                    stack.push(p);
                }
            }
        }
    }

    /// Rows within `within` that depend (transitively) on any of `seeds`, seeds included.
    pub fn down_closure(&self, seeds: impl IntoIterator<Item = usize>, within: &[bool]) -> Vec<bool> {
        let mut mark = vec![false; self.total];
        let mut stack: Vec<usize> = Vec::new();
        for s in seeds {
            if within[s] && !mark[s] {
                mark[s] = true;
                stack.push(s);
            }
        }
        while let Some(g) = stack.pop() {
            for &c in self.children.of(g) {
                let c = c as usize;
                if within[c] && !mark[c] {
                    mark[c] = true;
                    stack.push(c);
                }
            }
        }
        mark
    }
}

/// Key reported for a row: primary-key values, or every column value when the table has no PK.
pub fn row_key<V: Borrow<FixtureValue>>(idx: &SchemaIndex, data: &Dataset<V>, t: usize, r: usize) -> Vec<FixtureValue> {
    let pk = &idx.tables[t].pk;
    if pk.is_empty() {
        (0..idx.ncols(t)).map(|c| data.value(t, r, c).clone()).collect()
    } else {
        pk.iter().map(|&c| data.value(t, r, c).clone()).collect()
    }
}

/// Roots per table up to which rows are matched by a linear scan instead of a hash index.
const ROOT_SCAN_LIMIT: usize = 8;

/// Resolve row references to global ids (every matching row; duplicates are all included).
/// Key columns are the primary key, or every column for tables without one (NULLs then compare
/// equal); a primary-key reference with a NULL component matches nothing.
pub fn resolve_roots<V: Borrow<FixtureValue>>(
    idx: &SchemaIndex,
    data: &Dataset<V>,
    graph: &RowGraph,
    roots: &[RowRef],
    deadline: &Deadline,
) -> EngineResult<Vec<usize>> {
    let mut per_table: HashMap<&str, usize> = HashMap::new();
    for root in roots {
        *per_table.entry(root.table.as_str()).or_default() += 1;
    }
    let mut indexes: HashMap<usize, HashMap<Vec<KeyAtom>, Vec<u32>>> = HashMap::new();
    let mut out = Vec::new();
    for (i, root) in roots.iter().enumerate() {
        let t = idx.table(&root.table).ok_or_else(|| {
            EngineFailure::schema(format!("root {i} references unknown table {}", root.table))
                .detail("table", root.table.clone())
                .detail("root_index", i)
        })?;
        let has_pk = !idx.tables[t].pk.is_empty();
        let cols: Vec<usize> = if has_pk { idx.tables[t].pk.clone() } else { (0..idx.ncols(t)).collect() };
        if root.key.len() != cols.len() {
            return Err(EngineFailure::invalid(format!(
                "root {i} of table {} has {} key values, expected {}",
                root.table,
                root.key.len(),
                cols.len()
            ))
            .detail("root_index", i));
        }
        let key: Vec<KeyAtom> = cols.iter().zip(&root.key).map(|(&c, v)| key_atom(idx.kind(t, c), v)).collect();
        let mut matched: Vec<u32> = Vec::new();
        if has_pk && key.iter().any(KeyAtom::is_null) {
            // NULL never equals a primary-key value
        } else if per_table[root.table.as_str()] <= ROOT_SCAN_LIMIT {
            for r in 0..data.rows(t) {
                deadline.tick()?;
                if cols.iter().zip(&key).all(|(&c, k)| key_atom(idx.kind(t, c), data.value(t, r, c)) == *k) {
                    matched.push(r as u32);
                }
            }
        } else {
            if let std::collections::hash_map::Entry::Vacant(slot) = indexes.entry(t) {
                let ix = if has_pk {
                    index_rows(idx, data, t, &cols, deadline)?
                } else {
                    let mut m: HashMap<Vec<KeyAtom>, Vec<u32>> = HashMap::new();
                    for r in 0..data.rows(t) {
                        deadline.tick()?;
                        let k: Vec<KeyAtom> = cols.iter().map(|&c| key_atom(idx.kind(t, c), data.value(t, r, c))).collect();
                        m.entry(k).or_default().push(r as u32);
                    }
                    m
                };
                slot.insert(ix);
            }
            if let Some(rows) = indexes[&t].get(&key) {
                matched.clone_from(rows);
            }
        }
        if matched.is_empty() {
            return Err(EngineFailure::invalid(format!("root {i} of table {} matches no fixture row", root.table))
                .detail("root_index", i)
                .detail("table", root.table.clone()));
        }
        out.extend(matched.into_iter().map(|r| graph.gid(t, r as usize)));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn csr_roundtrip() {
        let c = Csr::from_pairs(3, vec![(0, 2), (0, 1), (2, 0), (0, 1)]);
        assert_eq!(c.of(0), &[1, 2]);
        assert!(c.of(1).is_empty());
        assert_eq!(c.of(2), &[0]);
        let t = c.transpose(3);
        assert_eq!(t.of(0), &[2]);
        assert_eq!(t.of(1), &[0]);
        assert_eq!(t.of(2), &[0]);
    }
}
