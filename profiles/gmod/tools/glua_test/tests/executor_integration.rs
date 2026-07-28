//! Integration tests for the B1 engine skeleton.

use std::path::PathBuf;

use glua_test::run_files;

fn sample(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("glua_test-samples")
        .join(name)
}

#[test]
fn b1_validation_assign_branch_call() {
    let report = run_files(std::slice::from_ref(&sample("b1_validation.lua")), 100, 20, None).expect("run");
    assert_eq!(report.files.len(), 1);
    assert!(report.entry_points.iter().any(|e| e == "entry:file-top"));
    assert_eq!(report.traces.len(), 1);
    let trace = &report.traces[0];
    let ops: Vec<&str> = trace.nodes.iter().map(|n| n.op.as_str()).collect();
    assert!(ops.contains(&"assign_local"), "got ops={ops:?}");
    assert!(ops.contains(&"branch"), "got ops={ops:?}");
    assert!(ops.contains(&"print"), "expected a print node, got ops={ops:?}");
    assert!(!ops.contains(&"unknown_api"), "got ops={ops:?}");
    assert!(report.anomalies.is_empty());
    assert_eq!(report.summary.by_severity.high, 0);
}

#[test]
fn run_files_reports_syntax_error_as_high_anomaly() {
    let path = sample("__synth_syntax_err.lua");
    std::fs::write(&path, "if x > 0 print() end\n").unwrap();
    let report = run_files(std::slice::from_ref(&path), 100, 20, None).expect("run");
    let _ = std::fs::remove_file(&path);

    let syntax = report
        .anomalies
        .iter()
        .find(|a| a.kind == "syntax_error")
        .expect("a syntax_error anomaly");
    assert!(matches!(syntax.severity, glua_test::report::Severity::High));
}

#[test]
fn run_files_missing_file_is_unknown_anomaly() {
    let path = sample("__does_not_exist.lua");
    let report = run_files(std::slice::from_ref(&path), 100, 20, None).expect("run");
    let read_err = report
        .anomalies
        .iter()
        .find(|a| a.kind == "read_error")
        .expect("a read_error anomaly");
    assert!(matches!(read_err.severity, glua_test::report::Severity::Unknown));
}
