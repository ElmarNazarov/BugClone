// SPDX-License-Identifier: Apache-2.0
//! BugClone constraint engine: schema index, table graph (SCC, load order, cycle handling),
//! typed value semantics, predicate DSL evaluation, fixture validation and row closure.

pub mod closure;
pub mod data;
pub mod eval;
pub mod graph;
pub mod schema;
pub mod testkit;
pub mod validate;
pub mod values;

pub use closure::closure;
pub use data::{load, Dataset, Loaded, RowGraph};
pub use eval::{analyze_scoped, EvalCtx, PredIssue, Tri};
pub use graph::{tarjan_scc, SccAnalysis};
pub use schema::SchemaIndex;
pub use validate::{validate_data, validate_fixture};

use protocol::{Deadline, EngineResult, GraphSccInput, GraphSccResult, GraphValidateInput, GraphValidateResult};

/// `graph.validate`
pub fn graph_validate(inp: &GraphValidateInput, deadline: &Deadline) -> EngineResult<GraphValidateResult> {
    protocol::checks::check_schema(&inp.schema)?;
    let idx = SchemaIndex::new(&inp.schema)?;
    validate_fixture(&idx, &inp.fixture, deadline)
}

/// `graph.scc`
pub fn graph_scc(inp: &GraphSccInput) -> EngineResult<GraphSccResult> {
    protocol::checks::check_schema(&inp.schema)?;
    let idx = SchemaIndex::new(&inp.schema)?;
    Ok(SccAnalysis::new(&idx).to_result(&idx))
}
