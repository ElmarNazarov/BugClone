// SPDX-License-Identifier: Apache-2.0
//! Typed value semantics: exact decimals, ISO-8601 temporals, key normalization and column type
//! checks. Fixture values are `null | bool | int | string`; decimals, dates and times arrive as
//! strings and are interpreted through the column type.

use std::cmp::Ordering;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hash, Hasher};

use protocol::{ColumnKind, ColumnType, FixtureValue};

// ------------------------------------------------------------------------------ decimals

/// Exact decimal `m / 10^s`, always normalized (no trailing zeros when `s > 0`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Dec {
    pub m: i128,
    pub s: u32,
}

const MAX_SCALE: u32 = 38;

fn pow10(e: u32) -> Option<i128> {
    10i128.checked_pow(e)
}

impl Dec {
    pub const ZERO: Dec = Dec { m: 0, s: 0 };
    pub const ONE: Dec = Dec { m: 1, s: 0 };

    pub fn from_i64(v: i64) -> Dec {
        Dec { m: i128::from(v), s: 0 }
    }

    pub fn from_i128(v: i128) -> Dec {
        Dec { m: v, s: 0 }
    }

    fn norm(mut m: i128, mut s: u32) -> Dec {
        if m == 0 {
            return Dec::ZERO;
        }
        while s > 0 && m % 10 == 0 {
            m /= 10;
            s -= 1;
        }
        Dec { m, s }
    }

    /// Parse `[+-]digits[.digits][e[+-]digits]` (also `.5` and `5.`). Returns `None` for text that
    /// is not a finite decimal or does not fit 38 significant digits.
    pub fn parse(text: &str) -> Option<Dec> {
        let t = text.trim();
        let (neg, body) = match t.as_bytes().first()? {
            b'-' => (true, &t[1..]),
            b'+' => (false, &t[1..]),
            _ => (false, t),
        };
        let (mant, exp) = match body.find(['e', 'E']) {
            Some(i) => (&body[..i], Some(&body[i + 1..])),
            None => (body, None),
        };
        let (int_part, frac_part) = match mant.find('.') {
            Some(i) => (&mant[..i], &mant[i + 1..]),
            None => (mant, ""),
        };
        if int_part.is_empty() && frac_part.is_empty() {
            return None;
        }
        if !int_part.bytes().all(|b| b.is_ascii_digit()) || !frac_part.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        let mut m: i128 = 0;
        let mut digits = 0u32;
        for b in int_part.bytes().chain(frac_part.bytes()) {
            m = m.checked_mul(10)?.checked_add(i128::from(b - b'0'))?;
            if m != 0 {
                digits += 1;
            }
            if digits > 38 {
                return None;
            }
        }
        let mut scale = i64::try_from(frac_part.len()).ok()?;
        if let Some(e) = exp {
            let ev: i64 = e.parse().ok()?;
            if ev.abs() > 100 {
                return None;
            }
            scale -= ev;
        }
        if scale < 0 {
            let up = u32::try_from(-scale).ok()?;
            m = m.checked_mul(pow10(up)?)?;
            scale = 0;
        }
        let mut s = u32::try_from(scale).ok()?;
        while s > MAX_SCALE {
            if m % 10 != 0 {
                return None;
            }
            m /= 10;
            s -= 1;
        }
        if neg {
            m = -m;
        }
        Some(Dec::norm(m, s))
    }

    fn split(self, scale: u32) -> (i128, i128) {
        // integer part and fraction padded to `scale` digits (both carry the sign of m)
        let p = pow10(self.s).unwrap_or(i128::MAX);
        let int = self.m / p;
        let frac = self.m % p;
        let pad = pow10(scale - self.s).unwrap_or(1);
        (int, frac.saturating_mul(pad))
    }

    pub fn cmp_dec(&self, other: &Dec) -> Ordering {
        let scale = self.s.max(other.s);
        self.split(scale).cmp(&other.split(scale))
    }

    fn aligned(self, other: Dec) -> Option<(i128, i128, u32)> {
        let s = self.s.max(other.s);
        let a = self.m.checked_mul(pow10(s - self.s)?)?;
        let b = other.m.checked_mul(pow10(s - other.s)?)?;
        Some((a, b, s))
    }

    #[allow(clippy::should_implement_trait)] // checked arithmetic returning Option
    pub fn add(self, other: Dec) -> Option<Dec> {
        let (a, b, s) = self.aligned(other)?;
        Some(Dec::norm(a.checked_add(b)?, s))
    }

    #[allow(clippy::should_implement_trait)] // checked arithmetic returning Option
    pub fn sub(self, other: Dec) -> Option<Dec> {
        let (a, b, s) = self.aligned(other)?;
        Some(Dec::norm(a.checked_sub(b)?, s))
    }

