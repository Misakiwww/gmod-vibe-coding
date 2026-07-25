"""Output helpers for server-sync — human vs JSON (AI-friendly) mode.

When `json_mode` is True, every operation emits a single JSON object to stdout
on completion (success or failure), while all progress/diagnostic prints go to
stderr. This makes the tool safe to drive from scripts / AI agents: stdout is
guaranteed to be exactly one parseable JSON document.

Usage from server-sync.py:
    from output import Output
    out = Output(json_mode=args.json)
    out.result({"changed": 12, "dry_run": True})      # final JSON on success
    out.error("SSH connection failed", code="SSH_TIMEOUT")  # final JSON on failure
    out.info("building staging...")                    # human-only / stderr in json mode
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any


class Output:
    """Thin wrapper that switches between human prints and machine JSON."""

    def __init__(self, json_mode: bool = False) -> None:
        self.json_mode = json_mode
        # JSON mode: stdout reserved for the single result document.
        # All info/warn chatter goes to stderr so it never pollutes stdout.
        self._chat = sys.stderr if json_mode else sys.stdout

    # ---- progress / human chatter (never part of the JSON result) ----
    def info(self, msg: str = "") -> None:
        if not self.json_mode:
            print(msg, file=self._chat)

    def warn(self, msg: str) -> None:
        # warnings always visible (stderr), even in human mode
        print(f"[warn] {msg}", file=sys.stderr)

    # ---- final structured output ----
    def result(self, data: dict[str, Any]) -> None:
        """Emit a success result. In json_mode this is the single stdout doc."""
        if self.json_mode:
            print(json.dumps({"status": "ok", "data": data}, ensure_ascii=False))
        else:
            # human mode: best-effort readable summary of common keys
            self._print_human_summary(data)

    def error(self, message: str, code: str = "ERROR", data: dict | None = None) -> None:
        payload = {"status": "error", "error": message, "code": code}
        if data:
            payload["data"] = data
        if self.json_mode:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"[错误] {message} ({code})", file=sys.stderr)

    def _print_human_summary(self, data: dict[str, Any]) -> None:
        """Human-friendly one-liner for common result shapes."""
        if not data:
            return
        # status subcommand
        if "servers" in data and isinstance(data["servers"], dict):
            print("\n服务器状态:")
            for name, info in data["servers"].items():
                ok = info.get("reachable")
                mark = "✓" if ok else "✗"
                print(f"  {mark} {name:8} {info.get('alias', '')}")
            return
        # deploy/sync summary
        changed = data.get("changed") or data.get("will_sync")
        if changed is not None:
            mode = "dry-run" if data.get("dry_run") else ("applied" if data.get("applied") else "")
            extra = f" [{mode}]" if mode else ""
            print(f"\n完成{extra}: {changed} 项变更")
            for k in ("new", "updated", "skipped", "needs_review"):
                v = data.get(k)
                if v:
                    print(f"  - {k}: {v}")
            return
        # generic fallback
        for k, v in data.items():
            print(f"  {k}: {v}")
