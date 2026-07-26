//! glua_test library root.
//!
//! Wires the components (parser, value, executor, report, mock runtime) behind a single
//! `run_files` entry point that the `main.rs` binary calls.
//!
//! Design ref: `.trellis/tasks/07-16-glua-sim-engine/design.md` §"架构总览".

pub mod executor;
pub mod mock;
pub mod parser;
pub mod report;
pub mod value;

use std::path::PathBuf;

use executor::{execute_file, Limits};
use mock::MockRuntime;
use parser::{derive_entry_points, scan_net_calls, EntryPoint};
use report::Report;

/// Run the engine over a set of files. Produces a single aggregated `Report`
/// (one trace per explored entry point). Executes `FileTopLevel` entries.
pub fn run_files(
    files: &[PathBuf],
    max_paths: usize,
    max_depth: usize,
    _mock_dir: Option<PathBuf>,
) -> Result<Report, String> {
    let limits = Limits {
        max_paths,
        max_depth,
        ..Limits::default()
    };

    let file_strs: Vec<String> = files.iter().map(|p| p.to_string_lossy().into_owned()).collect();
    let mut report = Report::empty(file_strs.clone());

    // One runtime shared across all files in the run, so registrations in one file are visible
    // to calls in another (mirrors GMod's shared global tables). GmodRuntime carries all six
    // domains: vgui (B3) + hook/timer/net/GMGlobals/gamemode (B4).
    let mut runtime = mock::GmodRuntime::new();

    for path in files {
        let source = match std::fs::read_to_string(path) {
            Ok(s) => s,
            Err(e) => {
                report.traces.push(report::Trace {
                    entry: format!("read-error:{}", path.display()),
                    nodes: vec![],
                    branches: vec![],
                });
                report.anomalies.push(report::Anomaly {
                    kind: "read_error".into(),
                    severity: report::Severity::Unknown,
                    confidence: report::Confidence::High,
                    detail: format!("could not read {}: {e}", path.display()),
                    fix: "check the file path and permissions".into(),
                    loc: None,
                });
                continue;
            }
        };

        let parsed = match parse_source(&path.to_string_lossy(), &source) {
            Ok(p) => p,
            Err(e) => {
                report.anomalies.push(report::Anomaly {
                    kind: "syntax_error".into(),
                    severity: report::Severity::High,
                    confidence: report::Confidence::High,
                    detail: e,
                    fix: "fix the syntax error before symbolic execution can run".into(),
                    loc: None,
                });
                continue;
            }
        };

        let entries = derive_entry_points(&parsed);
        for desc in entries.iter().map(EntryPoint::descriptor) {
            if !report.entry_points.contains(&desc) {
                report.entry_points.push(desc);
            }
        }

        // Static net-call scan (B5 hardening): feed net.Start/Receive/AddNetworkString call
        // sites found anywhere in the AST (including function bodies) into the net domain, so
        // net_unpaired pairing analysis works even when the calls live inside a callback that
        // FileTopLevel execution never reaches. This complements the runtime path.
        for site in scan_net_calls(&parsed) {
            let loc = site.loc.map(|(f, l, c)| report::SourceLoc::new(f, l, c));
            match site.kind {
                parser::NetCallKind::AddNetworkString => {
                    runtime.net.add_network_string(
                        &[value::SymbolicValue::from_string(site.name)],
                        &parsed.path,
                        loc,
                    );
                }
                parser::NetCallKind::Start => {
                    runtime.net.start(
                        &[value::SymbolicValue::from_string(site.name)],
                        loc,
                    );
                }
                parser::NetCallKind::Receive => {
                    runtime.net.receive(&[value::SymbolicValue::from_string(site.name)]);
                }
            }
        }

        for entry in &entries {
            if !matches!(entry, EntryPoint::FileTopLevel) {
                continue;
            }
            match execute_file(&parsed, entry, limits, &mut runtime) {
                Ok(result) => report.traces.push(result.trace),
                Err(e) => {
                    report.anomalies.push(report::Anomaly {
                        kind: "exec_error".into(),
                        severity: report::Severity::Unknown,
                        confidence: report::Confidence::Medium,
                        detail: format!("execution halted: {e}"),
                        fix: "this is often a tick/depth budget hit; raise --max-ticks or simplify".into(),
                        loc: None,
                    });
                }
            }
        }
    }

    // Drain mock-domain anomalies (e.g. dead_handler from the vgui runtime).
    report.anomalies.extend(runtime.drain_anomalies());

    // B5-4 false-positive escape hatch: `-- glua_test: ignore <type>` comments in the
    // source downgrade matching anomalies to severity Unknown (non-blocking). This lets a
    // developer silence a known false positive without disabling the whole engine. The
    // anomaly is still recorded (with a `suppressed` note) so the AI reviewer can see it
    // was intentionally downgraded and audit the decision.
    apply_ignore_annotations(&file_strs, &mut report);
    report.finalize();
    Ok(report)
}

/// Helper: parse a single Lua snippet (for unit tests / future REPL use).
pub fn parse_snippet(path: &str, source: &str) -> Result<parser::ParsedFile, String> {
    parse_source(path, source)
}

/// Scan a Lua source for `-- glua_test: ignore <type>` annotations and return the set of
/// anomaly types the user asked to suppress. Only the Lua comment marker `--` is accepted:
/// `//` is not valid Lua 5.1 and would make full-moon reject the file as a syntax error, so
/// the design doc's `//` spelling is intentionally NOT supported (use `--`). The type may be
/// `*` to suppress all.
fn parse_ignored_types(source: &str) -> std::collections::HashSet<String> {
    let mut out = std::collections::HashSet::new();
    for line in source.lines() {
        let l = line.trim_start();
        let Some(rest) = l.strip_prefix("--") else { continue };
        let rest = rest.trim_start();
        let Some(args) = rest.strip_prefix("glua_test:") else { continue };
        let mut parts = args.split_whitespace();
        if parts.next() == Some("ignore") {
            if let Some(t) = parts.next() {
                out.insert(t.to_string());
            }
        }
    }
    out
}

/// Apply ignore annotations: for each analyzed file, downgrade anomalies whose type matches
/// a `-- glua_test: ignore <type>` (or `*`) annotation to severity Unknown (non-blocking),
/// and append a `suppressed` note so the AI reviewer can audit the downgrade.
fn apply_ignore_annotations(files: &[String], report: &mut Report) {
    // Collect the union of ignored types across all files (an anomaly is attributed to one
    // file via its loc, but a blanket `*` anywhere suppresses everything; simplest correct
    // behavior is the union over all scanned sources).
    let mut ignored: std::collections::HashSet<String> = std::collections::HashSet::new();
    for f in files {
        if let Ok(src) = std::fs::read_to_string(f) {
            for t in parse_ignored_types(&src) {
                ignored.insert(t);
            }
        }
    }
    if ignored.is_empty() {
        return;
    }
    let suppress_all = ignored.contains("*");
    for a in &mut report.anomalies {
        if suppress_all || ignored.contains(&a.kind) {
            // Record the original severity so the reviewer sees what was downgraded.
            let was = format!("{:?}", a.severity).to_lowercase();
            a.severity = report::Severity::Unknown;
            a.detail = format!("[suppressed via glua_test:ignore, was {was}] {}", a.detail);
        }
    }
}

use parser::parse_source;
