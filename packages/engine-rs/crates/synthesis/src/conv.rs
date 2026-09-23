//! Conversions between evaluation values and fixture cells, and neighbourhoods of values used
//! by the solver to satisfy comparisons.

use protocol::{ColumnKind, ColumnType, FixtureValue};

use constraints::values::{check_type, format_date, format_time, format_timestamp, Dec, Temporal, Val, NANOS_PER_DAY, NANOS_PER_SEC};

/// Encode an evaluation value as a cell of column type `ty`; `None` when it cannot be represented
/// exactly or does not type-check.
pub fn to_cell(ty: &ColumnType, v: &Val) -> Option<FixtureValue> {
    use ColumnKind as K;
    let cell = match (ty.kind, v) {
        (_, Val::Null) => FixtureValue::Null,
        (_, Val::Opaque) => return None,
        (K::Smallint | K::Integer | K::Bigint, Val::Num(d)) => {
            if !d.is_integer() {
                return None;
            }
            FixtureValue::Int(d.to_i64()?)
        }
        (K::Smallint | K::Integer | K::Bigint, Val::Str(s)) => {
            let d = Dec::parse(s)?;
            if !d.is_integer() {
                return None;
            }
            FixtureValue::Int(d.to_i64()?)
        }
        (K::Numeric | K::Real | K::Double, Val::Num(d)) => {
            if ty.kind == K::Numeric && d.s > ty.scale.unwrap_or(u32::MAX) {
                return None;
            }
            match (d.is_integer(), d.to_i64()) {
                (true, Some(i)) => FixtureValue::Int(i),
                _ => FixtureValue::Str(d.to_text(0)),
            }
        }
        (K::Numeric | K::Real | K::Double, Val::Str(s)) => {
            let d = Dec::parse(s)?;
            return to_cell(ty, &Val::Num(d));
        }
        (K::Boolean, Val::Bool(b)) => FixtureValue::Bool(*b),
        (K::Date, Val::Time(Temporal::Date(d))) => FixtureValue::Str(format_date(*d)),
        (K::Date, Val::Time(Temporal::Ts(n))) => {
            if n.rem_euclid(NANOS_PER_DAY) != 0 {
                return None;
            }
            FixtureValue::Str(format_date(i64::try_from(n.div_euclid(NANOS_PER_DAY)).ok()?))
        }
        (K::Timestamp | K::Timestamptz, Val::Time(Temporal::Date(d))) => {
            FixtureValue::Str(format_timestamp(i128::from(*d) * NANOS_PER_DAY, ty.kind == K::Timestamptz))
        }
        (K::Timestamp | K::Timestamptz, Val::Time(Temporal::Ts(n))) => {
            FixtureValue::Str(format_timestamp(*n, ty.kind == K::Timestamptz))
        }
        (K::Time, Val::Time(Temporal::Time(n))) => FixtureValue::Str(format_time(*n)),
        (K::Enum, Val::Enum { ord, labels }) => FixtureValue::Str(labels.get(*ord)?.clone()),
        (K::Boolean | K::Date | K::Timestamp | K::Timestamptz | K::Time, Val::Str(s)) => {
            if ty.kind == K::Boolean {
                match s.trim().to_ascii_lowercase().as_str() {
                    "true" | "t" => FixtureValue::Bool(true),
                    "false" | "f" => FixtureValue::Bool(false),
                    _ => return None,
                }
            } else {
                FixtureValue::Str(s.clone())
            }
        }
        (_, Val::Time(t)) => FixtureValue::Str(match t {
            Temporal::Date(d) => format_date(*d),
            Temporal::Ts(n) => format_timestamp(*n, false),
            Temporal::Time(n) => format_time(*n),
        }),
        (_, other) => FixtureValue::Str(other.text()?),
    };
    if cell.is_null() || check_type(ty, &cell).is_ok() {
        Some(cell)
    } else {
        None
    }
}

fn dec(text: &str) -> Dec {
    Dec::parse(text).unwrap_or(Dec::ZERO)
}

