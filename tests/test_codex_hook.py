import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def invoke(hook, monkeypatch, capsys, payload, event="Stop"):
    monkeypatch.setattr(sys, "argv", ["codex_hook.py", "--event", event])
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    assert hook.main() == 0
    output = capsys.readouterr()
    assert output.out == "{}\n" and output.err == ""


def records(home, filename):
    return [json.loads(line) for line in (home / "bridge-events" / filename).read_text(encoding="utf-8").splitlines()]


def test_stop_appends_jsonl_and_preserves_identity(hook, codex_home, monkeypatch, capsys):
    payload = json.dumps(dict(hook_event_name="Stop", session_id="demo-session", turn_id="turn-1",
                              cwd=str(codex_home), last_assistant_message="Finished"))
    invoke(hook, monkeypatch, capsys, payload)
    invoke(hook, monkeypatch, capsys, payload)
    events = records(codex_home, "demo-session.jsonl")
    assert len(events) == 2
    for event in events:
        assert event["event"] == "Stop" and event["session_id"] == "demo-session"
        assert event["turn_id"] == "turn-1" and event["last_assistant_message"] == "Finished"
        assert event["cwd"] == str(codex_home) and event["ts"] > 0
        assert event["iso_ts"].endswith("+00:00")


@pytest.mark.parametrize("tool_input", ["x" * 700, {"command": "x" * 700}])
def test_permission_fields_and_truncation(hook, codex_home, monkeypatch, capsys, tool_input):
    payload = dict(hook_event_name="PermissionRequest", session_id="approval", tool_name="shell",
                   tool_input=tool_input, last_assistant_message="m" * 1300)
    invoke(hook, monkeypatch, capsys, json.dumps(payload), "PermissionRequest")
    event = records(codex_home, "approval.jsonl")[0]
    rendered = tool_input if isinstance(tool_input, str) else json.dumps(tool_input, ensure_ascii=False)
    assert event["event"] == "PermissionRequest" and event["tool_name"] == "shell"
    assert event["tool_input"] == rendered[:600] + "...[truncated]"
    assert event["last_assistant_message"] == "m" * 1200 + "...[truncated]"


@pytest.mark.parametrize("payload", ["", "  ", "{broken", "[1, 2, 3]", "null", "42"])
def test_malformed_and_non_object_input_is_fail_open(hook, codex_home, monkeypatch, capsys, payload):
    invoke(hook, monkeypatch, capsys, payload)
    event = records(codex_home, "_unknown.jsonl")[0]
    assert event["event"] == "Stop" and event["session_id"] == "_unknown"


def test_session_filename_cannot_escape_events_directory(hook, codex_home, monkeypatch, capsys):
    session = "../../outside/id:1"
    invoke(hook, monkeypatch, capsys, json.dumps(dict(session_id=session)))
    directory = codex_home / "bridge-events"
    files = list(directory.iterdir())
    assert len(files) == 1
    assert files[0].resolve().parent == directory.resolve()
    assert files[0].name == ".._.._outside_id_1.jsonl"
    assert records(codex_home, files[0].name)[0]["session_id"] == session
    assert not (codex_home.parent / "outside").exists()


def test_unwritable_event_destination_is_fail_open(hook, codex_home, monkeypatch, capsys):
    (codex_home / "bridge-events").write_text("not a directory", encoding="utf-8")
    invoke(hook, monkeypatch, capsys, '{"session_id":"blocked"}')


def test_stdin_read_failure_is_fail_open(hook, codex_home, monkeypatch, capsys):
    class BrokenInput:
        def read(self):
            raise OSError("synthetic input failure")

    monkeypatch.setattr(sys, "argv", ["codex_hook.py", "--event", "Stop"])
    monkeypatch.setattr(sys, "stdin", BrokenInput())
    assert hook.main() == 0
    assert capsys.readouterr().out == "{}\n"
    assert records(codex_home, "_unknown.jsonl")[0]["event"] == "Stop"


@pytest.mark.parametrize("value,expected", [(None, None), ("short", "short"), ({"x": 1}, '{"x": 1}')])
def test_truncate_small_values(hook, value, expected):
    assert hook._truncate(value) == expected


def test_hook_subprocess_smoke(codex_home):
    script = Path(__file__).resolve().parents[1] / "scripts" / "codex_hook.py"
    result = subprocess.run(
        [sys.executable, str(script), "--event", "Stop"],
        input=json.dumps(dict(session_id="child-session", turn_id="child-turn")),
        env={**os.environ, "CODEX_HOME": str(codex_home)},
        capture_output=True, text=True, encoding="utf-8", timeout=3,
    )
    assert result.returncode == 0 and result.stdout == "{}\n" and result.stderr == ""
    event = records(codex_home, "child-session.jsonl")[0]
    assert event["turn_id"] == "child-turn" and event["event"] == "Stop"
