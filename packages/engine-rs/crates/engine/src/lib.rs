// SPDX-License-Identifier: Apache-2.0
//! Request handling for the `bugclone-engine` binary (§15.2 JSONL protocol).
//!
//! Every request line produces exactly one response line with the same `request_id`. Failures are
//! typed `EngineError`s; bad input never panics the process: each request runs on a worker thread
//! with a large stack, and a panic becomes `ENGINE_ERROR` without its payload. Error messages are
//! sanitized so they never echo input values.

use std::io::{self, BufRead, Read, Write};
use std::thread;

use protocol::{
    CandidateGenerateInput, CandidateScoreInput, Deadline, EngineError, EngineErrorCode, EngineFailure, EngineInfoResult, EngineRequest,
    EngineResponse, EngineResult, GraphClosureInput, GraphSccInput, GraphValidateInput, ReduceNextInput, ENGINE_PROTOCOL, ENGINE_VERSION,
    GENERATOR_VERSION, OPERATIONS,
};
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use serde_json::Value;

/// Default cap on one request line (bytes).
pub const DEFAULT_MAX_INPUT_BYTES: usize = 128 * 1024 * 1024;
/// Default wall-clock budget per request (below the Python client's default 120 s timeout so
/// callers receive a typed `BUDGET` error instead of a timeout).
pub const DEFAULT_TIME_BUDGET_MS: u64 = 110_000;
/// Worker stack size: deep but bounded recursion (predicate trees, JSON nesting).
const WORKER_STACK_BYTES: usize = 64 * 1024 * 1024;
const MAX_MESSAGE_CHARS: usize = 400;

#[derive(Debug, Clone, Copy)]
pub struct Limits {
    pub max_input_bytes: usize,
    pub time_budget_ms: u64,
}

impl Default for Limits {
    fn default() -> Self {
        Limits { max_input_bytes: DEFAULT_MAX_INPUT_BYTES, time_budget_ms: DEFAULT_TIME_BUDGET_MS }
    }
}

/// Replace quoted or backticked spans (which may carry input values) except field and variant
/// names in "missing field"/"unknown field" messages, and cap the length.
pub fn sanitize_message(msg: &str) -> String {
    let keep_names = msg.starts_with("missing field") || msg.starts_with("unknown field") || msg.starts_with("duplicate field");
    let mut out = String::with_capacity(msg.len());
    let mut chars = msg.chars().peekable();
    let mut first_name_kept = false;
    while let Some(ch) = chars.next() {
        if ch == '`' || ch == '"' {
            let mut span = String::new();
            let mut closed = false;
            for c in chars.by_ref() {
                if c == ch {
                    closed = true;
                    break;
                }
                span.push(c);
            }
            let keep = keep_names && !first_name_kept && closed && span.len() <= 64;
            if keep {
                first_name_kept = true;
                out.push(ch);
                out.push_str(&span);
                out.push(ch);
            } else {
                out.push_str("<redacted>");
            }
            if keep_names && first_name_kept {
                // drop "expected one of ..." lists: they only repeat schema names
                if msg.starts_with("unknown field") {
                    break;
                }
            }
        } else {
            out.push(ch);
        }
    }
    if out.chars().count() > MAX_MESSAGE_CHARS {
        out = out.chars().take(MAX_MESSAGE_CHARS).collect::<String>() + "...";
    }
    out
}

fn json_failure(what: &str, e: &serde_json::Error) -> EngineFailure {
    let text = e.to_string();
    let position = format!(" at line {} column {}", e.line(), e.column());
    let text = if e.line() > 0 { text.strip_suffix(&position).unwrap_or(&text) } else { &text };
    let mut f = EngineFailure::invalid(format!("{what}: {}", sanitize_message(text)));
    if e.line() > 0 {
        f = f.detail("line", e.line() as u64).detail("column", e.column() as u64);
    }
    f.detail("category", format!("{:?}", e.classify()).to_ascii_lowercase())
}

/// Typed operation input straight from its JSON text (positions in errors are relative to the
/// `input` object).
fn parse<T: DeserializeOwned>(input: &str) -> EngineResult<T> {
    serde_json::from_str(input).map_err(|e| json_failure("invalid operation input", &e))
}

/// Request envelope as read from the wire: `input` stays unparsed until the operation is known,
/// so it is decoded once, directly into the operation's typed input.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct WireRequest {
    request_id: String,
    #[serde(default = "wire_default_protocol")]
    protocol_version: String,
    operation: String,
    #[serde(default)]
    input: Option<Box<RawValue>>,
}

