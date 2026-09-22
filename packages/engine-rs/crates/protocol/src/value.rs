//! Scalar values: `FixtureValue = None | bool | int | str` and arbitrary JSON integers (seeds).

use std::fmt;

use serde::de::{self, Visitor};
use serde::{Deserialize, Deserializer, Serialize, Serializer};

/// One fixture cell. Floats are rejected (the domain encodes decimals, floats, dates and times as
/// strings); integers must fit a signed 64-bit integer, which covers every SQL integer type.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord, Default)]
pub enum FixtureValue {
    #[default]
    Null,
    Bool(bool),
    Int(i64),
    Str(String),
}

impl FixtureValue {
    pub fn is_null(&self) -> bool {
        matches!(self, FixtureValue::Null)
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            FixtureValue::Str(s) => Some(s),
            _ => None,
        }
    }

    /// Text form used for exact-value comparisons (forbidden values, leakage checks).
    pub fn text(&self) -> Option<String> {
        match self {
            FixtureValue::Null => None,
            FixtureValue::Bool(b) => Some(if *b { "true".into() } else { "false".into() }),
            FixtureValue::Int(i) => Some(i.to_string()),
            FixtureValue::Str(s) => Some(s.clone()),
        }
    }

    /// JSON type name (for diagnostics; never the value itself).
    pub fn type_name(&self) -> &'static str {
        match self {
            FixtureValue::Null => "null",
            FixtureValue::Bool(_) => "boolean",
            FixtureValue::Int(_) => "integer",
            FixtureValue::Str(_) => "string",
        }
    }
}

impl From<&str> for FixtureValue {
    fn from(s: &str) -> Self {
        FixtureValue::Str(s.to_string())
    }
}

impl From<String> for FixtureValue {
    fn from(s: String) -> Self {
        FixtureValue::Str(s)
    }
}

impl From<i64> for FixtureValue {
    fn from(i: i64) -> Self {
        FixtureValue::Int(i)
    }
}

impl From<bool> for FixtureValue {
    fn from(b: bool) -> Self {
        FixtureValue::Bool(b)
    }
}

impl Serialize for FixtureValue {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            FixtureValue::Null => serializer.serialize_unit(),
            FixtureValue::Bool(b) => serializer.serialize_bool(*b),
            FixtureValue::Int(i) => serializer.serialize_i64(*i),
            FixtureValue::Str(s) => serializer.serialize_str(s),
        }
    }
}

struct FixtureValueVisitor;

impl<'de> Visitor<'de> for FixtureValueVisitor {
    type Value = FixtureValue;

    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("a fixture value (null, boolean, integer or string)")
    }

    fn visit_unit<E: de::Error>(self) -> Result<FixtureValue, E> {
        Ok(FixtureValue::Null)
    }

    fn visit_none<E: de::Error>(self) -> Result<FixtureValue, E> {
        Ok(FixtureValue::Null)
    }

    fn visit_some<D: Deserializer<'de>>(self, d: D) -> Result<FixtureValue, D::Error> {
        d.deserialize_any(FixtureValueVisitor)
    }

    fn visit_bool<E: de::Error>(self, v: bool) -> Result<FixtureValue, E> {
        Ok(FixtureValue::Bool(v))
    }

    fn visit_i64<E: de::Error>(self, v: i64) -> Result<FixtureValue, E> {
        Ok(FixtureValue::Int(v))
    }

    fn visit_u64<E: de::Error>(self, v: u64) -> Result<FixtureValue, E> {
        i64::try_from(v)
            .map(FixtureValue::Int)
            .map_err(|_| E::custom("fixture integers must fit a signed 64-bit integer"))
    }

    fn visit_f64<E: de::Error>(self, _v: f64) -> Result<FixtureValue, E> {
        Err(E::custom("floats must be encoded as strings in fixtures"))
    }

    fn visit_str<E: de::Error>(self, v: &str) -> Result<FixtureValue, E> {
        Ok(FixtureValue::Str(v.to_string()))
    }

    fn visit_string<E: de::Error>(self, v: String) -> Result<FixtureValue, E> {
        Ok(FixtureValue::Str(v))
    }
}

impl<'de> Deserialize<'de> for FixtureValue {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_any(FixtureValueVisitor)
    }
}

/// A JSON integer that round-trips any value in `i64::MIN..=u64::MAX` (Python `int` seeds).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Default)]
pub struct JsonInt(pub i128);

impl JsonInt {
    pub fn to_le_bytes(self) -> [u8; 16] {
        self.0.to_le_bytes()
    }
}

impl From<i64> for JsonInt {
    fn from(v: i64) -> Self {
        JsonInt(i128::from(v))
    }
}

impl Serialize for JsonInt {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        if let Ok(v) = i64::try_from(self.0) {
            serializer.serialize_i64(v)
        } else if let Ok(v) = u64::try_from(self.0) {
            serializer.serialize_u64(v)
        } else {
            Err(serde::ser::Error::custom("integer out of range"))
        }
    }
}

struct JsonIntVisitor;

impl Visitor<'_> for JsonIntVisitor {
    type Value = JsonInt;

    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("an integer between -2^63 and 2^64-1")
    }

    fn visit_i64<E: de::Error>(self, v: i64) -> Result<JsonInt, E> {
        Ok(JsonInt(i128::from(v)))
    }

    fn visit_u64<E: de::Error>(self, v: u64) -> Result<JsonInt, E> {
        Ok(JsonInt(i128::from(v)))
    }

    fn visit_f64<E: de::Error>(self, _v: f64) -> Result<JsonInt, E> {
        Err(E::custom("expected an integer, found a float"))
    }
}

impl<'de> Deserialize<'de> for JsonInt {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_any(JsonIntVisitor)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixture_value_roundtrip() {
        let v: Vec<FixtureValue> = serde_json::from_str(r#"[null,true,-5,"xé"]"#).unwrap();
        assert_eq!(
            v,
            vec![
                FixtureValue::Null,
                FixtureValue::Bool(true),
                FixtureValue::Int(-5),
                FixtureValue::Str("x\u{e9}".into())
            ]
        );
        assert_eq!(serde_json::to_string(&v).unwrap(), r#"[null,true,-5,"xé"]"#);
    }

    #[test]
    fn floats_and_huge_ints_rejected() {
        assert!(serde_json::from_str::<FixtureValue>("1.5").is_err());
        assert!(serde_json::from_str::<FixtureValue>("18446744073709551615").is_err());
        assert!(serde_json::from_str::<FixtureValue>("[1]").is_err());
        let err = serde_json::from_str::<FixtureValue>("2.0").unwrap_err().to_string();
        assert!(err.contains("floats must be encoded as strings"));
    }

    #[test]
    fn json_int_roundtrip() {
        for s in ["0", "-9223372036854775808", "18446744073709551615", "42"] {
            let v: JsonInt = serde_json::from_str(s).unwrap();
            assert_eq!(serde_json::to_string(&v).unwrap(), s);
        }
        assert!(serde_json::from_str::<JsonInt>("1.0").is_err());
    }
}
