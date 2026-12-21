// SPDX-License-Identifier: Apache-2.0
//! Construct strings that match a regular expression by walking its high-level IR
//! (`regex-syntax`). Variants pick different alternation branches, repetition counts and class
//! members so the solver has several deterministic candidates.

use regex_syntax::hir::{Class, Hir, HirKind};

/// Preferred characters when a class allows them (readable output).
const PREFERRED: &[char] = &['a', 'b', 'x', 'A', 'Z', '0', '1', '9', '_', '-', '.', ' ', '@'];

fn pick_char(class: &Class, variant: u32) -> Option<char> {
    match class {
        Class::Unicode(u) => {
            let contains = |c: char| u.ranges().iter().any(|r| r.start() <= c && c <= r.end());
            let n = PREFERRED.len();
            for i in 0..n {
                let c = PREFERRED[(i + variant as usize) % n];
                if contains(c) {
                    return Some(c);
                }
            }
            u.ranges().iter().find_map(|r| {
                let start = r.start().max(' ');
                if start <= r.end() {
                    Some(start)
                } else {
                    None
                }
            })
        }
        Class::Bytes(b) => {
            let contains = |c: u8| b.ranges().iter().any(|r| r.start() <= c && c <= r.end());
            let n = PREFERRED.len();
            for i in 0..n {
                let c = PREFERRED[(i + variant as usize) % n];
                if contains(c as u8) {
                    return Some(c);
                }
            }
            b.ranges().iter().find_map(|r| {
                let start = r.start().max(b' ');
                if start <= r.end() && start.is_ascii() {
                    Some(start as char)
                } else {
                    None
                }
            })
        }
    }
}

fn walk(h: &Hir, variant: u32, out: &mut String, budget: &mut usize) -> Option<()> {
    if *budget == 0 {
        return None;
    }
    *budget -= 1;
    match h.kind() {
        HirKind::Empty | HirKind::Look(_) => Some(()),
        HirKind::Literal(lit) => {
            out.push_str(std::str::from_utf8(&lit.0).ok()?);
            Some(())
        }
        HirKind::Class(c) => {
            out.push(pick_char(c, variant)?);
            Some(())
        }
        HirKind::Repetition(rep) => {
            let extra = if variant % 2 == 1 { 1 } else { 0 };
            let count = match rep.max {
                Some(max) => (rep.min + extra).min(max),
                None => rep.min + extra,
            };
            for i in 0..count {
                walk(&rep.sub, variant.wrapping_add(i), out, budget)?;
            }
            Some(())
        }
        HirKind::Capture(cap) => walk(&cap.sub, variant, out, budget),
        HirKind::Concat(items) => {
            for item in items {
                walk(item, variant, out, budget)?;
            }
            Some(())
        }
        HirKind::Alternation(alts) => {
            let n = alts.len().max(1);
            walk(&alts[(variant as usize / 2) % n], variant, out, budget)
        }
    }
}

/// Up to `count` distinct strings matching `pattern` (as a whole) with at most `max_len`
/// characters. Patterns that do not parse produce nothing.
pub fn samples(pattern: &str, count: u32, max_len: usize) -> Vec<String> {
    let Ok(hir) = regex_syntax::ParserBuilder::new().nest_limit(64).build().parse(pattern) else {
        return Vec::new();
    };
    let mut out: Vec<String> = Vec::new();
    for v in 0..count.saturating_mul(2) {
        let mut s = String::new();
        let mut budget = 100_000usize;
        if walk(&hir, v, &mut s, &mut budget).is_some() && s.chars().count() <= max_len && !out.contains(&s) {
            out.push(s);
            if out.len() as u32 >= count {
                break;
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use regex::Regex;

    #[test]
    fn samples_match() {
        for p in [
            r"^[A-Z]{3}-\d{4}$",
            r"^(foo|bar)+baz?$",
            r"[^,]+@example\.(com|org)",
            r"^\w+\s\w+$",
            r"^$",
            r"colou?r",
            r"^[0-9a-f]{8}-[0-9a-f]{4}$",
        ] {
            let re = Regex::new(p).unwrap();
            let s = samples(p, 4, 256);
            assert!(!s.is_empty(), "{p}");
            for x in s {
                assert!(re.is_match(&x), "{p} -> {x}");
            }
        }
    }

    #[test]
    fn respects_max_len() {
        assert!(samples(r"^a{10}$", 3, 5).is_empty());
    }
}