    #[allow(clippy::should_implement_trait)] // checked arithmetic returning Option
    pub fn mul(self, other: Dec) -> Option<Dec> {
        let m = self.m.checked_mul(other.m)?;
        let s = self.s + other.s;
        let d = Dec::norm(m, s);
        if d.s > MAX_SCALE {
            return None;
        }
        Some(d)
    }

    /// Division rounded toward zero to `scale` fraction digits.
    pub fn div(self, other: Dec, scale: u32) -> Option<Dec> {
        if other.m == 0 {
            return None;
        }
        // (a/10^sa) / (b/10^sb) = a*10^(sb+scale-sa) / b / 10^scale
        let shift = i64::from(other.s) + i64::from(scale) - i64::from(self.s);
        let (num, den) = if shift >= 0 {
            (self.m.checked_mul(pow10(u32::try_from(shift).ok()?)?)?, other.m)
        } else {
            (self.m, other.m.checked_mul(pow10(u32::try_from(-shift).ok()?)?)?)
        };
        Some(Dec::norm(num / den, scale))
    }

    pub fn is_integer(&self) -> bool {
        self.s == 0
    }

    pub fn to_i64(&self) -> Option<i64> {
        if self.s == 0 {
            i64::try_from(self.m).ok()
        } else {
            None
        }
    }

    pub fn floor(&self) -> i128 {
        let p = pow10(self.s).unwrap_or(1);
        self.m.div_euclid(p)
    }

    pub fn ceil(&self) -> i128 {
        let f = self.floor();
        if Dec::from_i128(f) == *self {
            f
        } else {
            f + 1
        }
    }

    /// Number of digits before the decimal point (0 for |x| < 1).
    pub fn int_digits(&self) -> u32 {
        let p = pow10(self.s).unwrap_or(1);
        let mut int = (self.m / p).unsigned_abs();
        let mut n = 0;
        while int > 0 {
            n += 1;
            int /= 10;
        }
        n
    }

    /// Plain decimal text without exponent; `min_scale` pads fraction digits (e.g. `numeric(10,2)`).
    pub fn to_text(&self, min_scale: u32) -> String {
        let s = self.s.max(min_scale);
        let m = self.m * pow10(s - self.s).unwrap_or(1);
        let neg = m < 0;
        let digits = m.unsigned_abs().to_string();
        let s = s as usize;
        let mut out = String::new();
        if neg {
            out.push('-');
        }
        if s == 0 {
            out.push_str(&digits);
        } else if digits.len() > s {
            out.push_str(&digits[..digits.len() - s]);
            out.push('.');
            out.push_str(&digits[digits.len() - s..]);
        } else {
            out.push_str("0.");
            out.push_str(&"0".repeat(s - digits.len()));
            out.push_str(&digits);
        }
        out
    }
}

impl std::fmt::Display for Dec {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.to_text(0))
    }
}

// ------------------------------------------------------------------------------ temporals

pub const NANOS_PER_SEC: i128 = 1_000_000_000;
pub const NANOS_PER_DAY: i128 = 86_400 * NANOS_PER_SEC;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Temporal {
    /// Days since 1970-01-01.
    Date(i64),
    /// Nanoseconds since the Unix epoch (UTC; values without offset are taken as UTC).
    Ts(i128),
    /// Nanoseconds since midnight.
    Time(i64),
}

impl Temporal {
    /// Comparable instant: dates promote to midnight timestamps; times stay separate.
    fn instant(self) -> Option<i128> {
        match self {
            Temporal::Date(d) => Some(match d {
                i64::MAX => i128::MAX,
                i64::MIN => i128::MIN,
                d => i128::from(d) * NANOS_PER_DAY,
            }),
            Temporal::Ts(n) => Some(n),
            Temporal::Time(_) => None,
        }
    }

    pub fn cmp_temporal(&self, other: &Temporal) -> Option<Ordering> {
        match (self, other) {
            (Temporal::Time(a), Temporal::Time(b)) => Some(a.cmp(b)),
            _ => Some(self.instant()?.cmp(&other.instant()?)),
        }
    }
}

/// Days since 1970-01-01 for a proleptic Gregorian date (Howard Hinnant's algorithm).
pub fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (i64::from(m) + 9) % 12;
    let doy = (153 * mp + 2) / 5 + i64::from(d) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

pub fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

fn is_leap(y: i64) -> bool {
    (y % 4 == 0 && y % 100 != 0) || y % 400 == 0
}

fn days_in_month(y: i64, m: u32) -> u32 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if is_leap(y) => 29,
        2 => 28,
        _ => 0,
    }
}

fn digits(s: &str) -> Option<u32> {
    if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    s.parse().ok()
}

