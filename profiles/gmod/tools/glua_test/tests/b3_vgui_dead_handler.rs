//! B3 integration tests: vgui.Create + dead_handler anomaly detection.

use std::path::PathBuf;

use glua_test::run_files;

fn sample(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("glua_test-samples")
        .join(name)
}

#[test]
fn b3_dead_handler_detected_when_updateontype_unset() {
    let report =
        run_files(std::slice::from_ref(&sample("b3_dead_handler.lua")), 100, 20, None).expect("run");

    let dead = report
        .anomalies
        .iter()
        .find(|a| a.kind == "dead_handler")
        .expect("a dead_handler anomaly");
    assert!(
        matches!(dead.severity, glua_test::report::Severity::High),
        "dead_handler must be HIGH, got {:?}",
        dead.severity
    );
    assert!(dead.detail.contains("OnValueChange"), "got: {}", dead.detail);
    assert!(dead.fix.contains("SetUpdateOnType"), "got: {}", dead.fix);
}

#[test]
fn b3_no_anomaly_when_updateontype_set_true() {
    let report =
        run_files(std::slice::from_ref(&sample("b3_textentry_ok.lua")), 100, 20, None).expect("run");
    let has_dead = report.anomalies.iter().any(|a| a.kind == "dead_handler");
    assert!(!has_dead, "got anomalies: {:?}", report.anomalies.iter().map(|a| &a.kind).collect::<Vec<_>>());
}

#[test]
fn b3_dead_handler_for_jgdui_subclass_via_inheritance() {
    let src = "\
local PANEL = {}\n\
function PANEL:Init() end\n\
vgui.Register('JGDUI.TextEntry', PANEL, 'DTextEntry')\n\
\n\
local entry = vgui.Create('JGDUI.TextEntry', parent)\n\
entry.OnValueChange = function(_, v) print(v) end\n\
";
    let path = sample("__b3_subclass.lua");
    std::fs::write(&path, src).unwrap();
    let report = run_files(std::slice::from_ref(&path), 100, 20, None).expect("run");
    let _ = std::fs::remove_file(&path);

    let has_dead = report.anomalies.iter().any(|a| a.kind == "dead_handler");
    assert!(has_dead, "dead_handler should fire for JGDUI.TextEntry (inherited from DTextEntry)");
}
