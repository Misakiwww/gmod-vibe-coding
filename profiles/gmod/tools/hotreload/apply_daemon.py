#!/usr/bin/env python3
"""热更新 — apply 守护(在 prod 本地运行)。

职责(详见 .trellis/tasks/06-14-prod-hotreload-mapchange/design.md §4):
    轮询 data/hotreload/ready.txt(srcds 挂起时写)。出现即:
        1. 备份 live 受影响目录(同盘 cp,快;失败回滚点)
        2. 本地 rsync HotreloadShadow → live(不加 --delete,与 server-sync 一致)
        3. 成功 → 写 done.txt + 删 pending.txt;srcds 见 done 继续换图(新码)
           失败 → 还原备份(live=干净旧版),不写 done;srcds HOLD_TIMEOUT 后换图(旧码)

只做本地操作(读 flag / 本地 rsync / 本地 cp),不依赖网络,故秒级、可靠。
慢的网络传输由 stage.py 提前推到 shadow,与挂起窗口解耦。

用法(prod 上常驻,systemd / screen 均可):
    python3 apply_daemon.py \
        --root /data/<server>/garrysmod \
        --shadow /data/<server>/_hotreload_shadow \
        --backup-root /data/<server>/_hotreload_backup
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# Subpaths mirror policy.yaml RemoteAddons / RemoteGamemode.
# ADDONS_SUBPATH is fixed ("addons"). The gamemode subpath is parameterized:
# stage.py writes it into the manifest (gamemode_subpath), and the daemon reads
# it at handle time; MANIFEST_DEFAULT_GAMEMODE_SUBPATH is the fallback when the
# manifest omits it (e.g. older manifest written by a prior stage version).
ADDONS_SUBPATH = "addons"
MANIFEST_DEFAULT_GAMEMODE_SUBPATH = "gamemode"
LUA_BIN_SUBPATH = "lua/bin"
FLAG_SUBDIR = "data/hotreload"
MANIFEST_REL = "data/hotreload/manifest.json"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] [apply_daemon] {msg}", flush=True)


_DAEMON_OPERATOR: str | None = None


def _get_operator() -> str:
    """Read the operator identity from env (or .env), defaulting to 'Admin'.

    Tool-name-driven env vars (checked in order): ``HOTRELOAD_OPERATOR``,
    ``SERVERSYNC_OPERATOR``, then generic ``OPERATOR``. Mirrors
    tools/server-sync/policy.py get_operator() but without the yaml dependency
    (daemon runs on servers without pyyaml).
    """
    global _DAEMON_OPERATOR
    if _DAEMON_OPERATOR is not None:
        return _DAEMON_OPERATOR

    env_keys = ("HOTRELOAD_OPERATOR", "SERVERSYNC_OPERATOR", "OPERATOR")
    value = ""
    for key in env_keys:
        value = os.environ.get(key, "")
        if value:
            break
    if not value:
        env_path = Path(__file__).resolve().parent.parent.parent / ".env"
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                hit = next((k for k in env_keys if line.startswith(k + "=")), None)
                if hit:
                    raw = line.split("=", 1)[1].strip()
                    value = raw.strip("\"'")
                    break
    _DAEMON_OPERATOR = value or "Admin"
    return _DAEMON_OPERATOR


class RunLogger:
    """Human-readable run logger for the apply daemon.

    Writes plain-text logs that are easy to read in a text editor. Long
    lists are previewed + truncated.

    All events for the same calendar day go into a single daily file at
    ``log_dir / YYYY-MM-DD.log`` (same convention as policy.py RunLogger
    so that server-sync and hotreload logs land in the same daily file
    when ``log_dir`` points to the shared directory).
    """

    _LIST_PREVIEW = 10

    def __init__(self, log_dir: str | Path, target: str = "server") -> None:
        self.target = target
        self._header_date: str | None = None
        self._log_dir: Path | None = None
        try:
            self._log_dir = Path(log_dir).resolve()
            self._log_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:  # noqa: BLE001
            log(f"日志初始化失败(忽略): {e}")

    def _daily_path(self) -> Path | None:
        if self._log_dir is None:
            return None
        return self._log_dir / f"{datetime.now():%Y-%m-%d}.log"

    def _ensure_header(self) -> None:
        if self._log_dir is None:
            return
        today = datetime.now().strftime("%Y-%m-%d")
        if self._header_date == today:
            return
        self._header_date = today
        path = self._daily_path()
        ts = datetime.now().strftime("%H:%M:%S")
        op = _get_operator()
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(f"\n[{ts}] === hotreload apply-daemon → {self.target} [operator={op}] ===\n")
        except Exception:
            pass

    @staticmethod
    def _fmt(v: object) -> str:
        if isinstance(v, bool):
            return "✓" if v else "✗"
        if isinstance(v, (list, tuple)):
            n = len(v)
            if n == 0:
                return "[]"
            preview = list(v)[:RunLogger._LIST_PREVIEW]
            items = "\n".join(f"      {item}" for item in preview)
            if n > RunLogger._LIST_PREVIEW:
                items += f"\n      … 还有 {n - RunLogger._LIST_PREVIEW} 个"
            return f"[\n{items}\n    ]"
        if isinstance(v, dict):
            if not v:
                return "{}"
            pairs = "\n".join(f"      {k}={val}" for k, val in v.items())
            return f"{{\n{pairs}\n    }}"
        return str(v)

    def event(self, event: str, **fields: object) -> None:
        if self._log_dir is None:
            return
        self._ensure_header()
        path = self._daily_path()
        ts = datetime.now().strftime("%H:%M:%S")
        parts = [f"[{ts}] {event}"]
        op = _get_operator()
        parts.append(f"    operator = {op}")
        for k, v in fields.items():
            formatted = self._fmt(v)
            if "\n" in formatted:
                parts.append(f"    {k} = {formatted}")
            else:
                parts.append(f"    {k} = {formatted}")
        line = "\n".join(parts) + "\n"
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(line)
        except Exception as e:  # noqa: BLE001
            log(f"日志写入失败(忽略): {e}")


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _prune_backups(backup_root: Path, keep: int) -> None:
    if not backup_root.is_dir():
        return
    dirs = sorted([d for d in backup_root.iterdir() if d.is_dir()], reverse=True)
    for stale in dirs[keep:]:
        shutil.rmtree(stale, ignore_errors=True)


class ApplyDaemon:
    def __init__(self, root: Path, shadow: Path, backup_root: Path,
                 poll: float, keep: int, log_dir: Path) -> None:
        self.root = root.resolve()
        self.shadow = shadow.resolve()
        self.backup_root = backup_root.resolve()
        self.poll = poll
        self.keep = keep
        self.run_logger = RunLogger(log_dir.resolve(), target=self.root.name)

        self.flag_dir = self.root / FLAG_SUBDIR
        self.f_pending = self.flag_dir / "pending.txt"
        self.f_ready = self.flag_dir / "ready.txt"
        self.f_done = self.flag_dir / "done.txt"

        # Gamemode subpath is parameterized via the manifest written by stage.py
        # (gamemode_subpath). Defaults to a generic value until a manifest is read.
        self.gamemode_subpath = MANIFEST_DEFAULT_GAMEMODE_SUBPATH

        # 安全断言:shadow 不得等于/包含 live root
        if self.shadow == self.root or str(self.root).startswith(str(self.shadow) + "/"):
            raise SystemExit(f"shadow ({self.shadow}) 与 live root ({self.root}) 冲突,中止。")

    # ── 子树枚举:仅备份/合并 shadow 内实际存在的子树 ──
    def _subtrees(self) -> list[tuple[Path, Path]]:
        """返回 (shadow_src, live_dst) 列表,仅含 shadow 内存在者。"""
        pairs = []
        for sub in (ADDONS_SUBPATH, self.gamemode_subpath, LUA_BIN_SUBPATH):
            src = self.shadow / sub
            if src.is_dir():
                pairs.append((src, self.root / sub))
        return pairs

    def _backup(self, subtrees: list[tuple[Path, Path]]) -> Path:
        dst_root = self.backup_root / _ts()
        for _src, live_dst in subtrees:
            if live_dst.is_dir():
                rel = live_dst.relative_to(self.root)
                bdst = dst_root / rel
                bdst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(live_dst, bdst)
        _prune_backups(self.backup_root, self.keep)
        return dst_root

    def _restore(self, backup_dir: Path) -> None:
        for live_dst in (self.root / ADDONS_SUBPATH, self.root / self.gamemode_subpath, self.root / LUA_BIN_SUBPATH):
            rel = live_dst.relative_to(self.root)
            bsrc = backup_dir / rel
            if bsrc.is_dir():
                # rsync 备份回 live(覆盖,不删 live 独有 → 与部署一致)
                subprocess.run(
                    ["rsync", "-rlc", f"{bsrc}/", f"{live_dst}/"], check=True
                )

    def _apply_rsync(self, subtrees: list[tuple[Path, Path]]) -> None:
        for src, dst in subtrees:
            dst.mkdir(parents=True, exist_ok=True)
            # 不加 --delete:与 server-sync 既定策略一致,保留 live 独有文件。
            subprocess.run(["rsync", "-rlc", f"{src}/", f"{dst}/"], check=True)

    def _manifest(self) -> dict:
        path = self.shadow / MANIFEST_REL
        if not path.is_file():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            log(f"manifest 读取失败(按无 pack-relevant 处理): {e}")
            return {}

    def _console_path(self, manifest: dict) -> Path:
        rel = manifest.get("gluapack", {}).get("console_log") or "console.log"
        return self.root / str(rel).strip("/")

    def _console_size(self, manifest: dict) -> int:
        path = self._console_path(manifest)
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def _console_since(self, manifest: dict, offset: int) -> str:
        path = self._console_path(manifest)
        try:
            with path.open("rb") as f:
                f.seek(max(offset, 0))
                return f.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    def _pack_state(self, manifest: dict) -> dict:
        pack_rel = manifest.get("gluapack", {}).get("pack_dir") or "data/gluapack"
        pack_dir = self.root / str(pack_rel).strip("/")
        try:
            files = sorted(pack_dir.glob("*.bsp.bz2"), key=lambda p: p.stat().st_mtime)
            if not files:
                return {"status": "unknown", "file": "unknown"}
            latest = files[-1]
            data = latest.read_bytes()
            md5 = hashlib.md5(data).hexdigest()
            stem = latest.name.removesuffix(".bsp.bz2")
            return {
                "status": "ok",
                "file": latest.name,
                "stem": stem,
                "mtime": latest.stat().st_mtime,
                "size": latest.stat().st_size,
                "md5": md5,
                "md5_matches_stem": md5.lower() == stem.lower(),
            }
        except Exception as e:  # noqa: BLE001
            return {"status": "unknown", "file": "unknown", "error": str(e)}

    def _download_url(self) -> str | None:
        console = self.root / "console.log"
        if console.is_file():
            try:
                for line in reversed(console.read_text(encoding="utf-8", errors="replace").splitlines()):
                    if "gluapack | FastDL URL:" in line:
                        value = line.split("FastDL URL:", 1)[-1].strip()
                        if value:
                            return value.rstrip("/")
            except OSError:
                pass
        for rel in ("cfg/server.cfg", "cfg/autoexec.cfg", "server.vdf"):
            path = self.root / rel
            if not path.is_file():
                continue
            try:
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = re.search(r"sv_downloadurl\s+\"?([^\"\s]+)", line)
                    if m:
                        return m.group(1).rstrip("/")
            except OSError:
                continue
        return None

    def _cdn_download(self, state: dict) -> dict:
        if state.get("status") != "ok" or not state.get("stem"):
            return {"ok": False, "status": "unknown", "error": "pack state unavailable"}
        base = self._download_url()
        if not base:
            return {"ok": False, "status": "unknown", "error": "sv_downloadurl unavailable"}
        url = f"{base}/data/gluapack/{state['stem']}.bsp.bz2"
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - server cfg URL
                etag = resp.headers.get("Etag", "").strip('"')
                expected_length = resp.headers.get("Content-Length")
                hasher = hashlib.md5()
                total = 0
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    hasher.update(chunk)
                md5 = hasher.hexdigest()
                expected_md5 = str(state["stem"])
                result = {
                    "ok": 200 <= resp.status < 400 and total > 0,
                    "url": url,
                    "status": resp.status,
                    "etag": etag or "unknown",
                    "content_length": expected_length or "unknown",
                    "bytes_read": total,
                    "md5": md5,
                    "md5_matches": md5.lower() == expected_md5.lower(),
                    "etag_matches": etag.lower() == expected_md5.lower() if etag else "unknown",
                }
                if expected_length and expected_length.isdigit():
                    result["content_length_matches"] = total == int(expected_length)
                    if not result["content_length_matches"]:
                        result["ok"] = False
                if not result["md5_matches"]:
                    result["ok"] = False
                if etag and etag.lower() != expected_md5.lower():
                    result["ok"] = False
                return result
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
            return {"ok": False, "url": url, "status": "unknown", "etag": "unknown", "error": str(e)}

    def _wait_gluapack(self, manifest: dict, console_offset: int, before_state: dict) -> dict:
        pack_files = list(manifest.get("pack_relevant_files") or [])
        if not pack_files:
            return {"status": "pack_not_required", "required": False}
        gcfg = manifest.get("gluapack", {})
        timeout_s = int(gcfg.get("verify_timeout_seconds") or 75)
        poll_s = float(gcfg.get("poll_seconds") or 1.0)
        download_checks_required = max(1, int(gcfg.get("cdn_download_checks") or 2))
        download_interval_s = max(poll_s, float(gcfg.get("cdn_check_interval_seconds") or 5.0))
        require_resource = bool(gcfg.get("require_resource_registration", True))
        started = time.monotonic()
        next_download_check = 0.0
        download_successes = 0
        # Map repo-relative pack paths (<project_gamemode>/foo.lua) to the remote
        # gamemodes/<tree>/foo.lua form printed by srcds console logs.
        gm_local = manifest.get("project_gamemode") or ""
        gm_remote = self.gamemode_subpath
        if gm_local:
            expected = [p.replace(f"{gm_local}/", f"{gm_remote}/") for p in pack_files]
        else:
            expected = list(pack_files)
        last_state = before_state
        last_download: dict = {"ok": False, "status": "unknown"}
        resource_registered = not require_resource
        while time.monotonic() - started <= timeout_s:
            text = self._console_since(manifest, console_offset)
            last_state = self._pack_state(manifest)
            stem = str(last_state.get("stem") or "")
            has_success = (
                ("gluapack | Verified!" in text or "Verified successfully" in text)
                and "gluapack | Accelerating Lua file downloads!" in text
            )
            has_trigger = (
                "gluapack | Autorefresh detected! Repacking..." in text
                or "gluapack | Packing up the server..." in text
                or any(path in text for path in expected)
            )
            changed_pack = bool(
                last_state.get("status") == "ok"
                and (
                    last_state.get("file") != before_state.get("file")
                    or last_state.get("mtime") != before_state.get("mtime")
                    or last_state.get("md5") != before_state.get("md5")
                )
            )
            pack_hash_ok = last_state.get("md5_matches_stem") is True
            if require_resource and stem:
                # v3.3.0 不再打印 "registered gluapack resource ..." 行,此检查已过时。
                # 真正的安全闸是下方 _cdn_download 的 md5 == stem 校验(权威),故此处仅作
                # 软信号记录,不再因控制台无此行而阻塞 CDN 验证。
                resource_registered = f"registered gluapack resource data/gluapack/{stem}.bsp" in text
            ready_for_cdn_check = (
                has_success
                and (has_trigger or changed_pack)
                and pack_hash_ok
            )
            if ready_for_cdn_check and time.monotonic() >= next_download_check:
                last_download = self._cdn_download(last_state)
                if last_download.get("ok"):
                    download_successes += 1
                    log(f"gluapack CDN body 验证成功 {download_successes}/{download_checks_required}: {last_download.get('url')}")
                else:
                    download_successes = 0
                next_download_check = time.monotonic() + download_interval_s
            elif not ready_for_cdn_check:
                download_successes = 0

            if ready_for_cdn_check and download_successes >= download_checks_required:
                return {
                    "status": "ok",
                    "required": True,
                    "pack_relevant_files": pack_files,
                    "pack_before": before_state,
                    "pack_after": last_state,
                    "cdn_download": last_download,
                    "cdn_download_successes": download_successes,
                    "cdn_download_checks_required": download_checks_required,
                    "resource_registered": resource_registered,
                    "resource_registration_required": require_resource,
                }
            time.sleep(poll_s)
        return {
            "status": "timeout",
            "required": True,
            "pack_relevant_files": pack_files,
            "pack_before": before_state,
            "pack_after": last_state,
            "cdn_download": last_download,
            "cdn_download_successes": download_successes,
            "cdn_download_checks_required": download_checks_required,
            "resource_registered": resource_registered,
            "resource_registration_required": require_resource,
        }

    def _is_pure_plugin(self) -> bool:
        """Detect whether gluapack_pure (vs original gluapack) is loaded.

        pure writes garrysmod/data/gluapack_pure.state.json; the original
        does not. We check for the state file's existence (or a prior repack
        trigger) to decide which gate path to use.
        """
        return (self.root / "data/gluapack_pure.state.json").exists() or \
               (self.root / "data/gluapack_pure.repack").exists()

    def _wait_gluapack_pure(self, manifest: dict, before_state: dict | None = None) -> dict:
        """pure gate: trigger repack, wait for pack file change + CDN verify.

        Signal source is the pack file on disk (data/gluapack/*.bsp.bz2), NOT
        gluapack_pure.state.json — the live pure .so's autorefresh-repack path
        regenerates the pack + sets the gluapack_file convar but does NOT write
        state.json, so reading state.json never sees the change. The pack file
        itself does change (new mtime/md5/stem), so we read it via _pack_state
        (same method the original-gluapack gate uses).

        Optional state.json read is kept as a secondary signal: if it changes,
        we also treat it as changed (covers a future pure build that writes it).
        """
        gcfg = manifest.get("gluapack", {})
        timeout_s = int(gcfg.get("verify_timeout_seconds") or 75)
        poll_s = float(gcfg.get("poll_seconds") or 1.0)
        download_checks_required = max(1, int(gcfg.get("cdn_download_checks") or 2))
        download_interval_s = max(poll_s, float(gcfg.get("cdn_check_interval_seconds") or 5.0))

        state_file = self.root / "data/gluapack_pure.state.json"
        trigger_file = self.root / "data/gluapack_pure.repack"

        # Capture the pack state BEFORE triggering (so we can detect the change).
        if before_state is None:
            before_state = self._pack_state(manifest)
        before_name = self._pure_state_name(state_file)
        log(f"[pure] repack trigger: before pack={before_state.get('file', 'unknown')} "
            f"state.json={before_name or '(none)'}")

        # Write the trigger file. pure's game_frame will consume + repack if
        # that path is wired up; if not (current live .so), srcds autorefresh
        # (triggered by the rsync that just wrote live) still rebuilds the pack.
        try:
            trigger_file.parent.mkdir(parents=True, exist_ok=True)
            trigger_file.write_text(str(time.time()), encoding="utf-8")
        except OSError as e:
            return {"status": "error", "required": True, "error": f"trigger write: {e}"}

        started = time.monotonic()
        next_download_check = 0.0
        download_successes = 0
        last_state: dict = before_state
        last_download: dict = {"ok": False, "status": "unknown"}
        while time.monotonic() - started <= timeout_s:
            last_state = self._pack_state(manifest)
            last_name = self._pure_state_name(state_file)
            # Primary signal: pack file changed (file/mtime/md5) — same logic as
            # the original-gluapack gate's changed_pack.
            changed_pack = bool(
                last_state.get("status") == "ok"
                and (
                    last_state.get("file") != before_state.get("file")
                    or last_state.get("mtime") != before_state.get("mtime")
                    or last_state.get("md5") != before_state.get("md5")
                )
            )
            # Secondary signal: state.json file field changed (future-proof for
            # a pure build that writes state.json on repack).
            changed_state = bool(last_name) and last_name != before_name
            changed = changed_pack or changed_state
            pack_hash_ok = last_state.get("md5_matches_stem") is True
            if changed and pack_hash_ok and time.monotonic() >= next_download_check:
                # Verify the new pack is downloadable from CDN with matching md5.
                last_download = self._cdn_download(last_state)
                if last_download.get("ok"):
                    download_successes += 1
                    log(f"[pure] CDN body 验证成功 {download_successes}/{download_checks_required}: "
                        f"{last_download.get('url')}")
                else:
                    download_successes = 0
                next_download_check = time.monotonic() + download_interval_s
            elif not (changed and pack_hash_ok):
                download_successes = 0
            if changed and pack_hash_ok and download_successes >= download_checks_required:
                # Clean up the trigger file so it doesn't linger (avoids
                # _is_pure_plugin falsely reporting pure after an uninstall).
                trigger_file.unlink(missing_ok=True)
                return {
                    "status": "ok",
                    "required": True,
                    "pack_before": before_state.get("file", "unknown"),
                    "pack_after": last_state.get("file", "unknown"),
                    "cdn_download": last_download,
                    "cdn_download_successes": download_successes,
                    "cdn_download_checks_required": download_checks_required,
                }
            time.sleep(poll_s)

        return {
            "status": "timeout",
            "required": True,
            "pack_before": before_state.get("file", "unknown"),
            "pack_after": last_state.get("file", "unknown"),
            "cdn_download": last_download,
            "cdn_download_successes": download_successes,
            "cdn_download_checks_required": download_checks_required,
        }

    @staticmethod
    def _pure_state_name(state_file: Path) -> str:
        """Read the current pack name from gluapack_pure.state.json."""
        if not state_file.is_file():
            return ""
        try:
            import json
            data = json.loads(state_file.read_text(encoding="utf-8"))
            return str(data.get("file") or "")
        except Exception:
            return ""

    def _handle(self) -> None:
        manifest = self._manifest()
        # Update the gamemode subpath from the manifest (written by stage.py)
        # before enumerating subtrees so backup/merge hit the right tree.
        gm_sub = manifest.get("gamemode_subpath")
        if gm_sub:
            self.gamemode_subpath = str(gm_sub).strip("/")
        subtrees = self._subtrees()
        if not subtrees:
            log("ready 已置但 shadow 为空 — 跳过(无可合并子树)。")
            self.run_logger.event("apply_skipped", reason="empty_shadow")
            return
        pack_relevant_files = list(manifest.get("pack_relevant_files") or [])
        log(f"ready 检出 — 备份 live + 合并 shadow({len(subtrees)} 子树)…")
        self.run_logger.event(
            "apply_started",
            subtrees=[str(src.relative_to(self.shadow)) for src, _dst in subtrees],
            staged_files=manifest.get("staged_files", []),
            pack_relevant_files=pack_relevant_files,
            paths=manifest.get("paths", []),
        )
        backup_dir = self._backup(subtrees)
        pure_mode = pack_relevant_files and self._is_pure_plugin()
        # console_offset only needed for the original-gluapack gate; pack_before
        # is used by BOTH gates now (pure gate reads pack-file changes too).
        console_offset = 0 if pure_mode else (self._console_size(manifest) if pack_relevant_files else 0)
        pack_before = self._pack_state(manifest) if pack_relevant_files else {}
        try:
            self._apply_rsync(subtrees)
        except subprocess.CalledProcessError as e:
            log(f"rsync 失败({e}) — 还原备份,live 回到干净旧版,不写 done。")
            self.run_logger.event("apply_error", error=str(e), backup_dir=str(backup_dir))
            try:
                self._restore(backup_dir)
            except subprocess.CalledProcessError as re:
                log(f"!! 还原也失败({re}) — 人工介入!备份在 {backup_dir}")
                self.run_logger.event("restore_error", error=str(re), backup_dir=str(backup_dir))
            return  # 不写 done:srcds 将 HOLD_TIMEOUT 后换图(旧码)
        # Gluapack gate is opt-in via manifest flag (gluapack.enabled, default false).
        # When disabled, skip pack/CDN verification entirely and proceed to map change.
        # Projects without the gluapack FastDL CDN pipeline leave it off; gamemodes
        # that ship the gluapack plugin turn it on in policy.yaml.
        gluapack_enabled = bool((manifest.get("gluapack") or {}).get("enabled"))
        if pack_relevant_files and gluapack_enabled:
            if self._is_pure_plugin():
                log("检测到 gluapack_pure — 触发 repack + 等待 CDN 验证。")
                result = self._wait_gluapack_pure(manifest, before_state=pack_before)
            else:
                log("检测到客户端/共享 Lua — 等待 gluapack pack/CDN 验证。")
                console_offset = self._console_size(manifest)
                pack_before = self._pack_state(manifest)
                result = self._wait_gluapack(manifest, console_offset, pack_before)
            self.run_logger.event("gluapack", **result)
            if result.get("status") != "ok":
                log("gluapack 未完成验证 — 还原备份,不写 done。")
                try:
                    self._restore(backup_dir)
                except subprocess.CalledProcessError as re:
                    log(f"!! gluapack 失败后还原也失败({re}) — 人工介入!备份在 {backup_dir}")
                    self.run_logger.event("restore_error", error=str(re), backup_dir=str(backup_dir))
                return
            log(f"gluapack 验证完成 — {result.get('pack_after', 'unknown')}")
        else:
            self.run_logger.event("gluapack", status="pack_not_required", required=False)
        # 成功:删 pending(不再待更新)+ 写 done(放行 srcds)
        self.f_pending.unlink(missing_ok=True)
        self.f_done.write_text(_ts(), encoding="utf-8")
        log(f"合并完成 — done 已写,备份留于 {backup_dir}。")
        self.run_logger.event("apply_finished", result="ok", backup_dir=str(backup_dir))

    def run(self) -> None:
        log(f"启动:root={self.root} shadow={self.shadow} poll={self.poll}s")
        self.run_logger.event("daemon_started", root=str(self.root), shadow=str(self.shadow), poll=self.poll)
        self.flag_dir.mkdir(parents=True, exist_ok=True)
        handled_mtime: float | None = None
        while True:
            try:
                if self.f_ready.exists():
                    m = self.f_ready.stat().st_mtime
                    if self.f_done.exists():
                        pass  # 成功后等 srcds 消费 ready/done
                    elif handled_mtime == m:
                        pass  # 同一 ready 已处理(失败态),不重复 apply,等 srcds 超时清
                    else:
                        self._handle()
                        handled_mtime = m
                else:
                    handled_mtime = None  # ready 消失,复位
            except Exception as e:  # noqa: BLE001 — 守护进程不可因单次异常退出
                log(f"循环异常(已忽略,继续):{e}")
                self.run_logger.event("loop_error", error=str(e))
            time.sleep(self.poll)


def main() -> None:
    ap = argparse.ArgumentParser(description="热更新 apply 守护(prod 本地)")
    ap.add_argument("--root", required=True, help="live garrysmod 根目录")
    ap.add_argument("--shadow", required=True, help="影子暂存目录(stage 推入处)")
    ap.add_argument("--backup-root", required=True, help="应用前备份根目录")
    ap.add_argument("--poll", type=float, default=0.5, help="轮询间隔秒(默认 0.5)")
    ap.add_argument("--keep", type=int, default=2, help="保留备份份数(默认 2;每份含 tfa 武器包 tar.gz ~7.5G,10 份撑爆磁盘)")
    ap.add_argument("--log-dir", type=str, help="运行日志目录(默认: 脚本旁 logs/)")
    args = ap.parse_args()

    daemon = ApplyDaemon(
        root=Path(args.root),
        shadow=Path(args.shadow),
        backup_root=Path(args.backup_root),
        poll=args.poll,
        keep=args.keep,
        log_dir=Path(args.log_dir) if args.log_dir else Path(__file__).resolve().parent.parent / "logs",
    )
    try:
        daemon.run()
    except KeyboardInterrupt:
        log("收到中断,退出。")
        sys.exit(0)


if __name__ == "__main__":
    main()