/// `YYYY-MM-DD` (4+ digit year) or `infinity` / `-infinity`.
pub fn parse_date(s: &str) -> Option<i64> {
    let t = s.trim();
    match t.to_ascii_lowercase().as_str() {
        "infinity" | "+infinity" => return Some(i64::MAX),
        "-infinity" => return Some(i64::MIN),
        _ => {}
    }
    let mut parts = t.splitn(3, '-');
    let ys = parts.next()?;
    let ms = parts.next()?;
    let ds = parts.next()?;
    if ys.len() < 4 || ms.len() != 2 || ds.len() != 2 {
        return None;
    }
    let y = i64::from(digits(ys)?);
    let m = digits(ms)?;
    let d = digits(ds)?;
    if !(1..=12).contains(&m) || d == 0 || d > days_in_month(y, m) {
        return None;
    }
    Some(days_from_civil(y, m, d))
}

/// `HH:MM[:SS[.fraction]]` -> nanoseconds since midnight (24:00:00 allowed).
fn parse_clock(s: &str) -> Option<i128> {
    let mut parts = s.split(':');
    let h = parts.next()?;
    let mi = parts.next()?;
    let sec = parts.next();
    if parts.next().is_some() || h.len() != 2 || mi.len() != 2 {
        return None;
    }
    let h = digits(h)?;
    let mi = digits(mi)?;
    let (sec, nanos) = match sec {
        None => (0, 0),
        Some(sv) => {
            let (whole, frac) = match sv.find('.') {
                Some(i) => (&sv[..i], &sv[i + 1..]),
                None => (sv, ""),
            };
            if whole.len() != 2 || frac.len() > 9 || (sv.contains('.') && frac.is_empty()) {
                return None;
            }
            let w = digits(whole)?;
            let n = if frac.is_empty() { 0 } else { digits(frac)? * 10u32.pow(9 - frac.len() as u32) };
            (w, n)
        }
    };
    if h > 24 || mi > 59 || sec > 60 || (h == 24 && (mi > 0 || sec > 0 || nanos > 0)) {
        return None;
    }
    Some((i128::from(h) * 3600 + i128::from(mi) * 60 + i128::from(sec)) * NANOS_PER_SEC + i128::from(nanos))
}

/// Split a trailing UTC offset (`Z`, `+HH`, `+HH:MM`, `+HHMM`) off a time string.
fn split_offset(s: &str) -> Option<(&str, Option<i128>)> {
    if let Some(rest) = s.strip_suffix(['Z', 'z']) {
        return Some((rest, Some(0)));
    }
    let pos = s.rfind(['+', '-']);
    let Some(i) = pos else { return Some((s, None)) };
    let (clock, off) = (&s[..i], &s[i..]);
    let sign: i128 = if off.starts_with('-') { -1 } else { 1 };
    let o = &off[1..];
    let (oh, om) = match o.len() {
        2 => (digits(o)?, 0),
        4 if !o.contains(':') => (digits(&o[..2])?, digits(&o[2..])?),
        5 if &o[2..3] == ":" => (digits(&o[..2])?, digits(&o[3..])?),
        _ => return None,
    };
    if oh > 15 || om > 59 {
        return None;
    }
    Some((clock, Some(sign * (i128::from(oh) * 3600 + i128::from(om) * 60) * NANOS_PER_SEC)))
}

/// `HH:MM[:SS[.f]]` with an optional offset -> nanoseconds of the (UTC-normalized) day.
pub fn parse_time(s: &str) -> Option<i64> {
    let (clock, off) = split_offset(s.trim())?;
    let n = parse_clock(clock)?;
    let n = match off {
        None => n,
        Some(o) => (n - o).rem_euclid(NANOS_PER_DAY),
    };
    i64::try_from(n).ok()
}

/// `YYYY-MM-DD[(T| )HH:MM[:SS[.f]][offset]]` or `infinity` -> nanoseconds since the epoch.
pub fn parse_timestamp(s: &str) -> Option<i128> {
    let t = s.trim();
    match t.to_ascii_lowercase().as_str() {
        "infinity" | "+infinity" => return Some(i128::MAX),
        "-infinity" => return Some(i128::MIN),
        _ => {}
    }
    let sep = t.find(['T', 't', ' ']);
    let (date, rest) = match sep {
        Some(i) => (&t[..i], Some(&t[i + 1..])),
        None => (t, None),
    };
    let days = parse_date(date)?;
    if days == i64::MAX || days == i64::MIN {
        return None;
    }
    let base = i128::from(days) * NANOS_PER_DAY;
    match rest {
        None => Some(base),
        Some(r) => {
            let (clock, off) = split_offset(r.trim())?;
            let n = parse_clock(clock)?;
            Some(base + n - off.unwrap_or(0))
        }
    }
}

pub fn format_date(days: i64) -> String {
    let (y, m, d) = civil_from_days(days);
    format!("{y:04}-{m:02}-{d:02}")
}

