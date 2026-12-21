// SPDX-License-Identifier: Apache-2.0
//! `candidate.score`: deterministic ranking of evaluated candidates (FR-31).
//!
//! Order: matched first, then constraints_ok, then safety_ok, then fewer rows, fewer bytes and
//! finally the hash (total order). Repeated hashes are merged with logical AND (a candidate is
//! only as good as its worst evaluation); repeated hashes with different sizes are rejected.
//! `best` is the first candidate that matched, satisfied constraints and passed safety.

use std::collections::BTreeMap;

use protocol::{CandidateScoreInput, CandidateScoreResult, EngineFailure, EngineResult, ScoreItem};

pub fn score(inp: &CandidateScoreInput) -> EngineResult<CandidateScoreResult> {
    let mut merged: BTreeMap<&str, ScoreItem> = BTreeMap::new();
    for item in &inp.candidates {
        match merged.get_mut(item.candidate_hash.as_str()) {
            Some(prev) => {
                if prev.rows != item.rows || prev.bytes != item.bytes {
                    return Err(EngineFailure::invalid("candidate listed twice with different rows or bytes")
                        .detail("candidate_hash", item.candidate_hash.clone()));
                }
                prev.matched &= item.matched;
                prev.constraints_ok &= item.constraints_ok;
                prev.safety_ok &= item.safety_ok;
            }
            None => {
                merged.insert(item.candidate_hash.as_str(), item.clone());
            }
        }
    }
    let mut items: Vec<ScoreItem> = merged.into_values().collect();
    items.sort_by(|a, b| {
        (!a.matched, !a.constraints_ok, !a.safety_ok, a.rows, a.bytes, &a.candidate_hash).cmp(&(
            !b.matched,
            !b.constraints_ok,
            !b.safety_ok,
            b.rows,
            b.bytes,
            &b.candidate_hash,
        ))
    });
    let best = items.iter().find(|i| i.matched && i.constraints_ok && i.safety_ok).map(|i| i.candidate_hash.clone());
    Ok(CandidateScoreResult { ranking: items.into_iter().map(|i| i.candidate_hash).collect(), best })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn item(h: &str, m: bool, c: bool, s: bool, rows: u64, bytes: u64) -> ScoreItem {
        ScoreItem { candidate_hash: h.into(), matched: m, constraints_ok: c, safety_ok: s, rows, bytes }
    }

    #[test]
    fn ranks_and_picks_best() {
        let r = score(&CandidateScoreInput {
            candidates: vec![
                item("sha256:c", true, true, true, 9, 90),
                item("sha256:a", false, true, true, 1, 10),
                item("sha256:b", true, true, true, 3, 50),
                item("sha256:d", true, false, true, 1, 5),
                item("sha256:e", true, true, true, 3, 40),
            ],
        })
        .unwrap();
        assert_eq!(r.ranking, vec!["sha256:e", "sha256:b", "sha256:c", "sha256:d", "sha256:a"]);
        assert_eq!(r.best.as_deref(), Some("sha256:e"));
    }

    #[test]
    fn duplicates_merge_pessimistically() {
        let r = score(&CandidateScoreInput {
            candidates: vec![item("sha256:a", true, true, true, 1, 1), item("sha256:a", false, true, true, 1, 1)],
        })
        .unwrap();
        assert_eq!(r.ranking, vec!["sha256:a"]);
        assert_eq!(r.best, None);
        let bad = score(&CandidateScoreInput {
            candidates: vec![item("sha256:a", true, true, true, 1, 1), item("sha256:a", true, true, true, 2, 1)],
        });
        assert!(bad.is_err());
    }

    #[test]
    fn empty_input() {
        let r = score(&CandidateScoreInput { candidates: vec![] }).unwrap();
        assert!(r.ranking.is_empty());
        assert!(r.best.is_none());
    }
}