fn wire_default_protocol() -> String {
    ENGINE_PROTOCOL.to_string()
}

/// Serialize a typed result once, straight to JSON text (no intermediate `Value` tree: results
/// carry whole fixtures).
fn to_raw<T: Serialize>(v: &T) -> EngineResult<Box<RawValue>> {
    serde_json::value::to_raw_value(v).map_err(|_| EngineFailure::internal("failed to serialize the result"))
}

/// Wire form of `protocol::EngineResponse` (same fields, same order) whose result is kept as
/// pre-serialized JSON.
#[derive(Debug, Serialize)]
pub struct WireResponse {
    pub request_id: String,
    pub ok: bool,
    pub result: Option<Box<RawValue>>,
    pub error: Option<EngineError>,
    pub engine_version: String,
}

impl WireResponse {
    /// Structured form (parses the result back into a `Value`).
    pub fn into_protocol(self) -> EngineResponse {
        let result = self.result.and_then(|raw| serde_json::from_str::<Value>(raw.get()).ok());
        EngineResponse { request_id: self.request_id, ok: self.ok, result, error: self.error, engine_version: self.engine_version }
    }
}

pub fn info() -> EngineInfoResult {
    EngineInfoResult {
        engine_version: ENGINE_VERSION.to_string(),
        protocol_version: ENGINE_PROTOCOL.to_string(),
        operations: OPERATIONS.iter().map(|s| s.to_string()).collect(),
        generator_version: GENERATOR_VERSION.to_string(),
    }
}

/// Run one operation.
pub fn dispatch(operation: &str, input: &str, deadline: &Deadline) -> EngineResult<Box<RawValue>> {
    if OPERATIONS.contains(&operation) && !input.trim_start().starts_with('{') {
        return Err(EngineFailure::invalid("invalid operation input: input must be a JSON object"));
    }
    match operation {
        "engine.info" => to_raw(&info()),
        "graph.validate" => to_raw(&constraints::graph_validate(&parse::<GraphValidateInput>(input)?, deadline)?),
        "graph.scc" => to_raw(&constraints::graph_scc(&parse::<GraphSccInput>(input)?)?),
        "graph.closure" => to_raw(&constraints::closure(&parse::<GraphClosureInput>(input)?, deadline)?),
        "reduce.next_candidate" => to_raw(&reducer::reduce_next(&parse::<ReduceNextInput>(input)?, deadline)?),
        "candidate.generate" => to_raw(&synthesis::generate(&parse::<CandidateGenerateInput>(input)?, deadline)?),
        "candidate.score" => to_raw(&synthesis::score(&parse::<CandidateScoreInput>(input)?)?),
        other => {
            let shown: String = other.chars().take(64).collect();
            Err(EngineFailure::invalid("unknown operation")
                .detail("operation", shown)
                .detail("supported", OPERATIONS.iter().map(|s| Value::from(*s)).collect::<Vec<_>>()))
        }
    }
}

fn response(request_id: String, outcome: EngineResult<Box<RawValue>>) -> WireResponse {
    match outcome {
        Ok(result) => WireResponse { request_id, ok: true, result: Some(result), error: None, engine_version: ENGINE_VERSION.to_string() },
        Err(f) => WireResponse {
            request_id,
            ok: false,
            result: None,
            error: Some(EngineError { code: f.code, message: f.message, details: f.details }),
            engine_version: ENGINE_VERSION.to_string(),
        },
    }
}

/// Error response for a request that could not be read.
pub fn failure_response(request_id: String, failure: EngineFailure) -> WireResponse {
    response(request_id, Err(failure))
}

/// Best-effort request id of a line that is JSON but not a valid request.
fn salvage_request_id(line: &str) -> String {
    match serde_json::from_str::<Value>(line) {
        Ok(Value::Object(m)) => match m.get("request_id") {
            Some(Value::String(s)) if s.len() <= 256 => s.clone(),
            _ => String::new(),
        },
        _ => String::new(),
    }
}

/// Handle a parsed request on a worker thread; panics become `ENGINE_ERROR`.
pub fn handle_request(req: EngineRequest, limits: &Limits) -> WireResponse {
    let EngineRequest { request_id, protocol_version, operation, input } = req;
    let input = match serde_json::to_string(&input) {
        Ok(text) => text,
        Err(_) => return failure_response(request_id, EngineFailure::internal("failed to encode the request input")),
    };
    run_request(request_id, protocol_version, operation, input, limits)
}

