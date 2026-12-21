// SPDX-License-Identifier: Apache-2.0
//! Deterministic, seeded value generation per column type, primary-key values and boundary
//! values (FR-30, FR-32). Every value is derived from `(seed, label)` through SHA-256 -> ChaCha8,
//! so output depends only on the seed, the schema and `GENERATOR_VERSION`.

use protocol::{ColumnKind, ColumnType, FixtureValue, JsonInt, GENERATOR_VERSION};
use rand_chacha::rand_core::{RngCore, SeedableRng};
use rand_chacha::ChaCha8Rng;
use sha2::{Digest, Sha256};

use constraints::schema::SchemaIndex;
use constraints::values::{check_type, format_date, format_time, format_timestamp, Dec, NANOS_PER_SEC};

/// Days since the epoch of 2024-01-01 (base date of generated temporals).
const BASE_DAY: i64 = 19_723;

pub fn rng_for(seed: JsonInt, label: &str) -> ChaCha8Rng {
    let mut h = Sha256::new();
    h.update(GENERATOR_VERSION.as_bytes());
    h.update([0u8]);
    h.update(seed.to_le_bytes());
    h.update(label.as_bytes());
    let digest: [u8; 32] = h.finalize().into();
    ChaCha8Rng::from_seed(digest)
}

fn truncate(s: String, ty: &ColumnType) -> String {
    match ty.length {
        Some(n) if matches!(ty.kind, ColumnKind::Varchar | ColumnKind::Char) => s.chars().take(n as usize).collect(),
        _ => s,
    }
}

fn hex(bytes: &[u8]) -> String {
    protocol::canonical::hex(bytes)
}

fn uuid_from(bytes: [u8; 16]) -> String {
    let mut b = bytes;
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    let h = hex(&b);
    format!("{}-{}-{}-{}-{}", &h[..8], &h[8..12], &h[12..16], &h[16..20], &h[20..])
}

fn short_name(table: &str) -> String {
    let base = table.rsplit('.').next().unwrap_or(table);
    let s: String = base.chars().filter(|c| c.is_ascii_alphanumeric()).take(8).collect();
    if s.is_empty() {
        "row".into()
    } else {
        s.to_ascii_lowercase()
    }
}

#[derive(Debug, Clone, Copy)]
pub struct Gen {
    pub seed: JsonInt,
}

impl Gen {
    pub fn rng(&self, label: &str) -> ChaCha8Rng {
        rng_for(self.seed, label)
    }

