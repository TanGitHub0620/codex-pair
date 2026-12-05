#!/usr/bin/env python3
"""Codex lifecycle hook recorder for Antigravity <-> Codex Desktop bridge.

Designed to be registered in ~/.codex/hooks.json for:
  - Stop
  - PermissionRequest

Design guarantees:
  1. Never interferes with Codex execution (always fail-open, exits 0).
  2. Always writes `{}` to stdout so Codex's strict Stop & PermissionRequest JSON
     parsers accept it as a clean no-op / pass-through.
  3. Appends a compact JSONL event to ~/.codex/bridge-events/<session_id>.jsonl
     so codex_bridge.py gets instant completion and approval-needed signals.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _safe_session_filename(session_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", session_id.strip())
    return cleaned or "_unknown"


def _truncate(value: Any, limit: int = 600) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "...[truncated]"
    try:
        rendered = json.dumps(value, ensure_ascii=False)
    except Exception:
        rendered = str(value)
    return rendered if len(rendered) <= limit else rendered[:limit] + "...[truncated]"


def _codex_home() -> Path:
    env_home = os.environ.get("CODEX_HOME")
    if env_home:
        return Path(env_home)
    return Path.home() / ".codex"


def _read_stdin_payload() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
    except Exception:
        return {}
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {"raw": _truncate(data, 400)}
    except Exception:
        return {"raw": _truncate(raw, 400)}


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--event", default="")
    args, _ = parser.parse_known_args()

    try:
        payload = _read_stdin_payload()
        event_name = (
            payload.get("hook_event_name")
            or payload.get("event")
            or args.event
            or "unknown"
        )
        session_id = str(
            payload.get("session_id")
            or payload.get("thread_id")
            or payload.get("threadId")
            or "_unknown"
        )
        turn_id = payload.get("turn_id") or payload.get("turnId")
        record = {
            "ts": time.time(),
            "iso_ts": datetime.now(timezone.utc).isoformat(),
            "event": str(event_name),
            "cli_event_hint": args.event,
            "session_id": session_id,
            "turn_id": turn_id,
            "cwd": payload.get("cwd"),
            "transcript_path": payload.get("transcript_path"),
            "model": payload.get("model"),
            "tool_name": payload.get("tool_name"),
            "tool_input": _truncate(payload.get("tool_input"), 600),
            "stop_hook_active": payload.get("stop_hook_active"),
            "last_assistant_message": _truncate(
                payload.get("last_assistant_message")
                or payload.get("last_agent_message"),
                1200,
            ),
            "raw_keys": sorted(payload.keys())[:30],
        }

        events_dir = _codex_home() / "bridge-events"
        events_dir.mkdir(parents=True, exist_ok=True)
        out_path = events_dir / f"{_safe_session_filename(session_id)}.jsonl"

        line = json.dumps(record, ensure_ascii=False) + "\n"
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    except Exception:
        # Never break Codex on hook logging errors.
        pass

    # Strict Codex Stop & PermissionRequest pass-through contract:
    # `{}` + exit 0 is accepted as a valid no-op / defer-to-user output.
    sys.stdout.write("{}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