/// Values around `v`, nearest first (the value itself, then small steps both ways).
pub fn near<'s>(v: &Val<'s>) -> Vec<Val<'s>> {
    let mut out: Vec<Val<'s>> = Vec::new();
    match v {
        Val::Num(d) => {
            out.push(Val::Num(*d));
            for step in ["1", "0.01", "0.5", "10", "1000", "0.000001"] {
                let s = dec(step);
                if let Some(x) = d.add(s) {
                    out.push(Val::Num(x));
                }
                if let Some(x) = d.sub(s) {
                    out.push(Val::Num(x));
                }
            }
            out.push(Val::Num(Dec::from_i128(d.floor())));
            out.push(Val::Num(Dec::from_i128(d.ceil())));
            out.push(Val::Num(Dec::ZERO));
        }
        Val::Str(s) => {
            out.push(Val::Str(s.clone()));
            out.push(Val::Str(format!("{s}a")));
            out.push(Val::Str(String::new()));
            let mut shorter = s.clone();
            shorter.pop();
            out.push(Val::Str(shorter));
            out.push(Val::Str("a".into()));
            out.push(Val::Str("zz".into()));
        }
        Val::Time(Temporal::Date(d)) => {
            for k in [0i64, 1, -1, 31, -31, 366, -366] {
                out.push(Val::Time(Temporal::Date(d.saturating_add(k))));
            }
        }
        Val::Time(Temporal::Ts(n)) => {
            for k in [0i128, NANOS_PER_SEC, -NANOS_PER_SEC, NANOS_PER_DAY, -NANOS_PER_DAY, 1000, -1000] {
                out.push(Val::Time(Temporal::Ts(n.saturating_add(k))));
            }
        }
        Val::Time(Temporal::Time(n)) => {
            let sec = NANOS_PER_SEC as i64;
            for k in [0i64, sec, -sec, 60 * sec, -60 * sec] {
                let x = n + k;
                if (0..NANOS_PER_DAY as i64).contains(&x) {
                    out.push(Val::Time(Temporal::Time(x)));
                }
            }
        }
        Val::Bool(b) => {
            out.push(Val::Bool(*b));
            out.push(Val::Bool(!*b));
        }
        Val::Enum { ord, labels } => {
            out.push(Val::Enum { ord: *ord, labels });
            if ord + 1 < labels.len() {
                out.push(Val::Enum { ord: ord + 1, labels });
            }
            if *ord > 0 {
                out.push(Val::Enum { ord: ord - 1, labels });
            }
        }
        Val::Null | Val::Opaque => {}
    }
    out
}

/// Text form of a cell used for forbidden-value matching.
pub fn cell_text(v: &FixtureValue) -> Option<String> {
    match v {
        FixtureValue::Null => None,
        FixtureValue::Bool(b) => Some(b.to_string()),
        FixtureValue::Int(i) => Some(i.to_string()),
        FixtureValue::Str(s) => Some(s.clone()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ty(json: &str) -> ColumnType {
        serde_json::from_str(json).unwrap()
    }

    #[test]
    fn converts_per_type() {
        let int = ty(r#"{"kind":"integer"}"#);
        assert_eq!(to_cell(&int, &Val::Num(dec("5"))), Some(FixtureValue::Int(5)));
        assert_eq!(to_cell(&int, &Val::Num(dec("5.5"))), None);
        let num = ty(r#"{"kind":"numeric","precision":5,"scale":2}"#);
        assert_eq!(to_cell(&num, &Val::Num(dec("1.25"))), Some(FixtureValue::Str("1.25".into())));
        assert_eq!(to_cell(&num, &Val::Num(dec("1.255"))), None);
        assert_eq!(to_cell(&num, &Val::Num(dec("12345"))), None);
        let date = ty(r#"{"kind":"date"}"#);
        assert_eq!(to_cell(&date, &Val::Time(Temporal::Date(0))), Some(FixtureValue::Str("1970-01-01".into())));
        let tz = ty(r#"{"kind":"timestamptz"}"#);
        assert_eq!(
            to_cell(&tz, &Val::Time(Temporal::Date(1))),
            Some(FixtureValue::Str("1970-01-02T00:00:00+00:00".into()))
        );
        let text = ty(r#"{"kind":"varchar","length":3}"#);
        assert_eq!(to_cell(&text, &Val::Str("abcd".into())), None);
        assert_eq!(to_cell(&text, &Val::Num(dec("12"))), Some(FixtureValue::Str("12".into())));
    }

    #[test]
    fn near_starts_with_value() {
        let v = Val::Num(dec("3"));
        let n = near(&v);
        assert!(matches!(&n[0], Val::Num(d) if d.cmp_dec(&dec("3")).is_eq()));
        assert!(n.len() > 5);
    }
}