fn format_clock(nanos: i128) -> String {
    let secs = nanos.div_euclid(NANOS_PER_SEC);
    let frac = nanos.rem_euclid(NANOS_PER_SEC);
    let (h, mi, s) = (secs / 3600, (secs / 60) % 60, secs % 60);
    if frac == 0 {
        format!("{h:02}:{mi:02}:{s:02}")
    } else {
        let micros = frac / 1000;
        format!("{h:02}:{mi:02}:{s:02}.{micros:06}")
    }
}

pub fn format_time(nanos: i64) -> String {
    format_clock(i128::from(nanos))
}

/// `YYYY-MM-DDTHH:MM:SS[.ffffff]` plus `+00:00` when `with_offset`.
pub fn format_timestamp(nanos: i128, with_offset: bool) -> String {
    let days = nanos.div_euclid(NANOS_PER_DAY);
    let rem = nanos.rem_euclid(NANOS_PER_DAY);
    let d = format_date(i64::try_from(days).unwrap_or(0));
    let c = format_clock(rem);
    if with_offset {
        format!("{d}T{c}+00:00")
    } else {
        format!("{d}T{c}")
    }
}

// ------------------------------------------------------------------------------ uuid / object id

fn is_hex(s: &str) -> bool {
    s.bytes().all(|b| b.is_ascii_hexdigit())
}

/// Canonical lowercase hyphenated form of a UUID in any PostgreSQL-accepted layout.
pub fn canonical_uuid(s: &str) -> Option<String> {
    let t = s.trim();
    let t = t.strip_prefix('{').and_then(|x| x.strip_suffix('}')).unwrap_or(t);
    let hex: String = t.chars().filter(|c| *c != '-').collect();
    if hex.len() != 32 || !is_hex(&hex) {
        return None;
    }
    if t.contains('-') {
        // only the canonical 8-4-4-4-12 grouping or hyphens every 4 digits are accepted
        let groups: Vec<&str> = t.split('-').collect();
        let canonical = groups.iter().map(|g| g.len()).collect::<Vec<_>>() == vec![8, 4, 4, 4, 12];
        let fours = groups.iter().all(|g| g.len() == 4);
        if !canonical && !fours {
            return None;
        }
    }
    let h = hex.to_ascii_lowercase();
    Some(format!("{}-{}-{}-{}-{}", &h[..8], &h[8..12], &h[12..16], &h[16..20], &h[20..]))
}

// ------------------------------------------------------------------------------ keys

/// Normalized identity of a key cell, interpreted through a column kind, so that `1`, `"1"` and
/// `"1.0"` match on numeric columns and UUID spellings match on uuid columns.
#[derive(Debug, Clone)]
pub enum KeyAtom {
    Null,
    Bool(bool),
    Int(i64),
    Dec(Dec),
    Str(String),
}

impl KeyAtom {
    fn rank(&self) -> u8 {
        match self {
            KeyAtom::Null => 0,
            KeyAtom::Bool(_) => 1,
            KeyAtom::Int(_) | KeyAtom::Dec(_) => 2,
            KeyAtom::Str(_) => 3,
        }
    }

    pub fn is_null(&self) -> bool {
        matches!(self, KeyAtom::Null)
    }
}

impl PartialEq for KeyAtom {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for KeyAtom {}

/// Multiply-rotate hasher (FxHash style) for row keys. Keys come from local fixtures and every
/// request runs under a time budget, so hash-flooding resistance (SipHash) is not worth its cost
/// on million-row indexes.
#[derive(Debug, Default, Clone, Copy)]
pub struct KeyHasher(u64);

const KEY_HASH_SEED: u64 = 0x51_7c_c1_b7_27_22_0a_95;

impl KeyHasher {
    #[inline]
    fn add(&mut self, word: u64) {
        self.0 = (self.0.rotate_left(5) ^ word).wrapping_mul(KEY_HASH_SEED);
    }
}

impl Hasher for KeyHasher {
    #[inline]
    fn write(&mut self, bytes: &[u8]) {
        let mut chunks = bytes.chunks_exact(8);
        for c in &mut chunks {
            self.add(u64::from_le_bytes([c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7]]));
        }
        let rest = chunks.remainder();
        if !rest.is_empty() {
            let mut word = [0u8; 8];
            word[..rest.len()].copy_from_slice(rest);
            self.add(u64::from_le_bytes(word) ^ ((rest.len() as u64) << 56));
        }
    }

    #[inline]
    fn write_u8(&mut self, i: u8) {
        self.add(u64::from(i));
    }

    #[inline]
    fn write_u32(&mut self, i: u32) {
        self.add(u64::from(i));
    }

    #[inline]
    fn write_u64(&mut self, i: u64) {
        self.add(i);
    }

    #[inline]
    fn write_u128(&mut self, i: u128) {
        self.add(i as u64);
        self.add((i >> 64) as u64);
    }

