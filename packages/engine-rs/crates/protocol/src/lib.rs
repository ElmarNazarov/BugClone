// SPDX-License-Identifier: Apache-2.0
//! BugClone engine protocol (`bugclone.engine.v1`): serde types that mirror
//! `bugclone_domain.models.engine` and `bugclone_domain.models.dataset` exactly, canonical JSON
//! hashing identical to `bugclone_domain.canonical.content_hash`, typed failures and time budgets.

pub mod canonical;
pub mod checks;
pub mod dataset;
pub mod deadline;
pub mod engine;
pub mod error;
pub mod value;

pub use canonical::{canonical_fixture, canonical_value, content_hash_value, fixture_hash};
pub use dataset::*;
pub use deadline::Deadline;
pub use engine::*;
pub use error::{EngineErrorCode, EngineFailure, EngineResult};
pub use value::{FixtureValue, JsonInt};

/// Engine (binary) version; equals the BugClone tool version.
pub const ENGINE_VERSION: &str = env!("CARGO_PKG_VERSION");

/// Version of the deterministic generator. Same seed + same generator version => same fixture.
pub const GENERATOR_VERSION: &str = "bugclone-synth/1";
