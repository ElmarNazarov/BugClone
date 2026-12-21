// SPDX-License-Identifier: Apache-2.0
//! Resumable ddmin (Zeller & Hildebrandt) over an ordered list of abstract units.
//!
//! The configuration is the list of units still present. Each step tests either a *subset*
//! (keep one chunk) or a *complement* (remove one chunk). The caller materializes the test into
//! a candidate, asks the oracle and reports back. When the granularity reaches single units and
//! every complement was rejected, the configuration is 1-minimal with respect to single-unit
//! removals.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Stage {
    Subsets,
    Complements,
    Finished,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Ddmin {
    pub units: Vec<u32>,
    pub n: u32,
    pub stage: Stage,
    pub idx: u32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Test {
    /// Keep only these units.
    Subset { units: Vec<u32> },
    /// Remove these units.
    Complement { units: Vec<u32> },
}

impl Ddmin {
    /// Start with granularity 1: the first effective test removes every unit at once.
    pub fn new(units: Vec<u32>) -> Self {
        let stage = if units.is_empty() { Stage::Finished } else { Stage::Subsets };
        Ddmin { n: 1, stage, idx: 0, units }
    }

    pub fn finished(&self) -> bool {
        self.stage == Stage::Finished
    }

    fn chunk(&self, i: u32) -> &[u32] {
        let len = self.units.len();
        let n = self.n as usize;
        let i = i as usize;
        let (a, b) = (i * len / n, (i + 1) * len / n);
        &self.units[a..b]
    }

    /// The next test, or `None` when finished.
    pub fn current(&self) -> Option<Test> {
        match self.stage {
            Stage::Finished => None,
            Stage::Subsets => Some(Test::Subset { units: self.chunk(self.idx).to_vec() }),
            Stage::Complements => Some(Test::Complement { units: self.chunk(self.idx).to_vec() }),
        }
    }

    /// The current test did not reproduce the failure (or was invalid / a no-op).
    pub fn reject(&mut self) {
        if self.stage == Stage::Finished {
            return;
        }
        self.idx += 1;
        if self.idx < self.n {
            return;
        }
        self.idx = 0;
        match self.stage {
            Stage::Subsets => self.stage = Stage::Complements,
            Stage::Complements => {
                let len = self.units.len() as u32;
                if self.n < len {
                    self.n = (self.n * 2).min(len);
                    self.stage = Stage::Subsets;
                } else {
                    self.stage = Stage::Finished;
                }
            }
            Stage::Finished => {}
        }
    }

    /// The current test reproduced the failure; `remaining` is the new configuration (in the
    /// existing unit order).
    pub fn accept(&mut self, remaining: Vec<u32>, was_subset: bool) {
        let len = remaining.len() as u32;
        self.units = remaining;
        self.idx = 0;
        if len == 0 {
            self.stage = Stage::Finished;
            return;
        }
        let n = if was_subset { 2 } else { self.n.saturating_sub(1).max(2) };
        self.n = n.min(len);
        self.stage = Stage::Subsets;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    /// Drive ddmin with a plain set oracle (no closure).
    fn run(units: Vec<u32>, oracle: impl Fn(&BTreeSet<u32>) -> bool) -> (Vec<u32>, usize) {
        let mut dd = Ddmin::new(units);
        let mut tests = 0;
        while let Some(t) = dd.current() {
            let cur: BTreeSet<u32> = dd.units.iter().copied().collect();
            let (cand, subset) = match &t {
                Test::Subset { units } => (units.iter().copied().collect::<BTreeSet<_>>(), true),
                Test::Complement { units } => (cur.difference(&units.iter().copied().collect()).copied().collect(), false),
            };
            if cand == cur {
                dd.reject();
                continue;
            }
            tests += 1;
            if oracle(&cand) {
                let keep: Vec<u32> = dd.units.iter().copied().filter(|u| cand.contains(u)).collect();
                dd.accept(keep, subset);
            } else {
                dd.reject();
            }
        }
        (dd.units, tests)
    }

    #[test]
    fn finds_single_culprit() {
        let (res, _) = run((0..64).collect(), |s| s.contains(&37));
        assert_eq!(res, vec![37]);
    }

    #[test]
    fn finds_pair_and_is_one_minimal() {
        let (res, _) = run((0..40).collect(), |s| s.contains(&3) && s.contains(&29));
        assert_eq!(res, vec![3, 29]);
    }

    #[test]
    fn empty_config_wins_immediately() {
        let (res, tests) = run((0..10).collect(), |_| true);
        assert!(res.is_empty());
        assert_eq!(tests, 1);
    }

    #[test]
    fn nothing_removable() {
        let all: BTreeSet<u32> = (0..6).collect();
        let (res, _) = run((0..6).collect(), move |s| *s == all);
        assert_eq!(res, (0..6).collect::<Vec<_>>());
    }
}
