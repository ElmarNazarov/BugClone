// SPDX-License-Identifier: Apache-2.0
//! Typed engine failures (`EngineErrorCode`, §15.2).
//!
//! Messages and details must never contain raw dataset values, secrets or uploaded content: they
//! name tables, columns, constraints, operations and counts only.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

/// Mirrors `bugclone_domain.enums.EngineErrorCode`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum EngineErrorCode {
    SchemaMismatch,
    UnsupportedConstraint,
    Budget,
    InvalidInput,
    EngineError,
}

impl EngineErrorCode {
    pub fn as_str(self) -> &'static str {
        match self {
            EngineErrorCode::SchemaMismatch => "SCHEMA_MISMATCH",
            EngineErrorCode::UnsupportedConstraint => "UNSUPPORTED_CONSTRAINT",
            EngineErrorCode::Budget => "BUDGET",
            EngineErrorCode::InvalidInput => "INVALID_INPUT",
            EngineErrorCode::EngineError => "ENGINE_ERROR",
        }
    }
}

/// A typed failure of one engine operation. Converted into an `EngineError` response.
#[derive(Debug, Clone, PartialEq, thiserror::Error)]
#[error("{}: {message}", code.as_str())]
pub struct EngineFailure {
    pub code: EngineErrorCode,
    pub message: String,
    pub details: Map<String, Value>,
}

impl EngineFailure {
    pub fn new(code: EngineErrorCode, message: impl Into<String>) -> Self {
        EngineFailure { code, message: message.into(), details: Map::new() }
    }

    pub fn invalid(message: impl Into<String>) -> Self {
        Self::new(EngineErrorCode::InvalidInput, message)
    }

    pub fn schema(message: impl Into<String>) -> Self {
        Self::new(EngineErrorCode::SchemaMismatch, message)
    }

    pub fn unsupported(message: impl Into<String>) -> Self {
        Self::new(EngineErrorCode::UnsupportedConstraint, message)
    }

    pub fn budget(message: impl Into<String>) -> Self {
        Self::new(EngineErrorCode::Budget, message)
    }

    pub fn internal(message: impl Into<String>) -> Self {
        Self::new(EngineErrorCode::EngineError, message)
    }

    /// Attach a structured detail (identifiers and counts only, never dataset values).
    pub fn detail(mut self, key: &str, value: impl Into<Value>) -> Self {
        self.details.insert(key.to_string(), value.into());
        self
    }
}

pub type EngineResult<T> = Result<T, EngineFailure>;