    /// Synthetic value for a non-key column. `None` when the type cannot be synthesized
    /// (`other` without a literal default, enum without labels) or the column is generated.
    pub fn value(&self, idx: &SchemaIndex, t: usize, c: usize, row: usize, salt: u32) -> Option<FixtureValue> {
        let col = idx.column(t, c);
        if col.is_generated() {
            return None;
        }
        let ty = &col.ty;
        let mut rng = self.rng(&format!("v/{}/{}/{row}/{salt}", idx.tables[t].name, col.name));
        let n = row as u64 + 1;
        let r = rng.next_u64();
        let lname = col.name.to_ascii_lowercase();
        let v = match ty.kind {
            ColumnKind::Smallint | ColumnKind::Integer | ColumnKind::Bigint => FixtureValue::Int(1 + (r % 1000) as i64),
            ColumnKind::Numeric => {
                let scale = ty.scale.unwrap_or(2).min(6);
                let int_digits = ty.precision.map(|p| p.saturating_sub(scale)).unwrap_or(4).min(4);
                let int_part = if int_digits == 0 { 0 } else { (r % 10u64.pow(int_digits)) as i128 };
                let frac = if scale == 0 { 0 } else { ((r >> 20) % 10u64.pow(scale)) as i128 };
                let m = int_part * 10i128.pow(scale) + frac;
                FixtureValue::Str(Dec { m, s: scale }.to_text(scale))
            }
            ColumnKind::Real | ColumnKind::Double => FixtureValue::Str(format!("{}.{}", r % 1000, (r >> 16) % 10)),
            ColumnKind::Text | ColumnKind::Varchar | ColumnKind::Char => {
                let tag = (r % 0xffff) as u32;
                let s = if lname.contains("email") {
                    format!("user{n}.{tag:04x}@example.test")
                } else if lname.contains("phone") {
                    format!("+1-555-01{:02}", (r % 100))
                } else if lname.contains("url") || lname.contains("website") {
                    format!("https://example.test/{}/{n}", short_name(&col.name))
                } else if lname.contains("name") {
                    format!("Synthetic {} {n}", short_name(&col.name))
                } else {
                    format!("{}-{n}-{tag:04x}", short_name(&col.name))
                };
                FixtureValue::Str(truncate(s, ty))
            }
            ColumnKind::Boolean => FixtureValue::Bool(r & 1 == 1),
            ColumnKind::Date => FixtureValue::Str(format_date(BASE_DAY + (r % 366) as i64)),
            ColumnKind::Time => FixtureValue::Str(format_time(((r % 86_400) as i64) * 1_000_000_000)),
            ColumnKind::Timestamp | ColumnKind::Timestamptz => {
                let secs = i128::from(BASE_DAY) * 86_400 + (r % (366 * 86_400)) as i128;
                FixtureValue::Str(format_timestamp(secs * NANOS_PER_SEC, ty.kind == ColumnKind::Timestamptz))
            }
            ColumnKind::Interval => FixtureValue::Str(format!("{} days", 1 + r % 30)),
            ColumnKind::Uuid => {
                let mut b = [0u8; 16];
                rng.fill_bytes(&mut b);
                FixtureValue::Str(uuid_from(b))
            }
            ColumnKind::Json | ColumnKind::Jsonb => FixtureValue::Str(format!("{{\"n\":{}}}", r % 1000)),
            ColumnKind::Bytea => FixtureValue::Str(format!("\\x{:04x}", r % 65_536)),
            ColumnKind::Enum => {
                let labels = ty.enum_values.as_ref().filter(|l| !l.is_empty())?;
                FixtureValue::Str(labels[(r % labels.len() as u64) as usize].clone())
            }
            ColumnKind::ObjectId => {
                let mut b = [0u8; 12];
                rng.fill_bytes(&mut b);
                FixtureValue::Str(hex(&b))
            }
            ColumnKind::Other => match &col.default_literal {
                Some(serde_json::Value::String(s)) => FixtureValue::Str(s.clone()),
                Some(serde_json::Value::Bool(b)) => FixtureValue::Bool(*b),
                Some(serde_json::Value::Number(num)) => match num.as_i64() {
                    Some(i) => FixtureValue::Int(i),
                    None => FixtureValue::Str(num.to_string()),
                },
                _ => return None,
            },
        };
        if check_type(ty, &v).is_ok() {
            Some(v)
        } else {
            None
        }
    }

