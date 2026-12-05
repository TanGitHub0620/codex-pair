#!/usr/bin/env python3
"""Atomic bridge between Antigravity (Gemini) and Codex Desktop App on Windows.

Features:
  - Auto-discovers newest local codex.exe (app-server-daemon / Desktop / PATH).
  - Resolves Codex sessions by UUID, /rename name, title, or unique ID prefix
    from ~/.codex/state_5.sqlite.
  - Hard circuit breakers persisted in <project>/.codex-bridge/state.json:
      * Max rounds cap (refuses dispatch once reached)
      * Busy-thread guard
      * Queued-not-started guard
      * Total timeout & idle timeout (approval/hang safety net)
      * Stagnation detection (zero git diff or repeated identical errors)
  - Triple-layer completion & approval detection:
      1) Instant Codex lifecycle hooks (~/.codex/bridge-events/<session_id>.jsonl)
         for Stop and PermissionRequest events.
      2) Authoritative SQLite store (~/.codex/thread_history_1.sqlite) for
         paginated threads (turn status, error_json, final agentMessage,
         executed commands, file changes).
      3) Legacy rollout-*.jsonl tail fallback (byte-offset tracked).
  - Resumable `wait` subcommand after human approval in Codex Desktop without
    consuming an extra round or double-queueing.
  - Keeps project Git tree spotless via .codex-bridge/.gitignore (`*`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure clean UTF-8 output on Windows consoles / pipes
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


BRIDGE_DIR_NAME = ".codex-bridge"
STATE_FILE_NAME = "state.json"
DEFAULT_TASK_FILE = "task.md"
ROUNDS_DIR_NAME = "rounds"

TERMINAL_TURN_STATUSES = {"completed", "failed", "interrupted"}
SKILL_ROOT = Path(__file__).resolve().parent.parent
TASK_TEMPLATE_PATH = SKILL_ROOT / "resources" / "task_template.md"


# ---------------------------------------------------------------------------
# Path & SQLite Utilities
# ---------------------------------------------------------------------------


def codex_home() -> Path:
    env_home = os.environ.get("CODEX_HOME")
    return Path(env_home) if env_home else (Path.home() / ".codex")


def normalize_win_path(raw: str | None) -> str:
    if not raw:
        return ""
    s = raw.strip()
    if s.startswith("\\\\?\\"):
        s = s[4:]
    try:
        return str(Path(s).resolve())
    except Exception:
        return os.path.normpath(s)


def same_path(a: str | Path, b: str | Path) -> bool:
    na = normalize_win_path(str(a)).rstrip("\\/").lower()
    nb = normalize_win_path(str(b)).rstrip("\\/").lower()
    return bool(na and nb and na == nb)


def safe_session_filename(session_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", session_id.strip())
    return cleaned or "_unknown"


def hook_event_path(thread_id: str) -> Path:
    return codex_home() / "bridge-events" / f"{safe_session_filename(thread_id)}.jsonl"


def query_sqlite_ro(
    db_path: Path, sql: str, params: tuple[Any, ...] = (), retries: int = 5
) -> list[sqlite3.Row]:
    if not db_path.exists():
        return []
    uri = f"file:{db_path.as_posix()}?mode=ro"
    last_err: Exception | None = None
    for attempt in range(retries):
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(uri, uri=True, timeout=3.0)
            con.row_factory = sqlite3.Row
            cur = con.execute(sql, params)
            rows = cur.fetchall()
            return rows
        except sqlite3.OperationalError as exc:
            last_err = exc
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                time.sleep(0.15 * (attempt + 1))
                continue
            raise
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    if last_err:
        raise last_err
    return []


def parse_semver_key(path: Path) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(path))]
    return tuple(nums) if nums else (0,)


def discover_codex_exe() -> str | None:
    # 1. Explicit env override
    env_exe = os.environ.get("CODEX_BRIDGE_EXE")
    if env_exe and Path(env_exe).is_file():
        return env_exe

    # 2. App-server daemon releases (matches running Codex Desktop daemon)
    releases_dir = codex_home() / "packages" / "app-server-daemon" / "releases"
    if releases_dir.is_dir():
        candidates = list(releases_dir.glob("*/bin/codex.exe"))
        if candidates:
            candidates.sort(key=lambda p: (parse_semver_key(p), p.stat().st_mtime), reverse=True)
            return str(candidates[0])

    # 3. CODEX_CLI_PATH inside ~/.codex/config.toml
    cfg_path = codex_home() / "config.toml"
    if cfg_path.is_file():
        try:
            text = cfg_path.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"CODEX_CLI_PATH\s*=\s*['\"]([^'\"]+codex\.exe)['\"]", text)
            if m:
                candidate = m.group(1).replace("\\\\", "\\")
                if Path(candidate).is_file():
                    return candidate
        except Exception:
            pass

    # 4. WindowsApps OpenAI.Codex package
    winapps = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WindowsApps"
    if winapps.is_dir():
        try:
            candidates = list(winapps.glob("OpenAI.Codex_*/app/resources/codex.exe"))
            if candidates:
                candidates.sort(key=lambda p: (parse_semver_key(p), p.stat().st_mtime), reverse=True)
                return str(candidates[0])
        except PermissionError:
            pass

    # 5. PATH fallback
    for name in ("codex.exe", "codex"):
        found = shutil.which(name)
        if found:
            return found

    return None


# ---------------------------------------------------------------------------
# Codex Thread & History Readers
# ---------------------------------------------------------------------------


def state_db_path() -> Path:
    return codex_home() / "state_5.sqlite"


def history_db_path() -> Path:
    return codex_home() / "thread_history_1.sqlite"


def queue_db_path() -> Path:
    return codex_home() / "queue_1.sqlite"


def list_codex_threads(limit: int = 20, include_archived: bool = False) -> list[dict[str, Any]]:
    where = "" if include_archived else "WHERE archived = 0"
    rows = query_sqlite_ro(
        state_db_path(),
        f"""
        SELECT id, name, title, cwd, rollout_path, history_mode, archived, updated_at
        FROM threads
        {where}
        ORDER BY updated_at DESC
        LIMIT ?
        """,
        (limit,),
    )
    results: list[dict[str, Any]] = []
    for r in rows:
        latest = get_latest_turn(r["id"])
        results.append(
            {
                "id": r["id"],
                "name": r["name"] or "",
                "title": (r["title"] or "").replace("\r", " ").replace("\n", " ")[:120],
                "cwd": normalize_win_path(r["cwd"]),
                "rollout_path": normalize_win_path(r["rollout_path"]),
                "history_mode": r["history_mode"],
                "archived": bool(r["archived"]),
                "updated_at": r["updated_at"],
                "latest_turn_status": latest["status"] if latest else "none",
            }
        )
    return results


def resolve_thread(identifier: str) -> dict[str, Any]:
    ident = identifier.strip()
    if not ident:
        raise ValueError("Thread identifier cannot be empty.")

    # 1. Exact UUID match
    rows = query_sqlite_ro(
        state_db_path(),
        """
        SELECT id, name, title, cwd, rollout_path, history_mode, archived, updated_at
        FROM threads WHERE id = ?
        """,
        (ident,),
    )
    if rows:
        return _row_to_thread(rows[0])

    # 2. Exact /rename name match
    rows = query_sqlite_ro(
        state_db_path(),
        """
        SELECT id, name, title, cwd, rollout_path, history_mode, archived, updated_at
        FROM threads WHERE name = ?
        ORDER BY archived ASC, updated_at DESC
        """,
        (ident,),
    )
    if rows:
        return _row_to_thread(rows[0])

    # 3. Exact title match
    rows = query_sqlite_ro(
        state_db_path(),
        """
        SELECT id, name, title, cwd, rollout_path, history_mode, archived, updated_at
        FROM threads WHERE title = ?
        ORDER BY archived ASC, updated_at DESC
        """,
        (ident,),
    )
    if rows:
        return _row_to_thread(rows[0])

    # 4. Unique UUID prefix match (min 6 chars)
    if len(ident) >= 6:
        rows = query_sqlite_ro(
            state_db_path(),
            """
            SELECT id, name, title, cwd, rollout_path, history_mode, archived, updated_at
            FROM threads WHERE id LIKE ?
            ORDER BY archived ASC, updated_at DESC
            """,
            (f"{ident}%",),
        )
        if len(rows) == 1:
            return _row_to_thread(rows[0])
        if len(rows) > 1:
            choices = ", ".join(f"{r['id']} ({r['name'] or r['title']})" for r in rows[:5])
            raise ValueError(f"Ambiguous thread prefix '{ident}'. Candidates: {choices}")

    # 5. Substring match on name/title (only if unique among non-archived)
    rows = query_sqlite_ro(
        state_db_path(),
        """
        SELECT id, name, title, cwd, rollout_path, history_mode, archived, updated_at
        FROM threads
        WHERE archived = 0 AND (name LIKE ? OR title LIKE ?)
        ORDER BY updated_at DESC
        """,
        (f"%{ident}%", f"%{ident}%"),
    )
    if len(rows) == 1:
        return _row_to_thread(rows[0])
    if len(rows) > 1:
        choices = "\n  - ".join(
            f"{r['id']} | name={r['name'] or '-'} | title={r['title'] or '-'}"
            for r in rows[:6]
        )
        raise ValueError(
            f"Multiple threads matched '{ident}'. Use exact UUID or /rename name:\n  - {choices}"
        )

    raise ValueError(
        f"Codex thread '{ident}' not found in {state_db_path()}. Run `codex_bridge.py list` to inspect available threads."
    )


def _row_to_thread(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": r["id"],
        "name": r["name"] or "",
        "title": r["title"] or "",
        "cwd": normalize_win_path(r["cwd"]),
        "rollout_path": normalize_win_path(r["rollout_path"]),
        "history_mode": r["history_mode"],
        "archived": bool(r["archived"]),
        "updated_at": r["updated_at"],
    }


def get_thread_turns(thread_id: str) -> list[dict[str, Any]]:
    rows = query_sqlite_ro(
        history_db_path(),
        """
        SELECT thread_id, turn_id, rollout_ordinal, status, error_json,
               started_at, completed_at, duration_ms,
               first_user_item_id, final_agent_item_id
        FROM thread_turns
        WHERE thread_id = ?
        ORDER BY rollout_ordinal ASC, COALESCE(started_at, 0) ASC
        """,
        (thread_id,),
    )
    return [dict(r) for r in rows]


def get_latest_turn(thread_id: str) -> dict[str, Any] | None:
    rows = query_sqlite_ro(
        history_db_path(),
        """
        SELECT thread_id, turn_id, rollout_ordinal, status, error_json,
               started_at, completed_at, duration_ms,
               first_user_item_id, final_agent_item_id
        FROM thread_turns
        WHERE thread_id = ?
        ORDER BY rollout_ordinal DESC, COALESCE(started_at, 0) DESC
        LIMIT 1
        """,
        (thread_id,),
    )
    return dict(rows[0]) if rows else None


def get_turn_activity_signature(thread_id: str, turn_id: str) -> tuple[int, int]:
    rows = query_sqlite_ro(
        history_db_path(),
        """
        SELECT COUNT(*) AS cnt, COALESCE(MAX(created_at_ms), 0) AS max_ts
        FROM thread_items
        WHERE thread_id = ? AND turn_id = ?
        """,
        (thread_id, turn_id),
    )
    if not rows:
        return (0, 0)
    return (int(rows[0]["cnt"]), int(rows[0]["max_ts"]))


def get_queued_items_count(thread_id: str) -> int:
    rows = query_sqlite_ro(
        queue_db_path(),
        "SELECT COUNT(*) AS cnt FROM queued_items WHERE thread_id = ?",
        (thread_id,),
    )
    return int(rows[0]["cnt"]) if rows else 0


def extract_turn_details(thread_id: str, turn: dict[str, Any]) -> dict[str, Any]:
    turn_id = turn["turn_id"]
    final_msg = ""
    commands: list[dict[str, Any]] = []
    file_changes: list[str] = []

    rows = query_sqlite_ro(
        history_db_path(),
        """
        SELECT item_id, item_type, item_json, rollout_ordinal
        FROM thread_items
        WHERE thread_id = ? AND turn_id = ?
        ORDER BY rollout_ordinal ASC, created_at_ms ASC
        """,
        (thread_id, turn_id),
    )

    final_item_id = turn.get("final_agent_item_id")
    fallback_agent_msgs: list[str] = []

    for r in rows:
        itype = r["item_type"]
        try:
            data = json.loads(r["item_json"])
        except Exception:
            continue

        if itype == "agentMessage":
            text = (data.get("text") or "").strip()
            if text:
                if final_item_id and r["item_id"] == final_item_id:
                    final_msg = text
                fallback_agent_msgs.append(text)
        elif itype == "commandExecution":
            cmd = str(data.get("command") or "").strip()
            # Shorten Codex Desktop's verbose bundled pwsh.exe/powershell.exe prefix
            cmd = re.sub(
                r'^"[^"]*?(?:pwsh|powershell|cmd)\.exe"\s*',
                lambda m: Path(m.group(0).strip().strip('"')).stem + " ",
                cmd,
                flags=re.IGNORECASE,
            )
            cmd = re.sub(r"\s*[\r\n]+\s*", " ; ", cmd).strip()
            if len(cmd) > 180:
                cmd = cmd[:180] + "..."
            commands.append(
                {
                    "command": cmd,
                    "exit_code": data.get("exitCode"),
                    "status": data.get("status"),
                    "duration_ms": data.get("durationMs"),
                }
            )
        elif itype == "fileChange":
            changes = data.get("changes")
            if isinstance(changes, list):
                for ch in changes:
                    if isinstance(ch, dict):
                        p = ch.get("path") or ch.get("file") or ch.get("target")
                        kind = ch.get("kind") or ch.get("type") or "modified"
                        if p:
                            file_changes.append(f"{kind}: {p}")
            elif isinstance(changes, dict):
                for p in changes.keys():
                    file_changes.append(str(p))

    if not final_msg and fallback_agent_msgs:
        final_msg = fallback_agent_msgs[-1]

    error_info = None
    if turn.get("error_json"):
        try:
            error_info = json.loads(turn["error_json"])
        except Exception:
            error_info = {"raw": str(turn["error_json"])}

    return {
        "turn_id": turn_id,
        "status": turn["status"],
        "duration_ms": turn.get("duration_ms"),
        "error": error_info,
        "final_message": final_msg,
        "commands": commands[:20],
        "commands_total": len(commands),
        "file_changes": sorted(set(file_changes))[:30],
    }


# ---------------------------------------------------------------------------
# Hook & Legacy Rollout Readers
# ---------------------------------------------------------------------------


def file_size_or_zero(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def read_jsonl_since(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    if not path.is_file():
        return ([], offset)
    events: list[dict[str, Any]] = []
    try:
        size = path.stat().st_size
        if size < offset:
            offset = 0
        if size == offset:
            return ([], offset)
        with path.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
        last_nl = chunk.rfind(b"\n")
        if last_nl == -1:
            return ([], offset)
        complete = chunk[: last_nl + 1]
        new_offset = offset + len(complete)
        for line in complete.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    events.append(obj)
            except json.JSONDecodeError:
                continue
        return (events, new_offset)
    except OSError:
        return ([], offset)


def check_legacy_rollout_complete(
    rollout_path_str: str, offset: int
) -> tuple[dict[str, Any] | None, int]:
    if not rollout_path_str:
        return (None, offset)
    p = Path(rollout_path_str)
    if not p.is_file() or p.suffix == ".zst":
        return (None, offset)
    events, new_offset = read_jsonl_since(p, offset)
    for ev in events:
        if ev.get("type") == "event_msg":
            payload = ev.get("payload")
            if isinstance(payload, dict) and payload.get("type") == "task_complete":
                return (payload, new_offset)
    return (None, new_offset)


# ---------------------------------------------------------------------------
# Git / Workspace Ground-Truth Snapshot
# ---------------------------------------------------------------------------

FS_IGNORE_DIRS = {
    ".git",
    BRIDGE_DIR_NAME,
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    ".cache",
}


def discover_git_exe() -> str | None:
    found = shutil.which("git")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files (x86)\Git\cmd\git.exe",
        str(Path.home() / "AppData" / "Local" / "Programs" / "Git" / "cmd" / "git.exe"),
        str(Path.home() / "scoop" / "shims" / "git.exe"),
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def _run_git(project_dir: Path, args: list[str], timeout: int = 15) -> tuple[int, str]:
    git_exe = discover_git_exe()
    if not git_exe:
        return (1, "")
    try:
        proc = subprocess.run(
            [git_exe, *args],
            cwd=str(project_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return (proc.returncode, proc.stdout.strip())
    except Exception:
        return (1, "")


def _fs_workspace_snapshot(project_dir: Path, max_files: int = 5000) -> dict[str, Any]:
    files: dict[str, list[int]] = {}
    truncated = False
    count = 0
    for root, dirs, filenames in os.walk(project_dir):
        dirs[:] = sorted(d for d in dirs if d not in FS_IGNORE_DIRS)
        for fn in sorted(filenames):
            full = Path(root) / fn
            try:
                rel = full.relative_to(project_dir).as_posix()
                st = full.stat()
                files[rel] = [st.st_size, st.st_mtime_ns]
            except OSError:
                continue
            count += 1
            if count >= max_files:
                truncated = True
                break
        if truncated:
            break

    hasher = hashlib.sha256()
    for rel in sorted(files.keys()):
        sz, mt = files[rel]
        hasher.update(f"{rel}:{sz}:{mt}\n".encode("utf-8"))

    return {
        "is_git": False,
        "head": "",
        "branch": "",
        "status_short": "",
        "diff_stat": "",
        "fingerprint": hasher.hexdigest(),
        "files": files,
        "files_scanned": count,
        "truncated": truncated,
    }


def diff_fs_snapshots(
    before: dict[str, Any], after: dict[str, Any]
) -> dict[str, list[str]]:
    b_files = before.get("files") or {}
    a_files = after.get("files") or {}
    added = sorted(k for k in a_files if k not in b_files)
    deleted = sorted(k for k in b_files if k not in a_files)
    modified = sorted(k for k in a_files if k in b_files and a_files[k] != b_files[k])
    return {
        "added": added[:30],
        "modified": modified[:30],
        "deleted": deleted[:30],
    }


def git_snapshot(project_dir: Path) -> dict[str, Any]:
    rc, inside = _run_git(project_dir, ["rev-parse", "--is-inside-work-tree"])
    if rc != 0 or inside.lower() != "true":
        return _fs_workspace_snapshot(project_dir)

    _, head = _run_git(project_dir, ["rev-parse", "--short", "HEAD"])
    _, branch = _run_git(project_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
    _, status_short = _run_git(project_dir, ["status", "--short"])
    _, diff_unstaged_stat = _run_git(project_dir, ["diff", "--stat"])
    _, diff_staged_stat = _run_git(project_dir, ["diff", "--cached", "--stat"])
    _, diff_unstaged = _run_git(project_dir, ["diff"])
    _, diff_staged = _run_git(project_dir, ["diff", "--cached"])
    _, untracked = _run_git(project_dir, ["ls-files", "--others", "--exclude-standard"])

    # Fingerprint covers HEAD, staged/unstaged diffs, and untracked files (size + mtime_ns)
    hasher = hashlib.sha256()
    hasher.update(head.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(status_short.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(diff_unstaged.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(diff_staged.encode("utf-8"))
    for rel in sorted(untracked.splitlines()):
        rel = rel.strip()
        if not rel or rel.startswith(BRIDGE_DIR_NAME):
            continue
        p = project_dir / rel
        try:
            st = p.stat()
            hasher.update(f"\0{rel}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8"))
        except OSError:
            hasher.update(f"\0{rel}:missing".encode("utf-8"))

    stat_parts = []
    if diff_unstaged_stat:
        stat_parts.append(diff_unstaged_stat)
    if diff_staged_stat:
        stat_parts.append("[staged]\n" + diff_staged_stat)

    return {
        "is_git": True,
        "head": head,
        "branch": branch,
        "status_short": status_short,
        "diff_stat": "\n".join(stat_parts),
        "fingerprint": hasher.hexdigest(),
    }


# ---------------------------------------------------------------------------
# Project Bridge State Management
# ---------------------------------------------------------------------------


def bridge_dir(project_dir: Path) -> Path:
    return project_dir / BRIDGE_DIR_NAME


def state_file(project_dir: Path) -> Path:
    return bridge_dir(project_dir) / STATE_FILE_NAME


def ensure_bridge_dir(project_dir: Path) -> Path:
    bdir = bridge_dir(project_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / ROUNDS_DIR_NAME).mkdir(parents=True, exist_ok=True)
    gitignore = bdir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("# Keep bridge state and task specs out of Git\n*\n", encoding="utf-8")
    return bdir


def load_state(project_dir: Path) -> dict[str, Any]:
    sf = state_file(project_dir)
    if not sf.is_file():
        raise FileNotFoundError(
            f"Bridge not initialized in {project_dir}. Run `codex_bridge.py bind --thread <ID_OR_NAME> --project \"{project_dir}\"` first."
        )
    return json.loads(sf.read_text(encoding="utf-8-sig"))


def save_state(project_dir: Path, state: dict[str, Any]) -> None:
    ensure_bridge_dir(project_dir)
    sf = state_file(project_dir)
    tmp = sf.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(sf)


def hooks_installed() -> bool:
    hp = codex_home() / "hooks.json"
    if not hp.is_file():
        return False
    try:
        data = json.loads(hp.read_text(encoding="utf-8-sig"))
        hooks = data.get("hooks", {})
        return "Stop" in hooks and "PermissionRequest" in hooks
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Report Formatting
# ---------------------------------------------------------------------------


def trim_text(text: str, max_chars: int = 3500) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]"


def build_error_signature(details: dict[str, Any]) -> str:
    parts: list[str] = []
    if details.get("error"):
        err = details["error"]
        if isinstance(err, dict):
            parts.append(str(err.get("codexErrorInfo") or err.get("message") or err)[:200])
        else:
            parts.append(str(err)[:200])
    failed_cmds = [
        f"{c.get('command')}:{c.get('exit_code')}"
        for c in details.get("commands", [])
        if c.get("exit_code") not in (None, 0)
    ]
    if failed_cmds:
        parts.extend(failed_cmds[:5])
    if not parts:
        return ""
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def emit_report(report: dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    lines: list[str] = []
    lines.append("=== CODEX BRIDGE REPORT ===")
    lines.append(f"STATUS: {report['status']}")
    lines.append(f"ROUND: {report.get('round', '?')}/{report.get('max_rounds', '?')}")
    lines.append(
        f"THREAD: {report.get('thread_id', '')}"
        + (f" ({report.get('thread_name')})" if report.get("thread_name") else "")
    )
    if report.get("turn_id"):
        lines.append(f"TURN_ID: {report['turn_id']}")
    if report.get("duration_sec") is not None:
        lines.append(f"DURATION_SEC: {report['duration_sec']}")
    if report.get("signal_source"):
        lines.append(f"SIGNAL_SOURCE: {report['signal_source']}")
    if report.get("code_changed") is not None:
        lines.append(f"CODE_CHANGED: {report['code_changed']}")

    if report.get("alerts"):
        lines.append("\n--- ALERTS / CIRCUIT BREAKER ---")
        for a in report["alerts"]:
            lines.append(f"- {a}")

    if report.get("permission_request"):
        pr = report["permission_request"]
        lines.append("\n--- PERMISSION REQUEST ---")
        lines.append(f"tool_name: {pr.get('tool_name')}")
        lines.append(f"tool_input: {pr.get('tool_input')}")

    if report.get("error"):
        lines.append("\n--- CODEX ERROR ---")
        lines.append(json.dumps(report["error"], ensure_ascii=False))

    if report.get("final_message"):
        lines.append("\n--- CODEX FINAL MESSAGE ---")
        lines.append(trim_text(report["final_message"], 3500))

    cmds = report.get("commands") or []
    if cmds:
        lines.append(
            f"\n--- COMMANDS EXECUTED ({len(cmds)}/{report.get('commands_total', len(cmds))}) ---"
        )
        for c in cmds:
            ec = c.get("exit_code")
            dur = c.get("duration_ms")
            dur_s = f"{dur}ms" if dur is not None else "-"
            lines.append(f"- [exit={ec} | {dur_s}] {c.get('command')}")

    git_after = report.get("git_after") or {}
    if git_after.get("is_git"):
        lines.append("\n--- GIT GROUND TRUTH ---")
        lines.append(f"branch: {git_after.get('branch')} @ {git_after.get('head')}")
        if git_after.get("status_short"):
            lines.append("status:")
            lines.append(trim_text(git_after["status_short"], 1500))
        else:
            lines.append("status: (clean working tree)")
        if git_after.get("diff_stat"):
            lines.append("diff --stat:")
            lines.append(trim_text(git_after["diff_stat"], 1500))
    elif report.get("fs_changes"):
        fsc = report["fs_changes"]
        lines.append("\n--- WORKSPACE FILE CHANGES (non-git snapshot) ---")
        if not (fsc.get("added") or fsc.get("modified") or fsc.get("deleted")):
            lines.append("(no file changes detected)")
        else:
            if fsc.get("added"):
                lines.append("added: " + ", ".join(fsc["added"]))
            if fsc.get("modified"):
                lines.append("modified: " + ", ".join(fsc["modified"]))
            if fsc.get("deleted"):
                lines.append("deleted: " + ", ".join(fsc["deleted"]))

    if report.get("next_step_hint"):
        lines.append("\n--- NEXT STEP HINT ---")
        lines.append(report["next_step_hint"])

    print("\n".join(lines))


# ---------------------------------------------------------------------------
# Wait Engine (Shared by `run` and `wait`)
# ---------------------------------------------------------------------------


def wait_for_turn_outcome(
    project_dir: Path,
    state: dict[str, Any],
    pending: dict[str, Any],
    timeout_sec: int,
    idle_timeout_sec: int,
    queue_start_timeout_sec: int,
    as_json: bool = False,
) -> int:
    thread_id = state["thread_id"]
    thread_name = state.get("thread_name", "")
    baseline_turn_ids = set(pending.get("baseline_turn_ids", []))
    target_turn_id: str | None = pending.get("pending_turn_id")
    hook_offset = int(pending.get("hook_offset", 0))
    rollout_offset = int(pending.get("rollout_offset", 0))
    rollout_path_str = pending.get("rollout_path", "")
    baseline_git = pending.get("baseline_git", {})
    round_num = int(pending.get("round", state.get("round", 0)))
    max_rounds = int(state.get("max_rounds", 5))

    hpath = hook_event_path(thread_id)
    start_ts = time.time()
    last_activity_ts = start_ts
    last_item_sig = (-1, -1)
    hook_stop_seen_ts: float | None = None
    hook_stop_payload: dict[str, Any] | None = None
    permission_grace_event: dict[str, Any] | None = None
    permission_grace_ts: float | None = None

    def _find_new_turn() -> dict[str, Any] | None:
        turns = get_thread_turns(thread_id)
        if target_turn_id:
            for t in turns:
                if t["turn_id"] == target_turn_id:
                    return t
        new_turns = [t for t in turns if t["turn_id"] not in baseline_turn_ids]
        return new_turns[-1] if new_turns else None

    def _finalize(
        status: str,
        exit_code: int,
        signal_source: str,
        details: dict[str, Any] | None = None,
        alerts: list[str] | None = None,
        permission_request: dict[str, Any] | None = None,
        next_step_hint: str = "",
        keep_pending: bool = False,
    ) -> int:
        details = details or {}
        alerts = list(alerts or [])
        git_after = git_snapshot(project_dir)
        code_changed: bool | None = None
        fs_changes: dict[str, list[str]] | None = None
        if baseline_git.get("fingerprint") and git_after.get("fingerprint"):
            code_changed = baseline_git.get("fingerprint") != git_after.get("fingerprint")
        if not git_after.get("is_git") and not baseline_git.get("is_git"):
            fs_changes = diff_fs_snapshots(baseline_git, git_after)
        # Drop large raw file map before persisting reports
        git_after_compact = {k: v for k, v in git_after.items() if k != "files"}

        if keep_pending:
            pending["pending_turn_id"] = target_turn_id
            pending["hook_offset"] = hook_offset
            pending["rollout_offset"] = rollout_offset
            state["pending_run"] = pending
        else:
            state["pending_run"] = None
            # Update stagnation circuit breaker only on terminal turn completion
            if status in ("COMPLETED", "CODEX_FAILED", "CODEX_INTERRUPTED"):
                err_sig = build_error_signature(details)
                same_err = bool(err_sig and err_sig == state.get("last_error_sig"))
                no_change = code_changed is False
                if no_change or same_err:
                    state["stagnant_rounds"] = int(state.get("stagnant_rounds", 0)) + 1
                else:
                    state["stagnant_rounds"] = 0
                state["last_error_sig"] = err_sig
                state["last_diff_hash"] = git_after.get("fingerprint", "")
                state["last_turn_id"] = details.get("turn_id") or target_turn_id

                stagnant_limit = int(state.get("stagnant_limit", 2))
                if state["stagnant_rounds"] >= stagnant_limit:
                    alerts.append(
                        f"STAGNATION_DETECTED: {state['stagnant_rounds']} consecutive rounds "
                        f"had zero code change or repeated identical errors (limit={stagnant_limit}). "
                        "Stop auto-looping and consult the user."
                    )
                    if exit_code == 0:
                        exit_code = 2
                if round_num >= max_rounds:
                    alerts.append(
                        f"MAX_ROUNDS_REACHED ({round_num}/{max_rounds}): Hard cap reached. "
                        "Inspect results; run `reset` only after human confirmation."
                    )

            history = list(state.get("history", []))
            history.append(
                {
                    "round": round_num,
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "status": status,
                    "turn_id": details.get("turn_id") or target_turn_id,
                    "code_changed": code_changed,
                    "duration_sec": round(time.time() - start_ts, 1),
                }
            )
            state["history"] = history[-20:]

        save_state(project_dir, state)

        report = {
            "status": status,
            "round": round_num,
            "max_rounds": max_rounds,
            "thread_id": thread_id,
            "thread_name": thread_name,
            "turn_id": details.get("turn_id") or target_turn_id,
            "duration_sec": round(time.time() - start_ts, 1),
            "signal_source": signal_source,
            "code_changed": code_changed,
            "alerts": alerts,
            "permission_request": permission_request,
            "error": details.get("error"),
            "final_message": details.get("final_message", ""),
            "commands": details.get("commands", []),
            "commands_total": details.get("commands_total", 0),
            "file_changes": details.get("file_changes", []),
            "git_after": git_after_compact,
            "fs_changes": fs_changes,
            "next_step_hint": next_step_hint,
        }

        # Persist round archive
        try:
            rfile = (
                bridge_dir(project_dir)
                / ROUNDS_DIR_NAME
                / f"round_{round_num:02d}_report.json"
            )
            rfile.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except OSError:
            pass

        emit_report(report, as_json=as_json)
        return exit_code

    while True:
        now = time.time()
        elapsed = now - start_ts

        # 1. Read new Codex lifecycle hook events
        hook_events, hook_offset = read_jsonl_since(hpath, hook_offset)
        for ev in hook_events:
            last_activity_ts = now
            ev_name = str(ev.get("event") or "").lower()
            ev_turn = ev.get("turn_id")
            if ev_turn and not target_turn_id and ev_turn not in baseline_turn_ids:
                target_turn_id = str(ev_turn)

            if "permissionrequest" in ev_name or "permission_request" in ev_name:
                permission_grace_event = ev
                permission_grace_ts = now
            elif ev_name == "stop":
                permission_grace_event = None
                permission_grace_ts = None
                hook_stop_seen_ts = now
                hook_stop_payload = ev

        # 2. Check authoritative SQLite turn state
        turn = _find_new_turn()
        if turn is not None:
            if target_turn_id != turn["turn_id"]:
                target_turn_id = turn["turn_id"]
                last_activity_ts = now

            item_sig = get_turn_activity_signature(thread_id, turn["turn_id"])
            if item_sig != last_item_sig:
                last_item_sig = item_sig
                last_activity_ts = now
                # If new items arrived AFTER permission_grace_ts, user/guardian already approved!
                if permission_grace_ts and (now - permission_grace_ts) > 0.5:
                    permission_grace_event = None
                    permission_grace_ts = None

            t_status = turn["status"]
            if t_status in TERMINAL_TURN_STATUSES:
                details = extract_turn_details(thread_id, turn)
                src = "hook+sqlite" if hook_stop_seen_ts else "sqlite"
                if t_status == "completed":
                    return _finalize(
                        status="COMPLETED",
                        exit_code=0,
                        signal_source=src,
                        details=details,
                        next_step_hint=(
                            "Independently inspect `git diff` and run verification commands before "
                            "closing or preparing the next round's task.md."
                        ),
                    )
                if t_status == "failed":
                    return _finalize(
                        status="CODEX_FAILED",
                        exit_code=4,
                        signal_source=src,
                        details=details,
                        alerts=["Codex turn ended with status=failed. Check CODEX ERROR before retrying."],
                        next_step_hint="Inspect CODEX ERROR (e.g. quota/network/runtime) and notify the user if manual intervention is required.",
                    )
                return _finalize(
                    status="CODEX_INTERRUPTED",
                    exit_code=4,
                    signal_source=src,
                    details=details,
                    alerts=["Codex turn was interrupted (likely manually stopped in Desktop UI)."],
                    next_step_hint="Ask the user whether to continue or revise task.md.",
                )

        # 3. If Stop hook fired and SQLite hasn't reflected terminal status after 3s, finalize via hook
        if hook_stop_seen_ts and (now - hook_stop_seen_ts) >= 3.0:
            details = {
                "turn_id": (hook_stop_payload or {}).get("turn_id") or target_turn_id,
                "status": "completed",
                "final_message": (hook_stop_payload or {}).get("last_assistant_message") or "",
                "commands": [],
                "commands_total": 0,
            }
            return _finalize(
                status="COMPLETED",
                exit_code=0,
                signal_source="hook",
                details=details,
                next_step_hint="Stop hook fired; independently inspect `git diff` and run verification commands.",
            )

        # 4. If PermissionRequest fired and still waiting after 2.5s grace period -> wake Antigravity immediately!
        if permission_grace_event and permission_grace_ts and (now - permission_grace_ts) >= 2.5:
            return _finalize(
                status="NEED_HUMAN_APPROVAL",
                exit_code=3,
                signal_source="hook:PermissionRequest",
                permission_request={
                    "tool_name": permission_grace_event.get("tool_name"),
                    "tool_input": permission_grace_event.get("tool_input"),
                    "turn_id": permission_grace_event.get("turn_id") or target_turn_id,
                },
                alerts=[
                    "Codex Desktop is waiting for human permission approval in the right pane."
                ],
                next_step_hint=(
                    "Notify the user to approve/reject the prompt in Codex Desktop. "
                    "Once approved, run `codex_bridge.py wait` (do NOT run `run` again) to resume waiting on this same round."
                ),
                keep_pending=True,
            )

        # 5. Legacy rollout fallback (only if SQLite has no new turn yet)
        if turn is None and rollout_path_str:
            legacy_payload, rollout_offset = check_legacy_rollout_complete(
                rollout_path_str, rollout_offset
            )
            if legacy_payload is not None:
                err = legacy_payload.get("error")
                details = {
                    "turn_id": legacy_payload.get("turn_id"),
                    "status": "failed" if err else "completed",
                    "error": err,
                    "final_message": legacy_payload.get("last_agent_message") or "",
                    "commands": [],
                    "commands_total": 0,
                }
                return _finalize(
                    status="CODEX_FAILED" if err else "COMPLETED",
                    exit_code=4 if err else 0,
                    signal_source="legacy-rollout",
                    details=details,
                    next_step_hint="Independently inspect `git diff` and run verification commands.",
                )

        # 6. Guard: queued message never picked up by Codex Desktop/daemon
        if turn is None and not hook_stop_seen_ts and elapsed >= queue_start_timeout_sec:
            q_cnt = get_queued_items_count(thread_id)
            return _finalize(
                status="QUEUED_NOT_STARTED",
                exit_code=3,
                signal_source="queue-guard",
                alerts=[
                    f"No new turn started within {queue_start_timeout_sec}s (queued_items={q_cnt}). "
                    "Check if Codex Desktop is open, logged in, or paused on an earlier prompt."
                ],
                next_step_hint=(
                    "Ask the user to check Codex Desktop. Once Codex starts running the queued prompt, "
                    "run `codex_bridge.py wait` to resume tracking without sending a duplicate message."
                ),
                keep_pending=True,
            )

        # 7. Guard: idle timeout while turn is inProgress (safety net if hooks aren't trusted yet)
        idle_elapsed = now - last_activity_ts
        if turn is not None and idle_elapsed >= idle_timeout_sec:
            return _finalize(
                status="IDLE_TIMEOUT",
                exit_code=3,
                signal_source="idle-guard",
                alerts=[
                    f"Turn {target_turn_id} has been inProgress with no new items/events for {int(idle_elapsed)}s. "
                    "Codex may be waiting on a permission approval popup or hung command."
                ],
                next_step_hint=(
                    "Ask the user to inspect the Codex Desktop pane. After resolving/approving, "
                    "run `codex_bridge.py wait` to resume monitoring this round."
                ),
                keep_pending=True,
            )

        # 8. Guard: total timeout
        if elapsed >= timeout_sec:
            return _finalize(
                status="TIMEOUT",
                exit_code=3,
                signal_source="timeout-guard",
                alerts=[f"Exceeded total wait timeout of {timeout_sec}s."],
                next_step_hint=(
                    "Check Codex Desktop progress. Run `codex_bridge.py wait` to keep waiting "
                    "if Codex is still legitimately working."
                ),
                keep_pending=True,
            )

        time.sleep(1.0)


# ---------------------------------------------------------------------------
# CLI Subcommands
# ---------------------------------------------------------------------------


def cmd_list(args: argparse.Namespace) -> int:
    threads = list_codex_threads(limit=args.limit, include_archived=args.all)
    if args.cwd:
        target = normalize_win_path(args.cwd)
        threads = [t for t in threads if same_path(t["cwd"], target)]

    if args.json:
        print(json.dumps(threads, ensure_ascii=False, indent=2))
        return 0

    if not threads:
        print("No matching Codex threads found.")
        return 0

    print(f"{'ID':38}  {'STATUS':11}  {'NAME / TITLE':28}  CWD")
    print("-" * 115)
    for t in threads:
        label = t["name"] or t["title"] or "(unnamed)"
        if len(label) > 26:
            label = label[:23] + "..."
        print(f"{t['id']:38}  {t['latest_turn_status']:11}  {label:28}  {t['cwd']}")
    return 0


def cmd_bind(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    if not project_dir.is_dir():
        print(f"ERROR: Project directory does not exist: {project_dir}", file=sys.stderr)
        return 1

    try:
        thread = resolve_thread(args.thread)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    bdir = ensure_bridge_dir(project_dir)
    task_path = bdir / DEFAULT_TASK_FILE
    if not task_path.exists():
        if TASK_TEMPLATE_PATH.is_file():
            tmpl = TASK_TEMPLATE_PATH.read_text(encoding="utf-8").replace("{{ROUND}}", "1")
            task_path.write_text(tmpl, encoding="utf-8")
        else:
            task_path.write_text("# Codex 任务单\n\n## 目标\n-\n", encoding="utf-8")

    state = {
        "thread_id": thread["id"],
        "thread_name": thread["name"] or thread["title"],
        "thread_cwd": thread["cwd"],
        "rollout_path": thread["rollout_path"],
        "project_dir": str(project_dir),
        "round": 0,
        "max_rounds": args.max_rounds,
        "timeout_sec": args.timeout,
        "idle_timeout_sec": args.idle_timeout,
        "queue_start_timeout_sec": args.queue_start_timeout,
        "stagnant_limit": args.stagnant_limit,
        "stagnant_rounds": 0,
        "last_diff_hash": "",
        "last_error_sig": "",
        "last_turn_id": None,
        "pending_run": None,
        "history": [],
        "bound_at": datetime.now(timezone.utc).isoformat(),
    }
    save_state(project_dir, state)

    codex_exe = discover_codex_exe()
    print("=== CODEX BRIDGE BOUND ===")
    print(f"project_dir : {project_dir}")
    print(f"thread_id   : {thread['id']}")
    print(f"thread_name : {state['thread_name']}")
    print(f"thread_cwd  : {thread['cwd']}")
    print(f"max_rounds  : {args.max_rounds}")
    print(f"task_file   : {task_path}")
    print(f"codex_exe   : {codex_exe or 'NOT FOUND'}")
    print(f"hooks_ready : {hooks_installed()}")
    if thread["cwd"] and not same_path(thread["cwd"], project_dir):
        print(
            f"WARNING: Codex thread cwd ({thread['cwd']}) != project_dir ({project_dir}). "
            "Make sure both panes point to the same repository!"
        )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    try:
        state = load_state(project_dir)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    latest = get_latest_turn(state["thread_id"])
    q_cnt = get_queued_items_count(state["thread_id"])
    git_now = git_snapshot(project_dir)
    codex_exe = discover_codex_exe()

    summary = {
        "project_dir": str(project_dir),
        "thread_id": state["thread_id"],
        "thread_name": state.get("thread_name", ""),
        "thread_cwd": state.get("thread_cwd", ""),
        "round": state.get("round", 0),
        "max_rounds": state.get("max_rounds", 5),
        "stagnant_rounds": state.get("stagnant_rounds", 0),
        "has_pending_run": bool(state.get("pending_run")),
        "latest_turn_id": latest["turn_id"] if latest else None,
        "latest_turn_status": latest["status"] if latest else "none",
        "queued_items": q_cnt,
        "codex_exe": codex_exe,
        "hooks_installed": hooks_installed(),
        "git_mode": git_now.get("is_git"),
        "git_branch": git_now.get("branch") if git_now.get("is_git") else "(non-git snapshot)",
        "git_head": git_now.get("head") if git_now.get("is_git") else f"{git_now.get('files_scanned', 0)} files",
        "git_dirty": bool(git_now.get("status_short")) if git_now.get("is_git") else None,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    print("=== CODEX BRIDGE STATUS ===")
    for k, v in summary.items():
        print(f"{k:20}: {v}")
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    try:
        state = load_state(project_dir)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    state["round"] = 0
    state["stagnant_rounds"] = 0
    state["last_error_sig"] = ""
    state["pending_run"] = None
    if args.max_rounds is not None:
        state["max_rounds"] = args.max_rounds
    save_state(project_dir, state)
    print(
        f"Bridge counters reset for thread {state['thread_id']} "
        f"(round=0/{state['max_rounds']})."
    )
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    try:
        state = load_state(project_dir)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    thread_id = state["thread_id"]
    # Refresh thread metadata if available
    try:
        fresh = resolve_thread(thread_id)
        state["thread_name"] = fresh["name"] or fresh["title"] or state.get("thread_name", "")
        state["rollout_path"] = fresh["rollout_path"] or state.get("rollout_path", "")
    except ValueError:
        pass

    current_round = int(state.get("round", 0))
    max_rounds = int(state.get("max_rounds", 5))

    # Hard Circuit Breaker #1: Max Rounds
    if current_round >= max_rounds:
        emit_report(
            {
                "status": "CIRCUIT_BREAKER_MAX_ROUNDS",
                "round": current_round,
                "max_rounds": max_rounds,
                "thread_id": thread_id,
                "thread_name": state.get("thread_name", ""),
                "alerts": [
                    f"Refused dispatch: round cap reached ({current_round}/{max_rounds})."
                ],
                "next_step_hint": (
                    "Do NOT auto-retry. Summarize current progress and blockers to the user. "
                    "Only run `codex_bridge.py reset` if the user explicitly approves more rounds."
                ),
            },
            as_json=args.json,
        )
        return 2

    # Hard Circuit Breaker #2: Stagnation (never bypassed by --force)
    stagnant_rounds = int(state.get("stagnant_rounds", 0))
    stagnant_limit = int(state.get("stagnant_limit", 2))
    if stagnant_limit > 0 and stagnant_rounds >= stagnant_limit:
        emit_report(
            {
                "status": "STAGNATION_DETECTED",
                "round": current_round,
                "max_rounds": max_rounds,
                "thread_id": thread_id,
                "thread_name": state.get("thread_name", ""),
                "stagnant_rounds": stagnant_rounds,
                "stagnant_limit": stagnant_limit,
                "alerts": [
                    f"Refused dispatch: stagnation limit reached ({stagnant_rounds}/{stagnant_limit})."
                ],
                "next_step_hint": (
                    "Do NOT auto-retry. Summarize the stagnation evidence to the user. "
                    "Only run `codex_bridge.py reset` after explicit user approval."
                ),
            },
            as_json=args.json,
        )
        return 2

    # Concurrency guards: pending observation, active turn, and queued work
    pending = state.get("pending_run")
    if pending and not args.force:
        pending_turn_id = pending.get("pending_turn_id")
        emit_report(
            {
                "status": "THREAD_BUSY",
                "round": current_round,
                "max_rounds": max_rounds,
                "thread_id": thread_id,
                "thread_name": state.get("thread_name", ""),
                "turn_id": pending_turn_id,
                "alerts": [
                    f"Bridge still has pending round {pending.get('round', '?')}"
                    + (f" (turn {pending_turn_id})" if pending_turn_id else "")
                    + "; refused duplicate dispatch."
                ],
                "next_step_hint": (
                    "Run `codex_bridge.py wait` to resume observing this same round. "
                    "Use --force only if you explicitly intend to override the pending record."
                ),
            },
            as_json=args.json,
        )
        return 3

    latest_turn = get_latest_turn(thread_id)
    if latest_turn and latest_turn["status"] == "inProgress" and not args.force:
        emit_report(
            {
                "status": "THREAD_BUSY",
                "round": current_round,
                "max_rounds": max_rounds,
                "thread_id": thread_id,
                "thread_name": state.get("thread_name", ""),
                "turn_id": latest_turn["turn_id"],
                "alerts": [
                    f"Codex thread currently has an inProgress turn ({latest_turn['turn_id']})."
                ],
                "next_step_hint": (
                    "Run `codex_bridge.py wait` to wait for the active turn instead of queueing "
                    "a competing message (or pass --force if you intentionally want to queue behind it)."
                ),
            },
            as_json=args.json,
        )
        return 3

    queued_count = get_queued_items_count(thread_id)
    if queued_count > 0 and not args.force:
        emit_report(
            {
                "status": "THREAD_BUSY",
                "round": current_round,
                "max_rounds": max_rounds,
                "thread_id": thread_id,
                "thread_name": state.get("thread_name", ""),
                "queued_items": queued_count,
                "alerts": [
                    f"Codex thread still has {queued_count} queued message(s) waiting to start; refused duplicate dispatch."
                ],
                "next_step_hint": (
                    "Run `codex_bridge.py wait` to observe the existing work. "
                    "Use --force only if you explicitly intend to queue another message."
                ),
            },
            as_json=args.json,
        )
        return 3

    # Resolve task file or explicit message
    task_file_path: Path | None = None
    if args.message:
        dispatch_msg = " ".join(args.message.splitlines()).strip()
    else:
        task_file_path = (
            Path(args.task_file).resolve()
            if args.task_file
            else (bridge_dir(project_dir) / DEFAULT_TASK_FILE).resolve()
        )
        if not task_file_path.is_file():
            print(f"ERROR: Task file not found: {task_file_path}", file=sys.stderr)
            return 1
        task_text = task_file_path.read_text(encoding="utf-8-sig").strip()
        if len(task_text) < 20:
            print(f"ERROR: Task file is too short/empty: {task_file_path}", file=sys.stderr)
            return 1
        next_round = current_round + 1
        # Archive task file for this round
        archive_path = (
            bridge_dir(project_dir) / ROUNDS_DIR_NAME / f"round_{next_round:02d}_task.md"
        )
        archive_path.write_text(task_text + "\n", encoding="utf-8")
        dispatch_msg = (
            f"请严格阅读并执行任务单 {task_file_path}（Round {next_round}/{max_rounds}）。"
            "请按单修改代码并亲自跑完任务单中的验收命令，最后简洁汇报："
            "1) 修改的文件与核心改动；2) 验收命令执行结果；3) 遗留风险或阻塞点。"
        )

    codex_exe = discover_codex_exe()
    if not codex_exe:
        print(
            "ERROR: Could not locate codex.exe. Set CODEX_BRIDGE_EXE environment variable.",
            file=sys.stderr,
        )
        return 1

    # Capture pre-run baselines (prevents reading stale completion events)
    existing_turns = get_thread_turns(thread_id)
    baseline_turn_ids = [t["turn_id"] for t in existing_turns]
    h_offset = file_size_or_zero(hook_event_path(thread_id))
    r_path = state.get("rollout_path", "")
    r_offset = file_size_or_zero(Path(r_path)) if r_path else 0
    base_git = git_snapshot(project_dir)

    cmd = [codex_exe, "queue", "--thread", thread_id]
    if not args.no_resume:
        cmd.append("--resume")
    cmd.extend(["--message", dispatch_msg])

    if args.dry_run:
        print("=== DRY RUN (no message queued, round not incremented) ===")
        print(f"codex_exe         : {codex_exe}")
        print(f"command           : {cmd}")
        print(f"baseline_turns    : {len(baseline_turn_ids)}")
        print(f"hook_offset       : {h_offset}")
        print(f"rollout_offset    : {r_offset}")
        print(f"git_fingerprint   : {base_git.get('fingerprint', '')[:12]}")
        print(f"hooks_installed   : {hooks_installed()}")
        return 0

    proc = subprocess.run(
        cmd,
        cwd=str(project_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if proc.returncode != 0:
        emit_report(
            {
                "status": "QUEUE_FAILED",
                "round": current_round,
                "max_rounds": max_rounds,
                "thread_id": thread_id,
                "thread_name": state.get("thread_name", ""),
                "error": {
                    "returncode": proc.returncode,
                    "stdout": proc.stdout.strip(),
                    "stderr": proc.stderr.strip(),
                },
                "alerts": ["`codex queue` returned non-zero exit code."],
                "next_step_hint": "Verify Codex Desktop is running and thread_id is valid.",
            },
            as_json=args.json,
        )
        return 4

    # Persist incremented round & pending_run IMMEDIATELY before waiting
    next_round = current_round + 1
    pending = {
        "round": next_round,
        "dispatch_ts": time.time(),
        "baseline_turn_ids": baseline_turn_ids,
        "pending_turn_id": None,
        "hook_offset": h_offset,
        "rollout_offset": r_offset,
        "rollout_path": r_path,
        "baseline_git": base_git,
        "task_file": str(task_file_path) if task_file_path else "",
    }
    state["round"] = next_round
    state["pending_run"] = pending
    save_state(project_dir, state)

    timeout_sec = args.timeout if args.timeout is not None else int(state.get("timeout_sec", 600))
    idle_timeout_sec = (
        args.idle_timeout
        if args.idle_timeout is not None
        else int(state.get("idle_timeout_sec", 240))
    )
    queue_start_timeout_sec = int(state.get("queue_start_timeout_sec", 45))

    return wait_for_turn_outcome(
        project_dir=project_dir,
        state=state,
        pending=pending,
        timeout_sec=timeout_sec,
        idle_timeout_sec=idle_timeout_sec,
        queue_start_timeout_sec=queue_start_timeout_sec,
        as_json=args.json,
    )


def cmd_wait(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    try:
        state = load_state(project_dir)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    pending = state.get("pending_run")
    if not pending:
        # Allow attaching to a currently active inProgress turn even without pending_run
        latest = get_latest_turn(state["thread_id"])
        if not latest or latest["status"] != "inProgress":
            print(
                "No pending run or inProgress turn to wait for. "
                "Use `codex_bridge.py status` to inspect current state."
            )
            return 0
        all_turns = get_thread_turns(state["thread_id"])
        baseline_ids = [t["turn_id"] for t in all_turns if t["turn_id"] != latest["turn_id"]]
        pending = {
            "round": int(state.get("round", 0)),
            "dispatch_ts": time.time(),
            "baseline_turn_ids": baseline_ids,
            "pending_turn_id": latest["turn_id"],
            "hook_offset": file_size_or_zero(hook_event_path(state["thread_id"])),
            "rollout_offset": file_size_or_zero(Path(state.get("rollout_path", "")))
            if state.get("rollout_path")
            else 0,
            "rollout_path": state.get("rollout_path", ""),
            "baseline_git": git_snapshot(project_dir),
        }

    timeout_sec = args.timeout if args.timeout is not None else int(state.get("timeout_sec", 600))
    idle_timeout_sec = (
        args.idle_timeout
        if args.idle_timeout is not None
        else int(state.get("idle_timeout_sec", 240))
    )
    queue_start_timeout_sec = int(state.get("queue_start_timeout_sec", 45))

    return wait_for_turn_outcome(
        project_dir=project_dir,
        state=state,
        pending=pending,
        timeout_sec=timeout_sec,
        idle_timeout_sec=idle_timeout_sec,
        queue_start_timeout_sec=queue_start_timeout_sec,
        as_json=args.json,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex_bridge.py",
        description="Atomic Antigravity <-> Codex Desktop split-screen bridge.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List recent Codex threads from local state DB")
    p_list.add_argument("--limit", type=int, default=20)
    p_list.add_argument("--cwd", default="", help="Filter by working directory")
    p_list.add_argument("--all", action="store_true", help="Include archived threads")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_bind = sub.add_parser("bind", help="Bind a project directory to a Codex Desktop thread")
    p_bind.add_argument("--thread", required=True, help="Codex Thread UUID, /rename name, or title")
    p_bind.add_argument("--project", default=".", help="Project workspace directory")
    p_bind.add_argument("--max-rounds", type=int, default=5, help="Hard max rounds cap (default: 5)")
    p_bind.add_argument("--timeout", type=int, default=600, help="Per-round total timeout in seconds")
    p_bind.add_argument("--idle-timeout", type=int, default=240, help="Idle timeout in seconds")
    p_bind.add_argument("--queue-start-timeout", type=int, default=45, help="Max wait for queued turn to start")
    p_bind.add_argument("--stagnant-limit", type=int, default=2, help="Consecutive stagnant rounds before alert")
    p_bind.set_defaults(func=cmd_bind)

    p_status = sub.add_parser("status", help="Show current bridge binding and health")
    p_status.add_argument("--project", default=".")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_reset = sub.add_parser("reset", help="Reset round & stagnation counters (keep bound thread)")
    p_reset.add_argument("--project", default=".")
    p_reset.add_argument("--max-rounds", type=int, default=None)
    p_reset.set_defaults(func=cmd_reset)

    p_run = sub.add_parser("run", help="Queue task.md to Codex Desktop and wait atomically for completion")
    p_run.add_argument("--project", default=".")
    p_run.add_argument("--task-file", default="", help="Path to task markdown (default: .codex-bridge/task.md)")
    p_run.add_argument("--message", default="", help="Override with a direct short message instead of task.md")
    p_run.add_argument("--timeout", type=int, default=None)
    p_run.add_argument("--idle-timeout", type=int, default=None)
    p_run.add_argument("--no-resume", action="store_true", help="Do not pass --resume to codex queue")
    p_run.add_argument("--force", action="store_true", help="Queue even if thread currently has an inProgress turn")
    p_run.add_argument("--dry-run", action="store_true", help="Validate and print resolved command without queueing")
    p_run.add_argument("--json", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_wait = sub.add_parser("wait", help="Resume waiting on the current pending/inProgress turn (e.g. after approval)")
    p_wait.add_argument("--project", default=".")
    p_wait.add_argument("--timeout", type=int, default=None)
    p_wait.add_argument("--idle-timeout", type=int, default=None)
    p_wait.add_argument("--json", action="store_true")
    p_wait.set_defaults(func=cmd_wait)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
