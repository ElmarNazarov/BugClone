// SPDX-License-Identifier: Apache-2.0
//! Canonical JSON and `sha256:` content hashes, byte-for-byte equal to
//! `bugclone_domain.canonical.content_hash` (Python `json.dumps(sort_keys=True,
//! separators=(",", ":"), ensure_ascii=False, allow_nan=False)` over UTF-8).
//!
//! Python sorts object keys by code point; UTF-8 byte order is identical, so ordered maps keyed by
//! `String` produce the same key order. Python escapes `"`, `\`, `\n`, `\r`, `\t`, `\b`, `\f` with
//! short escapes and every other control character below U+0020 as `\u00XX` (lowercase hex);
//! everything else (including U+007F and U+2028) is emitted verbatim.

use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::dataset::{Fixture, FIXTURE_SCHEMA};
use crate::value::FixtureValue;

/// Byte sink used by the canonical writer (a buffer, a hasher, or both).
pub trait Sink {
    fn put(&mut self, bytes: &[u8]);
}

impl Sink for Vec<u8> {
    fn put(&mut self, bytes: &[u8]) {
        self.extend_from_slice(bytes);
    }
}

/// Streams bytes into SHA-256 while counting them.
#[derive(Default)]
pub struct HashSink {
    hasher: Sha256,
    len: u64,
}

impl HashSink {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn finish(self) -> (String, u64) {
        let digest = self.hasher.finalize();
        (format!("sha256:{}", hex(&digest)), self.len)
    }
}

impl Sink for HashSink {
    fn put(&mut self, bytes: &[u8]) {
        self.hasher.update(bytes);
        self.len += bytes.len() as u64;
    }
}

const HEX: &[u8; 16] = b"0123456789abcdef";

pub fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

pub fn sha256_hex(data: &[u8]) -> String {
    hex(&Sha256::digest(data))
}

/// Write a JSON string literal with Python `ensure_ascii=False` escaping.
pub fn write_str<S: Sink>(s: &str, out: &mut S) {
    out.put(b"\"");
    let bytes = s.as_bytes();
    let mut start = 0;
    for (i, &b) in bytes.iter().enumerate() {
        let esc: Option<&[u8]> = match b {
            b'"' => Some(b"\\\""),
            b'\\' => Some(b"\\\\"),
            b'\n' => Some(b"\\n"),
            b'\r' => Some(b"\\r"),
            b'\t' => Some(b"\\t"),
            0x08 => Some(b"\\b"),
            0x0c => Some(b"\\f"),
            _ => None,
        };
        if let Some(e) = esc {
            out.put(&bytes[start..i]);
            out.put(e);
            start = i + 1;
        } else if b < 0x20 {
            out.put(&bytes[start..i]);
            let u = [b'\\', b'u', b'0', b'0', HEX[(b >> 4) as usize], HEX[(b & 0x0f) as usize]];
            out.put(&u);
            start = i + 1;
        }
    }
    out.put(&bytes[start..]);
    out.put(b"\"");
}

fn write_i64<S: Sink>(v: i64, out: &mut S) {
    out.put(v.to_string().as_bytes());
}

pub fn write_fixture_value<S: Sink>(v: &FixtureValue, out: &mut S) {
    match v {
        FixtureValue::Null => out.put(b"null"),
        FixtureValue::Bool(true) => out.put(b"true"),
        FixtureValue::Bool(false) => out.put(b"false"),
        FixtureValue::Int(i) => write_i64(*i, out),
        FixtureValue::Str(s) => write_str(s, out),
    }
}

/// Canonical JSON for an arbitrary `serde_json::Value`. Floats are written in Python `repr`
/// style only for values that serde_json renders identically; non-finite numbers cannot occur.
pub fn write_value<S: Sink>(v: &Value, out: &mut S) {
    match v {
        Value::Null => out.put(b"null"),
        Value::Bool(true) => out.put(b"true"),
        Value::Bool(false) => out.put(b"false"),
        Value::Number(n) => out.put(n.to_string().as_bytes()),
        Value::String(s) => write_str(s, out),
        Value::Array(items) => {
            out.put(b"[");
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.put(b",");
                }
                write_value(item, out);
            }
            out.put(b"]");
        }
        Value::Object(map) => {
            // serde_json::Map is a BTreeMap (no `preserve_order`), already sorted by key bytes;
            // sort explicitly anyway so the output never depends on that feature flag.
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            out.put(b"{");
            for (i, k) in keys.iter().enumerate() {
                if i > 0 {
                    out.put(b",");
                }
                write_str(k, out);
                out.put(b":");
                write_value(&map[*k], out);
            }
            out.put(b"}");
        }
    }
}