    /// Primary-key value number `ordinal` (1-based) for a key column.
    pub fn key_value(&self, idx: &SchemaIndex, t: usize, c: usize, ordinal: u64) -> Option<FixtureValue> {
        let col = idx.column(t, c);
        let ty = &col.ty;
        let v = match ty.kind {
            ColumnKind::Smallint
            | ColumnKind::Integer
            | ColumnKind::Bigint
            | ColumnKind::Numeric
            | ColumnKind::Real
            | ColumnKind::Double => FixtureValue::Int(i64::try_from(ordinal).ok()?),
            ColumnKind::Text | ColumnKind::Varchar | ColumnKind::Char => {
                FixtureValue::Str(truncate(format!("{}-{ordinal}", short_name(&idx.tables[t].name)), ty))
            }
            ColumnKind::Uuid => {
                let mut h = Sha256::new();
                h.update(b"key\0");
                h.update(self.seed.to_le_bytes());
                h.update(idx.tables[t].name.as_bytes());
                h.update([0u8]);
                h.update(col.name.as_bytes());
                h.update(ordinal.to_le_bytes());
                let d: [u8; 32] = h.finalize().into();
                let mut b = [0u8; 16];
                b.copy_from_slice(&d[..16]);
                FixtureValue::Str(uuid_from(b))
            }
            ColumnKind::ObjectId => FixtureValue::Str(format!("{ordinal:024x}")),
            ColumnKind::Date => FixtureValue::Str(format_date(BASE_DAY + i64::try_from(ordinal).ok()?)),
            ColumnKind::Timestamp | ColumnKind::Timestamptz => {
                let secs = i128::from(BASE_DAY) * 86_400 + i128::from(ordinal);
                FixtureValue::Str(format_timestamp(secs * NANOS_PER_SEC, ty.kind == ColumnKind::Timestamptz))
            }
            ColumnKind::Enum => {
                let labels = ty.enum_values.as_ref()?;
                FixtureValue::Str(labels.get(usize::try_from(ordinal).ok()?.checked_sub(1)?)?.clone())
            }
            ColumnKind::Boolean => match ordinal {
                1 => FixtureValue::Bool(false),
                2 => FixtureValue::Bool(true),
                _ => return None,
            },
            _ => FixtureValue::Str(format!("{ordinal}")),
        };
        if check_type(ty, &v).is_ok() {
            Some(v)
        } else {
            None
        }
    }
}