    #[inline]
    fn write_i128(&mut self, i: i128) {
        self.write_u128(i as u128);
    }

    #[inline]
    fn write_usize(&mut self, i: usize) {
        self.add(i as u64);
    }

    #[inline]
    fn finish(&self) -> u64 {
        self.0
    }
}

pub type KeyBuildHasher = BuildHasherDefault<KeyHasher>;

/// Map keyed by normalized row keys.
pub type KeyMap<V> = HashMap<Vec<KeyAtom>, V, KeyBuildHasher>;

/// Empty key map with room for `n` keys.
pub fn key_map<V>(n: usize) -> KeyMap<V> {
    KeyMap::with_capacity_and_hasher(n, KeyBuildHasher::default())
}

impl Hash for KeyAtom {
    fn hash<H: Hasher>(&self, state: &mut H) {
        match self {
            KeyAtom::Null => 0u8.hash(state),
            KeyAtom::Bool(b) => {
                1u8.hash(state);
                b.hash(state);
            }
            KeyAtom::Int(i) => {
                2u8.hash(state);
                Dec::from_i64(*i).hash(state);
            }
            KeyAtom::Dec(d) => {
                2u8.hash(state);
                d.hash(state);
            }
            KeyAtom::Str(s) => {
                3u8.hash(state);
                s.hash(state);
            }
        }
    }
}

impl PartialOrd for KeyAtom {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for KeyAtom {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (KeyAtom::Int(a), KeyAtom::Int(b)) => a.cmp(b),
            (KeyAtom::Int(a), KeyAtom::Dec(b)) => Dec::from_i64(*a).cmp_dec(b),
            (KeyAtom::Dec(a), KeyAtom::Int(b)) => a.cmp_dec(&Dec::from_i64(*b)),
            (KeyAtom::Dec(a), KeyAtom::Dec(b)) => a.cmp_dec(b),
            (KeyAtom::Bool(a), KeyAtom::Bool(b)) => a.cmp(b),
            (KeyAtom::Str(a), KeyAtom::Str(b)) => a.cmp(b),
            _ => self.rank().cmp(&other.rank()),
        }
    }
}

fn parse_plain_int(s: &str) -> Option<i64> {
    let t = s.trim();
    let body = t.strip_prefix(['-', '+']).unwrap_or(t);
    if body.is_empty() || !body.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    t.parse().ok()
}

pub fn key_atom(kind: ColumnKind, v: &FixtureValue) -> KeyAtom {
    match v {
        FixtureValue::Null => KeyAtom::Null,
        FixtureValue::Bool(b) => KeyAtom::Bool(*b),
        FixtureValue::Int(i) => {
            if kind.is_decimal() {
                KeyAtom::Dec(Dec::from_i64(*i))
            } else {
                KeyAtom::Int(*i)
            }
        }
        FixtureValue::Str(s) => {
            if kind.is_integer() {
                match parse_plain_int(s) {
                    Some(i) => KeyAtom::Int(i),
                    None => KeyAtom::Str(s.clone()),
                }
            } else if kind.is_decimal() {
                match Dec::parse(s) {
                    Some(d) => KeyAtom::Dec(d),
                    None => KeyAtom::Str(s.clone()),
                }
            } else if kind == ColumnKind::Uuid {
                KeyAtom::Str(canonical_uuid(s).unwrap_or_else(|| s.clone()))
            } else {
                KeyAtom::Str(s.clone())
            }
        }
    }
}

// ------------------------------------------------------------------------------ type checks

fn special_float(s: &str) -> bool {
    matches!(s.trim().to_ascii_lowercase().as_str(), "nan" | "infinity" | "+infinity" | "-infinity" | "inf" | "+inf" | "-inf")
}

