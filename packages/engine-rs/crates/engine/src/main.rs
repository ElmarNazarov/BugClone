// SPDX-License-Identifier: Apache-2.0
//! `bugclone-engine`: JSONL constraint engine (`serve`), single request mode (`once`) and
//! `--version`.

use std::io::{self, BufReader};
use std::process::ExitCode;

use bugclone_engine::{emit, exit_code, once, serve, Limits, DEFAULT_MAX_INPUT_BYTES, DEFAULT_TIME_BUDGET_MS};
use clap::{Args, Parser, Subcommand};

#[derive(Parser)]
#[command(name = "bugclone-engine", version, about = "BugClone constraint engine (protocol bugclone.engine.v1)")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Read one JSON request per stdin line, write one JSON response per stdout line.
    Serve(Budgets),
    /// Read a single JSON request from stdin and write its response; exit code 1 on error.
    Once(Budgets),
}

#[derive(Args, Clone, Copy)]
struct Budgets {
    /// Maximum size of one request in bytes.
    #[arg(long, default_value_t = DEFAULT_MAX_INPUT_BYTES)]
    max_input_bytes: usize,
    /// Wall-clock budget per request in milliseconds (0 = unlimited).
    #[arg(long, default_value_t = DEFAULT_TIME_BUDGET_MS)]
    time_budget_ms: u64,
}

impl From<Budgets> for Limits {
    fn from(b: Budgets) -> Self {
        Limits { max_input_bytes: b.max_input_bytes, time_budget_ms: b.time_budget_ms }
    }
}

fn main() -> ExitCode {
    // Panics are reported as ENGINE_ERROR responses; log only the location, never the payload
    // (which could quote input data).
    std::panic::set_hook(Box::new(|info| {
        let location = info.location().map(|l| format!("{}:{}", l.file(), l.line())).unwrap_or_default();
        eprintln!("bugclone-engine: internal panic at {location}");
    }));
    let cli = Cli::parse();
    let result = match cli.command {
        Command::Serve(b) => {
            let stdin = io::stdin();
            let mut input = BufReader::with_capacity(1 << 20, stdin.lock());
            let stdout = io::stdout();
            let mut output = stdout.lock();
            serve(&mut input, &mut output, &b.into()).map(|_| 0)
        }
        Command::Once(b) => {
            let stdin = io::stdin();
            let mut input = stdin.lock();
            once(&mut input, &b.into()).and_then(|resp| {
                let stdout = io::stdout();
                let mut output = stdout.lock();
                emit(&mut output, &resp)?;
                Ok(exit_code(&resp))
            })
        }
    };
    match result {
        Ok(0) => ExitCode::SUCCESS,
        Ok(_) => ExitCode::from(1),
        Err(e) if e.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("bugclone-engine: I/O error: {}", e.kind());
            ExitCode::from(2)
        }
    }
}
