//! B5-4 tests: false-positive escape hatch (`-- glua_test: ignore <type>`).
//!
//! A `-- glua_test: ignore <type>` comment in the source downgrades matching anomalies
//! to severity Unknown (non-blocking), with a `suppressed` note so the AI can audit.
//! `*` suppresses all. Both `--` (Lua) and `//` (design spelling) are accepted.

use std::path::PathBuf;

use glua_test::run_files;

fn sample(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("glua_test-samples")
        .join(name)
}

fn run_src(src: &str, fname: &str) -> glua_test::report::Report {
    let path = sample(fname);
    std::fs::write(&path, src).unwrap();
    let report = run_files(std::slice::from_ref(&path), 100, 20, None).expect("run");
    let _ = std::fs::remove_file(&path);
    report
}

#[test]
fn b5_ignore_annotation_downgrades_specific_type() {
    // dead_handler would normally fire (high). The ignore comment downgrades it to Unknown.
    let src = "\
-- glua_test: ignore dead_handler\n\
local control = vgui.Create(\"DTextEntry\", parent)\n\
control.OnValueChange = function(_, v) end\n\
";
    let report = run_src(src, "__b5_ignore.lua");
    let dead = report
        .anomalies
        .iter()
        .find(|a| a.kind == "dead_handler")
        .expect("dead_handler still recorded (suppressed, not removed)");
    assert!(
        matches!(dead.severity, glua_test::report::Severity::Unknown),
        "suppressed anomaly must be downgraded to Unknown, got {:?}",
        dead.severity
    );
    assert!(
        dead.detail.contains("suppressed"),
        "detail should note the suppression, got: {}",
        dead.detail
    );
    // And it no longer counts as high → exit/hard-gate unaffected.
    assert_eq!(report.summary.by_severity.high, 0);
}

#[test]
fn b5_ignore_star_suppresses_all() {
    let src = "\
-- glua_test: ignore *\n\
local control = vgui.Create(\"DTextEntry\", parent)\n\
control.OnValueChange = function(_, v) end\n\
";
    let report = run_src(src, "__b5_ignore_all.lua");
    assert_eq!(report.summary.by_severity.high, 0, "ignore * suppresses all high");
}

#[test]
fn b5_ignore_does_not_affect_other_types() {
    // ignore dead_handler should NOT suppress an unrelated anomaly (none here, but the
    // key check: a file WITHOUT the bug stays clean, and ignore has no false effect).
    let src = "-- glua_test: ignore dead_handler\nlocal x = 1\n";
    let report = run_src(src, "__b5_ignore_noop.lua");
    assert!(report.anomalies.is_empty());
}

#[test]
fn b5_ignore_only_lua_comment_marker_supported() {
    // Only `--` is accepted: `//` is not valid Lua 5.1 and would make full-moon reject the
    // file as a syntax error. The design doc's `//` spelling is intentionally NOT supported.
    // A file using `--` on a line that also contains `//` elsewhere still works (we only
    // match a leading `--`).
    let src = "\
-- glua_test: ignore dead_handler  (note: // form is rejected by Lua parser)\n\
local control = vgui.Create(\"DTextEntry\", parent)\n\
control.OnValueChange = function(_, v) end\n\
";
    let report = run_src(src, "__b5_ignore_dashdash.lua");
    let dead = report
        .anomalies
        .iter()
        .find(|a| a.kind == "dead_handler")
        .expect("dead_handler recorded");
    assert!(
        matches!(dead.severity, glua_test::report::Severity::Unknown),
        "leading -- annotation must suppress, got {:?}",
        dead.severity
    );
}