/// Check that a non-null value fits the column type. The error text names the expectation only,
/// never the value.
pub fn check_type(ty: &ColumnType, v: &FixtureValue) -> Result<(), String> {
    use ColumnKind as K;
    let want = |what: &str| Err(format!("expected {what} for {} column, got {}", ty.kind.as_str(), v.type_name()));
    match (ty.kind, v) {
        (_, FixtureValue::Null) => Ok(()),
        (K::Other, _) => Ok(()),
        (K::Smallint, FixtureValue::Int(i)) => {
            if (-32768..=32767).contains(i) {
                Ok(())
            } else {
                Err("integer out of range for smallint".into())
            }
        }
        (K::Integer, FixtureValue::Int(i)) => {
            if i32::try_from(*i).is_ok() {
                Ok(())
            } else {
                Err("integer out of range for integer".into())
            }
        }
        (K::Bigint, FixtureValue::Int(_)) => Ok(()),
        (K::Smallint | K::Integer | K::Bigint, _) => want("a JSON integer"),
        (K::Numeric, FixtureValue::Int(i)) => check_precision(ty, Dec::from_i64(*i)),
        (K::Numeric, FixtureValue::Str(s)) => match Dec::parse(s) {
            Some(d) => check_precision(ty, d),
            None if special_float(s) => Ok(()),
            None => Err("string is not a decimal number".into()),
        },
        (K::Real | K::Double, FixtureValue::Int(_)) => Ok(()),
        (K::Real | K::Double, FixtureValue::Str(s)) => {
            if Dec::parse(s).is_some() || special_float(s) {
                Ok(())
            } else {
                Err("string is not a floating-point number".into())
            }
        }
        (K::Numeric | K::Real | K::Double, _) => want("an integer or a decimal string"),
        (K::Text, FixtureValue::Str(_)) => Ok(()),
        (K::Varchar | K::Char, FixtureValue::Str(s)) => match ty.length {
            Some(n) if s.chars().count() > n as usize => Err(format!("string longer than {n} characters")),
            _ => Ok(()),
        },
        (K::Text | K::Varchar | K::Char, _) => want("a string"),
        (K::Boolean, FixtureValue::Bool(_)) => Ok(()),
        (K::Boolean, _) => want("a boolean"),
        (K::Date, FixtureValue::Str(s)) => {
            if parse_date(s).is_some() {
                Ok(())
            } else {
                Err("string is not an ISO-8601 date".into())
            }
        }
        (K::Time, FixtureValue::Str(s)) => {
            if parse_time(s).is_some() {
                Ok(())
            } else {
                Err("string is not an ISO-8601 time".into())
            }
        }
        (K::Timestamp | K::Timestamptz, FixtureValue::Str(s)) => {
            if parse_timestamp(s).is_some() {
                Ok(())
            } else {
                Err("string is not an ISO-8601 timestamp".into())
            }
        }
        (K::Interval, FixtureValue::Str(s)) => {
            if s.trim().is_empty() {
                Err("empty interval".into())
            } else {
                Ok(())
            }
        }
        (K::Date | K::Time | K::Timestamp | K::Timestamptz | K::Interval, _) => want("an ISO-8601 string"),
        (K::Uuid, FixtureValue::Str(s)) => {
            if canonical_uuid(s).is_some() {
                Ok(())
            } else {
                Err("string is not a UUID".into())
            }
        }
        (K::Uuid, _) => want("a UUID string"),
        (K::Json | K::Jsonb, FixtureValue::Str(s)) => {
            if serde_json::from_str::<serde_json::Value>(s).is_ok() {
                Ok(())
            } else {
                Err("string is not valid JSON text".into())
            }
        }
        (K::Json | K::Jsonb, _) => Ok(()),
        (K::Bytea, FixtureValue::Str(_)) => Ok(()),
        (K::Bytea, _) => want("a string"),
        (K::Enum, FixtureValue::Str(s)) => match &ty.enum_values {
            Some(vals) if !vals.is_empty() && !vals.iter().any(|x| x == s) => Err("value is not a declared enum label".into()),
            _ => Ok(()),
        },
        (K::Enum, _) => want("an enum label string"),
        (K::ObjectId, FixtureValue::Str(s)) => {
            if s.len() == 24 && is_hex(s) {
                Ok(())
            } else {
                Err("string is not a 24-digit hex ObjectId".into())
            }
        }
        (K::ObjectId, _) => want("an ObjectId string"),
    }
}

fn check_precision(ty: &ColumnType, d: Dec) -> Result<(), String> {
    if let Some(p) = ty.precision {
        let scale = ty.scale.unwrap_or(0);
        let int_allowed = p.saturating_sub(scale);
        if d.int_digits() > int_allowed {
            return Err(format!("numeric value exceeds precision {p} scale {scale}"));
        }
    }
    Ok(())
}

// ------------------------------------------------------------------------------ evaluation values

/// A typed value during predicate evaluation.
#[derive(Debug, Clone)]
pub enum Val<'s> {
    Null,
    Bool(bool),
    Num(Dec),
    Str(String),
    Time(Temporal),
    Enum {
        ord: usize,
        labels: &'s [String],
    },
    /// A value the DSL cannot interpret (JSON array/object literal, non-finite float text).
    Opaque,
}

impl<'s> Val<'s> {
    pub fn is_null(&self) -> bool {
        matches!(self, Val::Null)
    }

    /// Text view used by `len` and `regex`.
    pub fn text(&self) -> Option<String> {
        match self {
            Val::Str(s) => Some(s.clone()),
            Val::Enum { ord, labels } => labels.get(*ord).cloned(),
            Val::Num(d) => Some(d.to_text(0)),
            Val::Bool(b) => Some(b.to_string()),
            _ => None,
        }
    }
}

/// Numeric view used by arithmetic: numbers, and strings holding a decimal (SQL coerces
/// `numeric_col + '0.25'` the same way).
pub fn as_num(v: &Val) -> Option<Dec> {
    match v {
        Val::Num(d) => Some(*d),
        Val::Str(s) => Dec::parse(s),
        _ => None,
    }
}

