// SPDX-License-Identifier: Apache-2.0
//! Per-request time budget. Long loops call [`Deadline::tick`] and stop with a typed `BUDGET`
//! failure instead of running unbounded.

use std::cell::Cell;
use std::time::{Duration, Instant};

use crate::error::{EngineFailure, EngineResult};

#[derive(Debug)]
pub struct Deadline {
    start: Instant,
    limit: Option<Duration>,
    ticks: Cell<u32>,
}

impl Deadline {
    pub fn new(limit: Option<Duration>) -> Self {
        Deadline { start: Instant::now(), limit, ticks: Cell::new(0) }
    }

    pub fn unlimited() -> Self {
        Self::new(None)
    }

    pub fn from_millis(ms: u64) -> Self {
        if ms == 0 {
            Self::unlimited()
        } else {
            Self::new(Some(Duration::from_millis(ms)))
        }
    }

    /// Cheap check meant for hot loops: consults the clock every 1024 calls.
    #[inline]
    pub fn tick(&self) -> EngineResult<()> {
        let t = self.ticks.get().wrapping_add(1);
        self.ticks.set(t);
        if t & 0x3ff == 0 {
            self.check()
        } else {
            Ok(())
        }
    }

    /// Consult the clock now.
    pub fn check(&self) -> EngineResult<()> {
        if let Some(limit) = self.limit {
            if self.start.elapsed() > limit {
                let ms = u64::try_from(limit.as_millis()).unwrap_or(u64::MAX);
                return Err(EngineFailure::budget(format!("time budget of {ms} ms exceeded")).detail("time_budget_ms", ms));
            }
        }
        Ok(())
    }

    pub fn elapsed(&self) -> Duration {
        self.start.elapsed()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::EngineErrorCode;

    #[test]
    fn unlimited_never_expires() {
        let d = Deadline::unlimited();
        for _ in 0..5000 {
            d.tick().unwrap();
        }
        d.check().unwrap();
    }

    #[test]
    fn zero_limit_expires_immediately() {
        let d = Deadline::new(Some(Duration::from_nanos(1)));
        std::thread::sleep(Duration::from_millis(2));
        let err = d.check().unwrap_err();
        assert_eq!(err.code, EngineErrorCode::Budget);
    }
}