/// Canonical JSON of a `Fixture` as Python dumps it:
/// `{"schema_version":"bugclone.fixture.v1","tables":{<table>:[{<col>:<value>,...}]}}`.
pub fn write_fixture<S: Sink>(f: &Fixture, out: &mut S) {
    out.put(b"{\"schema_version\":");
    write_str(FIXTURE_SCHEMA, out);
    out.put(b",\"tables\":{");
    for (ti, (table, rows)) in f.tables.iter().enumerate() {
        if ti > 0 {
            out.put(b",");
        }
        write_str(table, out);
        out.put(b":[");
        for (ri, row) in rows.iter().enumerate() {
            if ri > 0 {
                out.put(b",");
            }
            out.put(b"{");
            for (ci, (col, val)) in row.iter().enumerate() {
                if ci > 0 {
                    out.put(b",");
                }
                write_str(col, out);
                out.put(b":");
                write_fixture_value(val, out);
            }
            out.put(b"}");
        }
        out.put(b"]");
    }
    out.put(b"}}");
}

pub fn canonical_value(v: &Value) -> String {
    let mut buf = Vec::new();
    write_value(v, &mut buf);
    String::from_utf8(buf).expect("canonical JSON is UTF-8")
}

pub fn canonical_fixture(f: &Fixture) -> String {
    let mut buf = Vec::new();
    write_fixture(f, &mut buf);
    String::from_utf8(buf).expect("canonical JSON is UTF-8")
}

/// `sha256:<hex>` over the canonical JSON of `v`.
pub fn content_hash_value(v: &Value) -> String {
    let mut sink = HashSink::new();
    write_value(v, &mut sink);
    sink.finish().0
}

/// `(sha256:<hex>, canonical byte length)` of a fixture. The candidate hash of every engine
/// output is this value; `bytes` in results is the canonical byte length.
pub fn fixture_hash(f: &Fixture) -> (String, u64) {
    let mut sink = HashSink::new();
    write_fixture(f, &mut sink);
    sink.finish()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    #[test]
    fn python_escaping() {
        let mut buf = Vec::new();
        write_str("a\"b\\c\nd\re\tf\u{8}g\u{c}h\u{1}i\u{1f}j\u{7f}k\u{2028}é😀", &mut buf);
        let s = String::from_utf8(buf).unwrap();
        assert_eq!(s, "\"a\\\"b\\\\c\\nd\\re\\tf\\bg\\fh\\u0001i\\u001fj\u{7f}k\u{2028}é😀\"");
    }

    #[test]
    fn empty_fixture_hash_matches_python() {
        // python: content_hash(Fixture()) ==
        //   "sha256:" + sha256(b'{"schema_version":"bugclone.fixture.v1","tables":{}}')
        let f = Fixture::default();
        assert_eq!(canonical_fixture(&f), r#"{"schema_version":"bugclone.fixture.v1","tables":{}}"#);
        let (h, n) = fixture_hash(&f);
        assert_eq!(n, 52);
        assert_eq!(h, format!("sha256:{}", sha256_hex(canonical_fixture(&f).as_bytes())));
    }

    #[test]
    fn fixture_and_value_paths_agree() {
        let mut tables = BTreeMap::new();
        let mut row = BTreeMap::new();
        row.insert("z".to_string(), FixtureValue::Int(-3));
        row.insert("a".to_string(), FixtureValue::Str("x\ny".into()));
        row.insert("m".to_string(), FixtureValue::Null);
        tables.insert("public.b".to_string(), vec![row.clone(), BTreeMap::new()]);
        tables.insert("public.a".to_string(), vec![row]);
        let f = Fixture { tables, ..Default::default() };
        let v = serde_json::to_value(&f).unwrap();
        assert_eq!(canonical_fixture(&f), canonical_value(&v));
        assert_eq!(fixture_hash(&f).0, content_hash_value(&v));
    }
}
