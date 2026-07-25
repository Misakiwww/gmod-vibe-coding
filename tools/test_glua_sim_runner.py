#!/usr/bin/env python3
"""test_glua_sim_runner.py — contract tests for the Python runner (B5-1).

Run: python tools/test_glua_sim_runner.py
Requires the glua_test binary (release or debug) to be built.
"""

import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import glua_sim_runner as runner

SAMPLE = Path(__file__).resolve().parent / "glua_test" / "tests" / "glua_test-samples"


def test_empty_report_shape():
    r = runner._empty_report()
    assert r["_exit_code"] == 0
    assert r["anomalies"] == []
    assert r["summary"]["by_severity"]["high"] == 0


def test_high_anomalies_filter():
    report = {"anomalies": [
        {"type": "dead_handler", "severity": "high"},
        {"type": "font_fallback", "severity": "medium"},
        {"type": "unknown_api", "severity": "unknown"},
    ]}
    highs = runner.high_anomalies(report)
    assert len(highs) == 1
    assert highs[0]["type"] == "dead_handler"


def test_anomalies_by_type():
    report = {"anomalies": [
        {"type": "dead_handler", "severity": "high"},
        {"type": "dead_handler", "severity": "high"},
        {"type": "net_unpaired", "severity": "high"},
    ]}
    grouped = runner.anomalies_by_type(report)
    assert len(grouped["dead_handler"]) == 2
    assert len(grouped["net_unpaired"]) == 1


def test_summarize_mentions_high():
    report = {"anomalies": [
        {"type": "dead_handler", "severity": "high",
         "detail": "OnValueChange bound", "fix": "SetUpdateOnType(true)", "loc": ["f.lua", 5, 1]},
    ], "summary": {"total_anomalies": 1, "by_severity": {"high": 1, "medium": 0, "unknown": 0},
                   "coverage": {"paths_explored": 1, "unknown_apis": []}},
        "files": ["f.lua"]}
    s = runner.summarize(report)
    assert "HIGH anomalies" in s
    assert "dead_handler" in s
    assert "SetUpdateOnType" in s


def test_end_to_end_dead_handler():
    """Full subprocess round-trip: the runner drives the binary and parses JSON."""
    sample = SAMPLE / "b3_dead_handler.lua"
    if not sample.exists():
        print("skip end-to-end (sample missing)")
        return
    try:
        report = runner.run_glua_sim([sample])
    except (RuntimeError, FileNotFoundError) as e:
        print(f"skip end-to-end (binary unavailable: {e})")
        return
    highs = runner.high_anomalies(report)
    assert any(a["type"] == "dead_handler" for a in highs), \
        f"expected dead_handler high anomaly, got {highs}"
    assert report["_exit_code"] == 1, f"hard gate should fire (exit 1), got {report['_exit_code']}"
    print("end-to-end dead_handler OK")


def test_end_to_end_clean():
    sample = SAMPLE / "b3_textentry_ok.lua"
    if not sample.exists():
        print("skip clean (sample missing)")
        return
    try:
        report = runner.run_glua_sim([sample])
    except (RuntimeError, FileNotFoundError) as e:
        print(f"skip clean (binary unavailable: {e})")
        return
    assert report["_exit_code"] == 0, f"clean file should exit 0, got {report['_exit_code']}"
    assert not runner.high_anomalies(report), "clean file should have no high anomalies"
    print("end-to-end clean OK")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            print(f"FAIL {t.__name__}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001
            print(f"ERROR {t.__name__}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