/// Interpret a fixture cell through its column type.
pub fn col_val<'s>(ty: &'s ColumnType, v: &FixtureValue) -> Val<'s> {
    use ColumnKind as K;
    match v {
        FixtureValue::Null => Val::Null,
        FixtureValue::Bool(b) => Val::Bool(*b),
        FixtureValue::Int(i) => Val::Num(Dec::from_i64(*i)),
        FixtureValue::Str(s) => match ty.kind {
            K::Smallint | K::Integer | K::Bigint | K::Numeric | K::Real | K::Double => match Dec::parse(s) {
                Some(d) => Val::Num(d),
                None => Val::Opaque,
            },
            K::Date => match parse_date(s) {
                Some(d) => Val::Time(Temporal::Date(d)),
                None => Val::Str(s.clone()),
            },
            K::Timestamp | K::Timestamptz => match parse_timestamp(s) {
                Some(n) => Val::Time(Temporal::Ts(n)),
                None => Val::Str(s.clone()),
            },
            K::Time => match parse_time(s) {
                Some(n) => Val::Time(Temporal::Time(n)),
                None => Val::Str(s.clone()),
            },
            K::Enum => match &ty.enum_values {
                Some(labels) => match labels.iter().position(|l| l == s) {
                    Some(ord) => Val::Enum { ord, labels: labels.as_slice() },
                    None => Val::Str(s.clone()),
                },
                None => Val::Str(s.clone()),
            },
            K::Uuid => Val::Str(canonical_uuid(s).unwrap_or_else(|| s.clone())),
            _ => Val::Str(s.clone()),
        },
    }
}

/// Interpret a JSON literal from the predicate DSL.
pub fn lit_val<'s>(v: &serde_json::Value) -> Val<'s> {
    match v {
        serde_json::Value::Null => Val::Null,
        serde_json::Value::Bool(b) => Val::Bool(*b),
        serde_json::Value::Number(n) => match Dec::parse(&n.to_string()) {
            Some(d) => Val::Num(d),
            None => Val::Opaque,
        },
        serde_json::Value::String(s) => Val::Str(s.clone()),
        _ => Val::Opaque,
    }
}

fn coerce_str_to<'s>(s: &str, like: &Val<'s>) -> Option<Val<'s>> {
    match like {
        Val::Num(_) => Dec::parse(s).map(Val::Num),
        Val::Time(Temporal::Date(_)) | Val::Time(Temporal::Ts(_)) => parse_timestamp(s).map(|n| Val::Time(Temporal::Ts(n))),
        Val::Time(Temporal::Time(_)) => parse_time(s).map(|n| Val::Time(Temporal::Time(n))),
        Val::Enum { labels, .. } => labels.iter().position(|l| l == s).map(|ord| Val::Enum { ord, labels }),
        Val::Bool(_) => match s.trim().to_ascii_lowercase().as_str() {
            "true" | "t" | "yes" | "on" | "1" => Some(Val::Bool(true)),
            "false" | "f" | "no" | "off" | "0" => Some(Val::Bool(false)),
            _ => None,
        },
        _ => None,
    }
}