fn run_request(request_id: String, protocol_version: String, operation: String, input: String, limits: &Limits) -> WireResponse {
    if protocol_version != ENGINE_PROTOCOL {
        return failure_response(
            request_id,
            EngineFailure::schema("unsupported protocol_version")
                .detail("expected", ENGINE_PROTOCOL)
                .detail("received", protocol_version.chars().take(64).collect::<String>()),
        );
    }
    let budget = limits.time_budget_ms;
    let worker = thread::Builder::new().name("bugclone-engine-request".into()).stack_size(WORKER_STACK_BYTES).spawn(move || {
        let deadline = Deadline::from_millis(budget);
        dispatch(&operation, &input, &deadline)
    });
    let outcome = match worker {
        Ok(handle) => match handle.join() {
            Ok(outcome) => outcome,
            Err(_) => Err(EngineFailure::internal("internal error while handling the request")),
        },
        Err(_) => Err(EngineFailure::internal("could not start a worker thread for the request")),
    };
    response(request_id, outcome)
}

/// Handle one JSONL request line.
pub fn handle_line(line: &str, limits: &Limits) -> WireResponse {
    match serde_json::from_str::<WireRequest>(line) {
        Ok(req) => {
            let input = req.input.map_or_else(|| "{}".to_string(), |raw| String::from(Box::<str>::from(raw)));
            run_request(req.request_id, req.protocol_version, req.operation, input, limits)
        }
        Err(e) => failure_response(salvage_request_id(line), json_failure("invalid request", &e)),
    }
}

pub enum LineRead {
    Eof,
    Line,
    TooLong(usize),
}

/// Read one `\n`-terminated line into `buf` without growing it beyond `max` bytes; the rest of an
/// over-long line is consumed and discarded.
pub fn read_line_bounded(r: &mut impl BufRead, max: usize, buf: &mut Vec<u8>) -> io::Result<LineRead> {
    buf.clear();
    let mut total = 0usize;
    let mut too_long = false;
    loop {
        let chunk = match r.fill_buf() {
            Ok(c) => c,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        };
        if chunk.is_empty() {
            return Ok(if total == 0 {
                LineRead::Eof
            } else if too_long {
                LineRead::TooLong(total)
            } else {
                LineRead::Line
            });
        }
        let (part, done) = match chunk.iter().position(|&b| b == b'\n') {
            Some(i) => (&chunk[..i], Some(i + 1)),
            None => (chunk, None),
        };
        total = total.saturating_add(part.len());
        if !too_long {
            if buf.len() + part.len() > max {
                too_long = true;
                buf.clear();
            } else {
                buf.extend_from_slice(part);
            }
        }
        let consumed = done.unwrap_or(part.len());
        r.consume(consumed);
        if done.is_some() {
            return Ok(if too_long { LineRead::TooLong(total) } else { LineRead::Line });
        }
    }
}

fn too_long(size: usize, limits: &Limits) -> WireResponse {
    failure_response(
        String::new(),
        EngineFailure::budget("request exceeds the input size budget")
            .detail("max_input_bytes", limits.max_input_bytes as u64)
            .detail("received_bytes", size as u64),
    )
}

fn handle_bytes(bytes: &[u8], limits: &Limits) -> WireResponse {
    match std::str::from_utf8(bytes) {
        Ok(text) => handle_line(text.trim_end_matches('\r'), limits),
        Err(_) => failure_response(String::new(), EngineFailure::invalid("request is not valid UTF-8")),
    }
}

fn write_response(out: &mut impl Write, resp: &WireResponse) -> io::Result<()> {
    let line = serde_json::to_string(resp).unwrap_or_else(|_| {
        format!(
            "{{\"request_id\":\"\",\"ok\":false,\"result\":null,\"error\":{{\"code\":\"ENGINE_ERROR\",\"message\":\"failed to serialize the response\",\"details\":{{}}}},\"engine_version\":\"{ENGINE_VERSION}\"}}"
        )
    });
    out.write_all(line.as_bytes())?;
    out.write_all(b"\n")?;
    out.flush()
}

/// JSONL loop: one request per line until EOF. Blank lines are ignored.
pub fn serve(input: &mut impl BufRead, output: &mut impl Write, limits: &Limits) -> io::Result<()> {
    let mut buf = Vec::new();
    loop {
        match read_line_bounded(input, limits.max_input_bytes, &mut buf)? {
            LineRead::Eof => return Ok(()),
            LineRead::TooLong(n) => write_response(output, &too_long(n, limits))?,
            LineRead::Line => {
                if buf.iter().all(|b| b.is_ascii_whitespace()) {
                    continue;
                }
                write_response(output, &handle_bytes(&buf, limits))?;
            }
        }
    }
}