/// Boundary and edge values for a column type (FR-32: unicode, boundary, null, decimals,
/// duplicates, dates). Every returned value type-checks against the column.
pub fn boundary_values(ty: &ColumnType, nullable: bool) -> Vec<FixtureValue> {
    use ColumnKind as K;
    let s = |x: &str| FixtureValue::Str(x.to_string());
    let mut out: Vec<FixtureValue> = Vec::new();
    if nullable {
        out.push(FixtureValue::Null);
    }
    match ty.kind {
        K::Smallint => out.extend([-32768, -1, 0, 1, 32767].map(FixtureValue::Int)),
        K::Integer => out.extend([i64::from(i32::MIN), -1, 0, 1, i64::from(i32::MAX)].map(FixtureValue::Int)),
        K::Bigint => out.extend([i64::MIN, -1, 0, 1, i64::MAX].map(FixtureValue::Int)),
        K::Numeric => {
            let scale = ty.scale.unwrap_or(0);
            match ty.precision {
                Some(p) => {
                    let int_digits = p.saturating_sub(scale) as usize;
                    let nines = |n: usize| "9".repeat(n.max(1));
                    let max = if scale == 0 {
                        nines(int_digits)
                    } else if int_digits == 0 {
                        format!("0.{}", nines(scale as usize))
                    } else {
                        format!("{}.{}", nines(int_digits), nines(scale as usize))
                    };
                    out.push(s("0"));
                    out.push(s(&max));
                    out.push(s(&format!("-{max}")));
                    if scale > 0 {
                        out.push(s(&format!("0.{}1", "0".repeat(scale as usize - 1))));
                    }
                }
                None => out.extend([s("0"), s("-1"), s("0.000001"), s("99999999999999999999"), s("-0.5")]),
            }
        }
        K::Real | K::Double => out.extend([s("0"), s("-0"), s("1e-37"), s("3.4028235e38"), s("NaN"), s("Infinity"), s("-Infinity")]),
        K::Text => {
            out.extend([s(""), s(" "), s("Zoë – 東京 🚀"), s("O'Brien \"quoted\" \\ back"), s("line\nbreak\ttab"), s(&"x".repeat(1024))])
        }
        K::Varchar | K::Char => {
            out.extend([s(""), s(" "), s("Zoë 東京"), s("O'Brien")]);
            if let Some(n) = ty.length {
                out.push(s(&"x".repeat(n as usize)));
            } else {
                out.push(s(&"x".repeat(1024)));
            }
        }
        K::Boolean => out.extend([FixtureValue::Bool(false), FixtureValue::Bool(true)]),
        K::Date => out.extend([s("1970-01-01"), s("2000-02-29"), s("1999-12-31"), s("2038-01-19"), s("0001-01-01"), s("9999-12-31")]),
        K::Time => out.extend([s("00:00:00"), s("23:59:59.999999"), s("12:00:00")]),
        K::Timestamp => {
            out.extend([s("1970-01-01T00:00:00"), s("2000-02-29T23:59:59.999999"), s("2038-01-19T03:14:07"), s("9999-12-31T23:59:59")])
        }
        K::Timestamptz => out.extend([
            s("1970-01-01T00:00:00+00:00"),
            s("2000-02-29T23:59:59.999999+14:00"),
            s("2038-01-19T03:14:07-12:00"),
            s("9999-12-31T23:59:59+00:00"),
        ]),
        K::Interval => out.extend([s("0"), s("-1 day"), s("1 year")]),
        K::Uuid => out.extend([s("00000000-0000-0000-0000-000000000000"), s("ffffffff-ffff-ffff-ffff-ffffffffffff")]),
        K::Json | K::Jsonb => out.extend([s("{}"), s("[]"), s("null"), s("\"\""), s("{\"a\":{\"b\":[1,2,3]}}")]),
        K::Bytea => out.extend([s("\\x"), s("\\x00ff")]),
        K::Enum => {
            if let Some(labels) = &ty.enum_values {
                out.extend(labels.iter().map(|l| s(l)));
            }
        }
        K::ObjectId => out.extend([s("000000000000000000000000"), s("ffffffffffffffffffffffff")]),
        K::Other => {}
    }
    out.retain(|v| v.is_null() || check_type(ty, v).is_ok());
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use protocol::DatasetSchema;

    fn schema() -> DatasetSchema {
        serde_json::from_str(
            r#"{"tables":[{"name":"public.users","primary_key":["id"],"columns":[
              {"name":"id","type":{"kind":"uuid"},"nullable":false},
              {"name":"email","type":{"kind":"varchar","length":20}},
              {"name":"amount","type":{"kind":"numeric","precision":6,"scale":2}},
              {"name":"born","type":{"kind":"date"}},
              {"name":"seen","type":{"kind":"timestamptz"}},
              {"name":"role","type":{"kind":"enum","enum_values":["a","b"]}},
              {"name":"blob","type":{"kind":"other"}}]}]}"#,
        )
        .unwrap()
    }

    // req: FR-32, T-09
    #[test]
    fn values_type_check_and_are_deterministic() {
        let s = schema();
        let idx = SchemaIndex::new(&s).unwrap();
        let g = Gen { seed: JsonInt(42) };
        for c in 1..6 {
            let v = g.value(&idx, 0, c, 3, 0).unwrap();
            assert!(check_type(&idx.column(0, c).ty, &v).is_ok());
            assert_eq!(Some(v), g.value(&idx, 0, c, 3, 0));
        }
        assert!(g.value(&idx, 0, 6, 0, 0).is_none(), "other without default cannot be synthesized");
        let k1 = g.key_value(&idx, 0, 0, 1).unwrap();
        let k2 = g.key_value(&idx, 0, 0, 2).unwrap();
        assert_ne!(k1, k2);
        assert_ne!(g.value(&idx, 0, 1, 3, 0), Gen { seed: JsonInt(43) }.value(&idx, 0, 1, 3, 0));
    }

    // req: FR-32
    #[test]
    fn boundaries_type_check() {
        let s = schema();
        let idx = SchemaIndex::new(&s).unwrap();
        for c in 0..7 {
            let ty = &idx.column(0, c).ty;
            for v in boundary_values(ty, true) {
                assert!(v.is_null() || check_type(ty, &v).is_ok(), "{c} {v:?}");
            }
        }
        let num = &idx.column(0, 2).ty;
        assert!(boundary_values(num, false).contains(&FixtureValue::Str("9999.99".into())));
    }
}