/// SQL-style comparison; `None` when either side is NULL or the types are incomparable.
pub fn compare(a: &Val, b: &Val) -> Option<Ordering> {
    match (a, b) {
        (Val::Null, _) | (_, Val::Null) | (Val::Opaque, _) | (_, Val::Opaque) => None,
        (Val::Num(x), Val::Num(y)) => Some(x.cmp_dec(y)),
        (Val::Bool(x), Val::Bool(y)) => Some(x.cmp(y)),
        (Val::Str(x), Val::Str(y)) => Some(x.as_str().cmp(y.as_str())),
        (Val::Time(x), Val::Time(y)) => x.cmp_temporal(y),
        (Val::Enum { ord: x, labels: lx }, Val::Enum { ord: y, labels: ly }) => {
            if lx == ly {
                Some(x.cmp(y))
            } else {
                Some(lx[*x].cmp(&ly[*y]))
            }
        }
        (Val::Str(s), other) => compare(&coerce_str_to(s, other)?, other),
        (other, Val::Str(s)) => compare(other, &coerce_str_to(s, other)?),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decimal_parse_and_compare() {
        let d = |s: &str| Dec::parse(s).unwrap();
        assert_eq!(d("1.50"), d("1.5"));
        assert_eq!(d("-0.0"), Dec::ZERO);
        assert_eq!(d("1e3"), Dec::from_i64(1000));
        assert_eq!(d(".5").to_text(0), "0.5");
        assert_eq!(d("12.3").to_text(2), "12.30");
        assert_eq!(d("-0.05").to_text(0), "-0.05");
        assert!(Dec::parse("abc").is_none());
        assert!(Dec::parse("1.2.3").is_none());
        assert!(Dec::parse("").is_none());
        assert_eq!(d("-1.5").cmp_dec(&d("-1.2")), Ordering::Less);
        assert_eq!(d("-1.5").cmp_dec(&d("-2")), Ordering::Greater);
        assert_eq!(d("0.1").add(d("0.2")).unwrap(), d("0.3"));
        assert_eq!(d("2.5").mul(d("4")).unwrap(), Dec::from_i64(10));
        assert_eq!(d("2.5").floor(), 2);
        assert_eq!(d("-2.5").floor(), -3);
        assert_eq!(d("-2.5").ceil(), -2);
        assert_eq!(d("10").div(d("4"), 2).unwrap(), d("2.5"));
        assert_eq!(d("123.45").int_digits(), 3);
    }

    #[test]
    fn temporal_parsing() {
        assert_eq!(parse_date("1970-01-01"), Some(0));
        assert_eq!(parse_date("2000-02-29"), Some(11_016));
        assert!(parse_date("2001-02-29").is_none());
        assert!(parse_date("2001-13-01").is_none());
        assert_eq!(format_date(parse_date("2024-12-31").unwrap()), "2024-12-31");
        let a = parse_timestamp("2024-01-01T10:00:00+02:00").unwrap();
        let b = parse_timestamp("2024-01-01 08:00:00Z").unwrap();
        assert_eq!(a, b);
        assert_eq!(parse_timestamp("2024-01-01").unwrap(), i128::from(parse_date("2024-01-01").unwrap()) * NANOS_PER_DAY);
        assert!(parse_timestamp("2024-01-01T25:00").is_none());
        assert_eq!(parse_time("01:02:03.5"), Some(3_723_500_000_000));
        assert_eq!(format_timestamp(b, true), "2024-01-01T08:00:00+00:00");
        assert_eq!(civil_from_days(days_from_civil(1600, 2, 29)), (1600, 2, 29));
    }

    #[test]
    fn keys_normalize_across_spellings() {
        use ColumnKind as K;
        assert_eq!(key_atom(K::Numeric, &FixtureValue::Int(1)), key_atom(K::Numeric, &FixtureValue::Str("1.0".into())));
        assert_eq!(key_atom(K::Integer, &FixtureValue::Int(7)), key_atom(K::Integer, &FixtureValue::Str("7".into())));
        assert_eq!(
            key_atom(K::Uuid, &FixtureValue::Str("{A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11}".into())),
            key_atom(K::Uuid, &FixtureValue::Str("a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11".into()))
        );
        assert_ne!(key_atom(K::Text, &FixtureValue::Int(1)), key_atom(K::Text, &FixtureValue::Str("1".into())));
    }

    #[test]
    fn type_checks() {
        let ty = |k| ColumnType::of(k);
        assert!(check_type(&ty(ColumnKind::Smallint), &FixtureValue::Int(40_000)).is_err());
        assert!(check_type(&ty(ColumnKind::Integer), &FixtureValue::Str("1".into())).is_err());
        let mut num = ty(ColumnKind::Numeric);
        num.precision = Some(5);
        num.scale = Some(2);
        assert!(check_type(&num, &FixtureValue::Str("999.99".into())).is_ok());
        assert!(check_type(&num, &FixtureValue::Str("1000.00".into())).is_err());
        let mut vc = ty(ColumnKind::Varchar);
        vc.length = Some(3);
        assert!(check_type(&vc, &FixtureValue::Str("äöü".into())).is_ok());
        assert!(check_type(&vc, &FixtureValue::Str("abcd".into())).is_err());
        assert!(check_type(&ty(ColumnKind::Jsonb), &FixtureValue::Str("{\"a\":1}".into())).is_ok());
        assert!(check_type(&ty(ColumnKind::Jsonb), &FixtureValue::Str("{".into())).is_err());
        let err = check_type(&ty(ColumnKind::Boolean), &FixtureValue::Str("secret-value".into())).unwrap_err();
        assert!(!err.contains("secret"));
    }

    #[test]
    fn comparisons_coerce() {
        let num = Val::Num(Dec::from_i64(5));
        assert_eq!(compare(&num, &Val::Str("5.0".into())), Some(Ordering::Equal));
        assert_eq!(compare(&Val::Null, &num), None);
        let labels = vec!["new".to_string(), "paid".to_string(), "shipped".to_string()];
        let e = Val::Enum { ord: 1, labels: &labels };
        assert_eq!(compare(&e, &Val::Str("shipped".into())), Some(Ordering::Less));
        let date = Val::Time(Temporal::Date(parse_date("2024-01-02").unwrap()));
        assert_eq!(compare(&date, &Val::Str("2024-01-01T23:00:00".into())), Some(Ordering::Greater));
    }
}