/// Single request from the whole input (`once` mode). Returns the response.
pub fn once(input: &mut impl Read, limits: &Limits) -> io::Result<WireResponse> {
    let mut buf: Vec<u8> = Vec::new();
    let read = (&mut *input).take(limits.max_input_bytes as u64 + 1).read_to_end(&mut buf)?;
    if read > limits.max_input_bytes {
        let mut rest = 0usize;
        let mut sink = [0u8; 64 * 1024];
        loop {
            let n = input.read(&mut sink)?;
            if n == 0 {
                break;
            }
            rest = rest.saturating_add(n);
        }
        return Ok(too_long(read.saturating_add(rest), limits));
    }
    let text_end = buf.iter().rposition(|b| !b.is_ascii_whitespace()).map_or(0, |i| i + 1);
    Ok(handle_bytes(&buf[..text_end], limits))
}

/// Write a response line (used by `once`).
pub fn emit(output: &mut impl Write, resp: &WireResponse) -> io::Result<()> {
    write_response(output, resp)
}

/// Exit code for `once`: 0 when ok, 1 otherwise.
pub fn exit_code(resp: &WireResponse) -> i32 {
    if resp.ok {
        0
    } else {
        1
    }
}

/// Code of a failed response (tests and diagnostics).
pub fn error_code(resp: &WireResponse) -> Option<EngineErrorCode> {
    resp.error.as_ref().map(|e| e.code)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitizer_redacts_values_keeps_field_names() {
        assert_eq!(
            sanitize_message("invalid type: string \"s3cr3t\", expected i64 at line 1 column 9"),
            "invalid type: string <redacted>, expected i64 at line 1 column 9"
        );
        assert_eq!(sanitize_message("missing field `fixture`"), "missing field `fixture`");
        assert_eq!(sanitize_message("unknown field `oops`, expected one of `a`, `b`"), "unknown field `oops`");
        assert_eq!(sanitize_message("unknown variant `x`, expected `y`"), "unknown variant <redacted>, expected <redacted>");
    }

    #[test]
    fn bounded_reader() {
        let data = b"abc\n0123456789\nxy";
        let mut r = io::BufReader::with_capacity(4, &data[..]);
        let mut buf = Vec::new();
        assert!(matches!(read_line_bounded(&mut r, 5, &mut buf).unwrap(), LineRead::Line));
        assert_eq!(buf, b"abc");
        assert!(matches!(read_line_bounded(&mut r, 5, &mut buf).unwrap(), LineRead::TooLong(10)));
        assert!(matches!(read_line_bounded(&mut r, 5, &mut buf).unwrap(), LineRead::Line));
        assert_eq!(buf, b"xy");
        assert!(matches!(read_line_bounded(&mut r, 5, &mut buf).unwrap(), LineRead::Eof));
    }

    fn error_of(resp: WireResponse) -> EngineError {
        assert!(!resp.ok);
        resp.error.expect("failed response carries an error")
    }

    #[test]
    fn input_is_decoded_from_raw_json_with_relative_positions() {
        let limits = Limits::default();
        let err = error_of(handle_line(r#"{"request_id":"r","operation":"graph.scc","input":[1]}"#, &limits));
        assert_eq!(err.code, EngineErrorCode::InvalidInput);
        assert_eq!(err.message, "invalid operation input: input must be a JSON object");
        let err = error_of(handle_line(r#"{"request_id":"r","operation":"graph.validate","input":{"fixture":{"tables":{}}}}"#, &limits));
        assert_eq!(err.message, "invalid operation input: missing field `schema`");
        assert_eq!(err.details["line"], 1);
        let ok = handle_line(r#"{"request_id":"r","operation":"engine.info"}"#, &limits);
        assert!(ok.ok);
        let structured = ok.into_protocol();
        assert_eq!(structured.result.unwrap()["protocol_version"], ENGINE_PROTOCOL);
    }

    #[test]
    fn structured_requests_take_the_same_path() {
        let req = EngineRequest {
            request_id: "s".into(),
            protocol_version: ENGINE_PROTOCOL.into(),
            operation: "candidate.score".into(),
            input: serde_json::from_str(r#"{"candidates":[]}"#).unwrap(),
        };
        let resp = handle_request(req, &Limits::default()).into_protocol();
        assert!(resp.ok);
        assert_eq!(resp.result.unwrap()["ranking"], serde_json::json!([]));
    }
}
