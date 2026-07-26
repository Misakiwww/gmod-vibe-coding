//! B4 integration tests: G2 cross-file pitfall detection across all five domains.
//!
//! These lock in the B4 acceptance contract: the five G2 anomalies
//! (cross_gamemode_hook_leak / native_timer_survives_reset / unreserved_global_cleared /
//! net_unpaired / net_realm_violation) are detected when the trap pattern is present and
//! silent when the correct API is used.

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

fn has_anomaly(report: &glua_test::report::Report, kind: &str) -> bool {
    report.anomalies.iter().any(|a| a.kind == kind)
}

// --- G2#1 cross_gamemode_hook_leak ---

#[test]
fn b4_cross_gamemode_hook_leak_detected_in_gamemode_file() {
    // Path must contain /gamemodes/ to be flagged as gamemode-owned.
    let src = "hook.Add(\"OnRoundStart\", \"MyHook\", function() end)\n";
    let report = run_src_at(src, "gamemodes/jb/gamemode/cl_init.lua");
    assert!(
        has_anomaly(&report, "cross_gamemode_hook_leak"),
        "gamemode-file bare hook.Add should be flagged"
    );
}

#[test]
fn b4_hook_add_in_addon_not_flagged() {
    // Addons (non-gamemodes path) using hook.Add is fine — no leak scope.
    let src = "hook.Add(\"OnRoundStart\", \"MyHook\", function() end)\n";
    let report = run_src_at(src, "addons/myaddon/lua/autorun/sh_init.lua");
    assert!(
        !has_anomaly(&report, "cross_gamemode_hook_leak"),
        "addon hook.Add must not be flagged"
    );
}

// --- G2#2 native_timer_survives_reset ---

#[test]
fn b4_native_timer_in_gamemode_flagged() {
    let src = "timer.Create(\"respawn\", 5, 0, function() end)\n";
    let report = run_src_at(src, "gamemodes/jb/gamemode/sv_gamemode.lua");
    assert!(
        has_anomaly(&report, "native_timer_survives_reset"),
        "gamemode-file native timer.Create should be flagged"
    );
}

// --- G2#8 net_unpaired + net_realm_violation ---

#[test]
fn b4_net_unpaired_detected() {
    // net.Start with no Receive and no AddNetworkString.
    let src = "net.Start(\"JB_Unpaired\")\nnet.WriteUInt(1, 8)\nnet.SendToServer()\n";
    let report = run_src(src, "__b4_net_unpaired.lua");
    assert!(
        has_anomaly(&report, "net_unpaired"),
        "net.Start without Receive/AddNetworkString should be flagged"
    );
}

#[test]
fn b4_net_unpaired_detected_inside_function_body() {
    // net.Start nested inside a function body — FileTopLevel execution never reaches it, but
    // the static AST scan still finds it (B5 hardening: net detection independent of entry
    // execution). This mirrors the real JBTM sv_net.lua pattern where sends live in helpers.
    let src = "\
function sendMyData(ply)\n\
    net.Start(\"JB_Forgotten\")\n\
    net.WriteUInt(1, 8)\n\
    net.Send(ply)\n\
end\n\
";
    let report = run_src(src, "__b4_net_unpaired_body.lua");
    assert!(
        has_anomaly(&report, "net_unpaired"),
        "net.Start inside a function body must still be detected via static AST scan"
    );
}

#[test]
fn b4_net_realm_violation_addns_in_client_file() {
    // util.AddNetworkString in a cl_ file (server-only API).
    let src = "util.AddNetworkString(\"JB_Msg\")\n";
    let report = run_src_at(src, "addons/x/lua/autorun/client/cl_net.lua");
    assert!(
        has_anomaly(&report, "net_realm_violation"),
        "AddNetworkString in cl_ file should be flagged"
    );
}

// --- G2#3 unreserved_global_cleared ---

#[test]
fn b4_unreserved_global_cleared_detected() {
    // SetGM* without ReserveGlobal.
    let src = "SetGMBool(\"MyFlag\", true)\n";
    let report = run_src(src, "__b4_gmglobal.lua");
    assert!(
        has_anomaly(&report, "unreserved_global_cleared"),
        "SetGM* without ReserveGlobal should be flagged"
    );
}

#[test]
fn b4_reserved_global_not_flagged() {
    // ReserveGlobal called before SetGM* — correct pattern, no anomaly.
    let src = "ReserveGlobal(\"MyFlag\")\nSetGMBool(\"MyFlag\", true)\n";
    let report = run_src(src, "__b4_gmglobal_ok.lua");
    assert!(
        !has_anomaly(&report, "unreserved_global_cleared"),
        "ReserveGlobal + SetGM* is the correct pattern; must not flag"
    );
}

// Helper: run a source string placed at a specific (possibly gamemodes/) path so the
// gamemode/realm heuristics fire.
fn run_src_at(src: &str, rel_path: &str) -> glua_test::report::Report {
    // Place the temp file at the repo-root-relative path the heuristics look at.
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let repo_root = manifest
        .ancestors()
        .nth(2) // tools/glua_test -> tools -> repo root
        .expect("locate repo root");
    let full = repo_root.join(rel_path);
    if let Some(parent) = full.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    std::fs::write(&full, src).unwrap();
    let report = run_files(std::slice::from_ref(&full), 100, 20, None).expect("run");
    let _ = std::fs::remove_file(&full);
    report
}
