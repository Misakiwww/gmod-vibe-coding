//! B2 integration tests: closures, metatables, OOP method syntax, return values.

use std::path::PathBuf;

use glua_test::run_files;

fn sample(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("glua_test-samples")
        .join(name)
}

#[test]
fn b2_oop_method_call_returns_value() {
    let report = run_files(std::slice::from_ref(&sample("b2_oop.lua")), 100, 20, None).expect("run");
    assert_eq!(report.traces.len(), 1);
    let trace = &report.traces[0];
    let nodes = &trace.nodes;

    let ops: Vec<&str> = nodes.iter().map(|n| n.op.as_str()).collect();
    assert!(ops.contains(&"method_bind"), "got ops={ops:?}");
    assert!(ops.contains(&"call_enter"), "got ops={ops:?}");
    assert!(ops.contains(&"return"), "got ops={ops:?}");

    let print_node = nodes.iter().find(|n| n.op == "print").expect("print node");
    let args = print_node.detail.as_ref().and_then(|d| d.get("args")).and_then(|a| a.as_array()).expect("print args");
    let first_arg = args.first().and_then(|v| v.as_str()).unwrap_or("");
    assert!(first_arg.contains("42"), "print should receive 42, got {first_arg:?}");
}

#[test]
fn b2_closure_captures_upvalue() {
    let src = "local x = 7\nlocal function get() return x end\nprint(get())\n";
    let path = sample("__b2_closure.lua");
    std::fs::write(&path, src).unwrap();
    let report = run_files(std::slice::from_ref(&path), 100, 20, None).expect("run");
    let _ = std::fs::remove_file(&path);

    let trace = &report.traces[0];
    let print_node = trace.nodes.iter().find(|n| n.op == "print").expect("print node");
    let first_arg = print_node.detail.as_ref()
        .and_then(|d| d.get("args")).and_then(|a| a.as_array()).and_then(|a| a.first())
        .and_then(|v| v.as_str()).unwrap_or("");
    assert!(first_arg.contains("7"), "closure should return 7, got {first_arg:?}");
}

#[test]
fn b2_setmetatable_index_chain() {
    let src = "local base = { greeting = \"hello\" }\nlocal t = setmetatable({}, { __index = base })\nprint(t.greeting)\n";
    let path = sample("__b2_mt.lua");
    std::fs::write(&path, src).unwrap();
    let report = run_files(std::slice::from_ref(&path), 100, 20, None).expect("run");
    let _ = std::fs::remove_file(&path);

    let trace = &report.traces[0];
    let print_node = trace.nodes.iter().find(|n| n.op == "print").expect("print node");
    let first_arg = print_node.detail.as_ref()
        .and_then(|d| d.get("args")).and_then(|a| a.as_array()).and_then(|a| a.first())
        .and_then(|v| v.as_str()).unwrap_or("");
    assert!(first_arg.contains("hello"), "__index should resolve to hello, got {first_arg:?}");
}

#[test]
fn b2_generic_for_pairs() {
    let src = "local t = { 10, 20, 30 }\nlocal sum = 0\nfor i, v in pairs(t) do\n    sum = sum + v\nend\nprint(sum)\n";
    let path = sample("__b2_for.lua");
    std::fs::write(&path, src).unwrap();
    let report = run_files(std::slice::from_ref(&path), 100, 20, None).expect("run");
    let _ = std::fs::remove_file(&path);

    let trace = &report.traces[0];
    let print_node = trace.nodes.iter().find(|n| n.op == "print").expect("print node");
    let first_arg = print_node.detail.as_ref()
        .and_then(|d| d.get("args")).and_then(|a| a.as_array()).and_then(|a| a.first())
        .and_then(|v| v.as_str()).unwrap_or("");
    assert!(first_arg.contains("60"), "generic-for sum should be 60, got {first_arg:?}");
}
