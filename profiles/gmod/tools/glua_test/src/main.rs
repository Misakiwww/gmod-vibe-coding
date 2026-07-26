//! glua_test CLI entrypoint.
//!
//! Contract (see .trellis/tasks/07-16-glua-sim-engine/design.md §CLI):
//! ```text
//! glua_test --json [--mock-dir <path>] [--max-paths 100] [--max-depth 20] <file.lua>...
//!   stdout: JSON report
//!   exit:   0 = no high anomaly, 1 = high anomaly present (hard gate)
//! ```

use std::path::PathBuf;
use std::process::ExitCode;

const DEFAULT_MAX_PATHS: usize = 100;
const DEFAULT_MAX_DEPTH: usize = 20;

struct Cli {
    json: bool,
    mock_dir: Option<PathBuf>,
    max_paths: usize,
    max_depth: usize,
    files: Vec<PathBuf>,
}

fn print_usage() {
    eprintln!(
        "usage: glua_test --json [--mock-dir <path>] [--max-paths N] [--max-depth N] <file.lua>..."
    );
    eprintln!("       glua_test --help | --version");
}

fn parse_args(args: Vec<String>) -> Result<Cli, String> {
    let mut json = false;
    let mut mock_dir = None;
    let mut max_paths = DEFAULT_MAX_PATHS;
    let mut max_depth = DEFAULT_MAX_DEPTH;
    let mut files = Vec::new();
    let mut iter = args.into_iter().skip(1);

    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--help" | "-h" => {
                print_usage();
                std::process::exit(0);
            }
            "--version" | "-V" => {
                println!("glua_test {}", env!("CARGO_PKG_VERSION"));
                std::process::exit(0);
            }
            "--json" => json = true,
            "--mock-dir" => {
                mock_dir = Some(PathBuf::from(
                    iter.next().ok_or("--mock-dir requires a path")?,
                ));
            }
            "--max-paths" => {
                let v = iter.next().ok_or("--max-paths requires a number")?;
                max_paths = v.parse().map_err(|_| format!("--max-paths not a number: {v}"))?;
            }
            "--max-depth" => {
                let v = iter.next().ok_or("--max-depth requires a number")?;
                max_depth = v.parse().map_err(|_| format!("--max-depth not a number: {v}"))?;
            }
            s if s.starts_with("--") => {
                return Err(format!("unknown flag: {s}"));
            }
            _ => files.push(PathBuf::from(arg)),
        }
    }

    if files.is_empty() {
        return Err("no input files".into());
    }

    Ok(Cli {
        json,
        mock_dir,
        max_paths,
        max_depth,
        files,
    })
}

fn main() -> ExitCode {
    // The tree-walking interpreter recurses on the Rust stack for nested expressions and Lua
    // function calls; real GMod files overflow the default 8 MiB main-thread stack. Run the
    // engine on a worker thread with a large stack (64 MiB).
    let handle = std::thread::Builder::new()
        .stack_size(64 * 1024 * 1024)
        .spawn(run_main)
        .expect("spawn engine worker thread");
    handle.join().unwrap_or(ExitCode::from(2))
}

fn run_main() -> ExitCode {
    let cli = match parse_args(std::env::args().collect()) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("glua_test: {e}");
            print_usage();
            return ExitCode::from(2);
        }
    };

    let report = match glua_test::run_files(&cli.files, cli.max_paths, cli.max_depth, cli.mock_dir) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("glua_test: {e}");
            return ExitCode::from(2);
        }
    };

    let has_high = report
        .anomalies
        .iter()
        .any(|a| matches!(a.severity, report::Severity::High));

    if cli.json || !cli.files.is_empty() {
        let out = serde_json::to_string_pretty(&report).unwrap_or_else(|e| {
            eprintln!("glua_test: report serialization failed: {e}");
            std::process::exit(2);
        });
        println!("{out}");
    }

    if has_high {
        ExitCode::from(1)
    } else {
        ExitCode::from(0)
    }
}

use glua_test::report;
