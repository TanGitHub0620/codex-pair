import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_path_normalization_and_extended_prefix(bridge, tmp_path):
    target = tmp_path / "folder" / "note"
    assert bridge.normalize_win_path(None) == ""
    assert bridge.normalize_win_path("  " + str(target) + "  ") == str(target.resolve())
    assert bridge.normalize_win_path("\\\\?\\" + str(target)) == str(target.resolve())
    assert bridge.normalize_win_path(target.as_posix() + "/") == str(target.resolve())
    assert bridge.same_path(target, target.as_posix() + "/")
    assert bridge.same_path(str(target).upper(), str(target).lower())
    assert not bridge.same_path("", "")
    assert not bridge.same_path(target, tmp_path / "other")


def test_normalization_fallback_does_not_depend_on_windows_paths(bridge, monkeypatch):
    monkeypatch.setattr(Path, "resolve", Mock(side_effect=OSError("synthetic resolution failure")))
    assert bridge.normalize_win_path("relative/../file") == bridge.os.path.normpath("relative/../file")


@pytest.mark.parametrize("raw,expected", [("  ", "_unknown"), ("../a:b/c", ".._a_b_c"), ("alpha-1.test", "alpha-1.test")])
def test_safe_session_filename(bridge, raw, expected):
    assert bridge.safe_session_filename(raw) == expected
    assert "/" not in expected and "\\" not in expected


def test_semver_numeric_order_and_empty_version(bridge):
    assert bridge.parse_semver_key(Path("release")) == (0,)
    assert bridge.parse_semver_key(Path("release-2.10.0")) == (2, 10, 0)
    assert bridge.parse_semver_key(Path("2.10")) > bridge.parse_semver_key(Path("2.9"))


def test_trim_and_error_signature_use_failures_not_successes(bridge):
    assert bridge.trim_text("  short  ", 5) == "short"
    assert bridge.trim_text("abcdef", 3) == "abc\n...[truncated 3 chars]"
    assert bridge.build_error_signature({}) == ""
    assert bridge.build_error_signature({"commands": [{"command": "ok", "exit_code": 0}]}) == ""
    details = dict(error={"codexErrorInfo": "quota", "message": "ignored"},
                   commands=[dict(command="test", exit_code=2), dict(command="ok", exit_code=0)])
    expected = hashlib.sha256(b"quota|test:2").hexdigest()[:16]
    assert bridge.build_error_signature(details) == expected
    assert bridge.build_error_signature(dict(details, final_message="changed")) == expected
    assert bridge.build_error_signature(dict(details, error="different")) != expected


def test_jsonl_byte_offsets_bad_lines_partial_tail_and_truncation(bridge, tmp_path):
    path = tmp_path / "events.jsonl"
    assert bridge.read_jsonl_since(path, 7) == ([], 7)
    first = (json.dumps({"text": "\u4e2d\u6587"}, ensure_ascii=False) + "\n").encode("utf-8")
    data = first + b'broken\n[1,2]\n\n{"value":'
    path.write_bytes(data)
    events, offset = bridge.read_jsonl_since(path, 0)
    assert events == [{"text": "\u4e2d\u6587"}]
    assert offset == len(first + b"broken\n[1,2]\n\n")
    assert bridge.read_jsonl_since(path, offset) == ([], offset)
    with path.open("ab") as stream:
        stream.write(b"2}\n")
    events, end = bridge.read_jsonl_since(path, offset)
    assert events == [{"value": 2}] and end == path.stat().st_size
    assert bridge.read_jsonl_since(path, end) == ([], end)
    path.write_bytes(b'{"new":true}\n')
    assert bridge.read_jsonl_since(path, end) == ([{"new": True}], path.stat().st_size)


def test_snapshot_diff_is_sorted_and_bounded(bridge):
    before = {"files": {"same": [1, 2], "old": [1, 2], "edited": [1, 2]}}
    after = {"files": {"same": [1, 2], "edited": [2, 3], "new": [1, 4]}}
    assert bridge.diff_fs_snapshots(before, after) == dict(added=["new"], deleted=["old"], modified=["edited"])
    assert len(bridge.diff_fs_snapshots({}, {"files": {f"file-{n:02}": [] for n in range(40)}})["added"]) == 30


def test_filesystem_snapshot_ignores_bridge_state(bridge, tmp_path):
    (tmp_path / "code.py").write_text("pass\n", encoding="utf-8")
    bridge.ensure_bridge_dir(tmp_path)
    (bridge.bridge_dir(tmp_path) / "state.json").write_text("{}", encoding="utf-8")
    snapshot = bridge.git_snapshot(tmp_path)
    assert not snapshot["is_git"] and snapshot["files_scanned"] == 1
    assert list(snapshot["files"]) == ["code.py"]
    bridge.subprocess.run.assert_not_called()


def test_thread_listing_filters_orders_limits_and_reports_latest(bridge, store):
    first = store.thread(updated_at=10, title="Title\nwith\rnewlines")
    newest = store.thread("bbbbbb00-1111-2222-3333-444444444444", updated_at=30, name="newest")
    archived = store.thread("cccccc00-1111-2222-3333-444444444444", updated_at=40, archived=1)
    store.turn(newest, status="inProgress")
    rows = bridge.list_codex_threads()
    assert [row["id"] for row in rows] == [newest, first]
    assert rows[0]["latest_turn_status"] == "inProgress"
    assert rows[1]["title"] == "Title with newlines"
    assert bridge.list_codex_threads(limit=1)[0]["id"] == newest
    assert [row["id"] for row in bridge.list_codex_threads(include_archived=True)] == [archived, newest, first]


@pytest.mark.parametrize("identifier", ["abcdef00-1111-2222-3333-444444444444", "demo-pair", "Synthetic project", "abcdef00", "Synthetic"])
def test_thread_resolution_supported_identifiers(bridge, store, identifier):
    identity = store.thread()
    assert bridge.resolve_thread(identifier)["id"] == identity


def test_thread_resolution_ambiguity_and_missing_errors(bridge, store):
    store.thread()
    store.thread("abcdef99-1111-2222-3333-444444444444", name="second", title="Synthetic second")
    with pytest.raises(ValueError, match="Ambiguous thread prefix"):
        bridge.resolve_thread("abcdef")
    with pytest.raises(ValueError, match="Multiple threads matched"):
        bridge.resolve_thread("Synthetic")
    with pytest.raises(ValueError, match="not found"):
        bridge.resolve_thread("missing-thread")
    with pytest.raises(ValueError, match="cannot be empty"):
        bridge.resolve_thread(" ")


def test_exact_name_prefers_active_then_newest(bridge, store):
    store.thread(updated_at=100, archived=1)
    active = store.thread("bbbbbb00-1111-2222-3333-444444444444", updated_at=1)
    newer = store.thread("cccccc00-1111-2222-3333-444444444444", updated_at=2)
    assert bridge.resolve_thread("demo-pair")["id"] == newer
    assert active != newer


def test_turn_order_latest_activity_and_thread_isolation(bridge, store):
    identity = store.thread()
    assert bridge.get_latest_turn(identity) is None
    assert bridge.get_turn_activity_signature(identity, "missing") == (0, 0)
    store.turn(identity, "newer", rollout_ordinal=2, started_at=50)
    store.turn(identity, "older", rollout_ordinal=1, started_at=100)
    store.turn("other-thread", "foreign", rollout_ordinal=99)
    store.item(identity, "newer", "one", "agentMessage", {"text": "one"}, created=123)
    store.item(identity, "newer", "two", "agentMessage", {"text": "two"}, created=456)
    store.item(identity, "older", "three", "agentMessage", {"text": "other"}, created=999)
    assert [turn["turn_id"] for turn in bridge.get_thread_turns(identity)] == ["older", "newer"]
    assert bridge.get_latest_turn(identity)["turn_id"] == "newer"
    assert bridge.get_turn_activity_signature(identity, "newer") == (2, 456)
    assert bridge.get_queued_items_count(identity) == 0
    store.execute("queue_1.sqlite", "INSERT INTO queued_items VALUES (?)", (identity,))
    store.execute("queue_1.sqlite", "INSERT INTO queued_items VALUES (?)", ("other-thread",))
    assert bridge.get_queued_items_count(identity) == 1


def test_turn_details_extract_commands_changes_final_and_errors(bridge, store):
    identity = store.thread()
    turn = store.turn(identity, final_agent_item_id="final", error_json=json.dumps({"message": "synthetic error"}))
    store.item(identity, "turn-1", "cmd", "commandExecution",
               dict(command="python -m pytest\nnode --check app.js", exitCode=1, status="completed", durationMs=12))
    store.item(identity, "turn-1", "files", "fileChange",
               {"changes": [{"path": "src/app.py", "kind": "update"}, {"file": "test.py", "type": "add"}]}, ordinal=2)
    store.item(identity, "turn-1", "dict-files", "fileChange", {"changes": {"docs.md": {}}}, ordinal=3)
    store.item(identity, "turn-1", "final", "agentMessage", {"text": "Verified final message"}, ordinal=4)
    store.item(identity, "turn-1", "later", "agentMessage", {"text": "Later non-final text"}, ordinal=5)
    store.execute("thread_history_1.sqlite", "INSERT INTO thread_items VALUES (?,?,?,?,?,?,?)",
                  (identity, "turn-1", "broken", "agentMessage", "{bad", 6, 200))
    details = bridge.extract_turn_details(identity, turn)
    assert details["final_message"] == "Verified final message"
    assert details["error"] == {"message": "synthetic error"}
    assert details["duration_ms"] == 100 and details["commands_total"] == 1
    assert details["commands"] == [dict(command="python -m pytest ; node --check app.js", exit_code=1, status="completed", duration_ms=12)]
    assert details["file_changes"] == ["add: test.py", "docs.md", "update: src/app.py"]


def test_turn_details_fallback_message_raw_error_and_command_limit(bridge, store):
    identity = store.thread()
    turn = store.turn(identity, error_json="not-json")
    for index in range(22):
        store.item(identity, "turn-1", f"cmd-{index}", "commandExecution", {"command": "x" * 200}, ordinal=index)
    store.item(identity, "turn-1", "first", "agentMessage", {"text": "Earlier"}, ordinal=23)
    store.item(identity, "turn-1", "last", "agentMessage", {"text": "Fallback"}, ordinal=24)
    details = bridge.extract_turn_details(identity, turn)
    assert details["final_message"] == "Fallback" and details["error"] == {"raw": "not-json"}
    assert details["commands_total"] == 22 and len(details["commands"]) == 20
    assert all(command["command"] == "x" * 180 + "..." for command in details["commands"])


def test_legacy_completion_only_accepts_task_complete_events(bridge, tmp_path):
    path = tmp_path / "rollout.jsonl"
    payload = dict(type="task_complete", turn_id="legacy-turn", last_agent_message="Finished")
    path.write_text(json.dumps(dict(type="response_item", payload=payload)) + "\n", encoding="utf-8")
    result, offset = bridge.check_legacy_rollout_complete(str(path), 0)
    assert result is None
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(type="event_msg", payload=payload)) + "\n")
    result, end = bridge.check_legacy_rollout_complete(str(path), offset)
    assert result == payload and end == path.stat().st_size
    assert bridge.check_legacy_rollout_complete("", 9) == (None, 9)
    compressed = tmp_path / "rollout.zst"
    compressed.write_bytes(b"not plain JSONL")
    assert bridge.check_legacy_rollout_complete(str(compressed), 3) == (None, 3)


@pytest.mark.parametrize("content,expected", [(None, False), ("{bad", False), ('{"hooks":{"Stop":[]}}', False)])
def test_hooks_missing_invalid_or_partial(bridge, codex_home, content, expected):
    if content is not None:
        (codex_home / "hooks.json").write_text(content, encoding="utf-8")
    assert bridge.hooks_installed() is expected


def test_complete_example_hooks_are_recognized(bridge, codex_home):
    example = Path(__file__).resolve().parents[1] / "examples" / "hooks.json"
    data = json.loads(example.read_text(encoding="utf-8"))
    assert "matcher" not in data["hooks"]["Stop"][0]
    assert data["hooks"]["PermissionRequest"][0]["matcher"] == ".*"
    (codex_home / "hooks.json").write_text(json.dumps(data), encoding="utf-8")
    assert bridge.hooks_installed()


def test_bind_status_reset_persist_state_without_touching_thread(bridge, bound_project, capsys):
    project, identity = bound_project
    directory = bridge.ensure_bridge_dir(project)
    assert "*" in (directory / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert (directory / "rounds").is_dir()
    assert "{{ROUND}}" not in (directory / "task.md").read_text(encoding="utf-8")
    state = bridge.load_state(project)
    assert state["thread_id"] == identity and state["round"] == 0 and state["max_rounds"] == 5
    state.update(round=3, stagnant_rounds=2, last_error_sig="old", pending_run={"round": 3})
    bridge.save_state(project, state)
    assert not bridge.state_file(project).with_suffix(".json.tmp").exists()
    args = bridge.build_parser().parse_args(["status", "--project", str(project), "--json"])
    assert bridge.cmd_status(args) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["thread_id"] == identity and status["round"] == 3
    assert status["has_pending_run"] and status["queued_items"] == 0
    args = bridge.build_parser().parse_args(["reset", "--project", str(project), "--max-rounds", "8"])
    assert bridge.cmd_reset(args) == 0
    reset = bridge.load_state(project)
    assert reset["thread_id"] == identity and reset["max_rounds"] == 8
    assert reset["round"] == reset["stagnant_rounds"] == 0
    assert reset["last_error_sig"] == "" and reset["pending_run"] is None
    bridge.subprocess.run.assert_not_called()


def run_args(bridge, project, *options):
    return bridge.build_parser().parse_args(["run", "--project", str(project), "--message", "Synthetic task", "--json", *options])


@pytest.mark.parametrize("force", [False, True])
def test_round_cap_refuses_dispatch_with_exit_two(bridge, bound_project, capsys, force):
    project, _ = bound_project
    state = bridge.load_state(project)
    state["round"] = state["max_rounds"]
    bridge.save_state(project, state)
    options = ("--force",) if force else ()
    assert bridge.cmd_run(run_args(bridge, project, *options)) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "CIRCUIT_BREAKER_MAX_ROUNDS"
    assert bridge.load_state(project) == state
    bridge.subprocess.run.assert_not_called()


def test_active_turn_refuses_dispatch_with_exit_three(bridge, bound_project, store, capsys):
    project, identity = bound_project
    store.turn(identity, status="inProgress")
    before = bridge.load_state(project)
    assert bridge.cmd_run(run_args(bridge, project)) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "THREAD_BUSY"
    assert bridge.load_state(project) == before
    bridge.subprocess.run.assert_not_called()


def test_dry_run_never_increments_round_or_launches_process(bridge, bound_project, capsys):
    project, _ = bound_project
    before = bridge.load_state(project)
    assert bridge.cmd_run(run_args(bridge, project, "--dry-run")) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert bridge.load_state(project) == before
    bridge.subprocess.run.assert_not_called()


@pytest.mark.parametrize("guard,expected_code,expected_status", [
    ("stagnation", 2, "STAGNATION_DETECTED"),
    ("pending", 3, "THREAD_BUSY"),
    ("queue", 3, "THREAD_BUSY"),
])
def test_pre_dispatch_guards(bridge, bound_project, store, capsys, guard, expected_code, expected_status):
    project, identity = bound_project
    state = bridge.load_state(project)
    if guard == "stagnation":
        state["stagnant_rounds"] = state["stagnant_limit"]
    elif guard == "pending":
        state["pending_run"] = {"round": 1, "pending_turn_id": "earlier-turn"}
    else:
        store.execute("queue_1.sqlite", "INSERT INTO queued_items VALUES (?)", (identity,))
    bridge.save_state(project, state)
    args = run_args(bridge, project)
    args.message = ""  # Exercise the real task-file path: guards must precede archiving.
    round_files = list((bridge.bridge_dir(project) / "rounds").iterdir())
    bridge.discover_codex_exe.reset_mock()
    code = bridge.cmd_run(args)
    assert code == expected_code
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == expected_status
    assert report["thread_id"] == identity
    if guard == "stagnation":
        assert "2/2" in report["alerts"][0]
        assert "reset" in report["next_step_hint"] and "user approval" in report["next_step_hint"]
    elif guard == "pending":
        assert "round 1" in report["alerts"][0] and "earlier-turn" in report["alerts"][0]
        assert "wait" in report["next_step_hint"] and "--force" in report["next_step_hint"]
    else:
        assert report["queued_items"] == 1 and "1 queued" in report["alerts"][0]
        assert "wait" in report["next_step_hint"]
    bridge.subprocess.run.assert_not_called()
    bridge.discover_codex_exe.assert_not_called()
    assert bridge.load_state(project) == state
    assert list((bridge.bridge_dir(project) / "rounds").iterdir()) == round_files


@pytest.mark.parametrize("guard,expected_code", [("stagnation", 2), ("pending", 0), ("queue", 0), ("active", 0)])
def test_force_bypasses_only_concurrency_guards(bridge, bound_project, store, monkeypatch, capsys, guard, expected_code):
    project, identity = bound_project
    state = bridge.load_state(project)
    if guard == "stagnation":
        state["stagnant_rounds"] = state["stagnant_limit"]
    elif guard == "pending":
        state["pending_run"] = {"round": 1, "pending_turn_id": "previous"}
    elif guard == "queue":
        store.execute("queue_1.sqlite", "INSERT INTO queued_items VALUES (?)", (identity,))
    else:
        store.turn(identity, status="inProgress")
    bridge.save_state(project, state)
    launcher = Mock(return_value=SimpleNamespace(returncode=0, stdout="", stderr=""))
    observer = Mock(return_value=0)
    monkeypatch.setattr(bridge.subprocess, "run", launcher)
    monkeypatch.setattr(bridge, "wait_for_turn_outcome", observer)
    assert bridge.cmd_run(run_args(bridge, project, "--force")) == expected_code
    if expected_code == 2:
        assert json.loads(capsys.readouterr().out)["status"] == "STAGNATION_DETECTED"
        launcher.assert_not_called()
        observer.assert_not_called()
        assert bridge.load_state(project) == state
    else:
        launcher.assert_called_once()
        assert launcher.call_args.args[0][1:4] == ["queue", "--thread", identity]
        observer.assert_called_once()
        persisted = bridge.load_state(project)
        assert persisted["round"] == state["round"] + 1
        assert persisted["pending_run"]["pending_turn_id"] is None


@pytest.mark.parametrize("limit", [0, -1])
def test_nonpositive_stagnation_limit_does_not_block_idle_dry_run(bridge, bound_project, capsys, limit):
    project, _ = bound_project
    state = bridge.load_state(project)
    state.update(stagnant_limit=limit, stagnant_rounds=3)
    bridge.save_state(project, state)
    assert bridge.cmd_run(run_args(bridge, project, "--dry-run")) == 0
    assert "DRY RUN" in capsys.readouterr().out
    bridge.subprocess.run.assert_not_called()
    assert bridge.load_state(project) == state


class Clock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        assert len(self.sleeps) < 20, "Wait loop did not terminate"


def wait_setup(bridge, project, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(bridge, "time", clock)
    state = bridge.load_state(project)
    state["round"] = 1
    pending = dict(round=1, baseline_turn_ids=[], hook_offset=0, rollout_offset=0,
                   baseline_git={"fingerprint": "before", "files": {}}, rollout_path="")
    state["pending_run"] = pending
    bridge.save_state(project, state)
    return state, pending, clock


def wait(bridge, project, state, pending):
    return bridge.wait_for_turn_outcome(project, state, pending, timeout_sec=10,
                                       idle_timeout_sec=8, queue_start_timeout_sec=9, as_json=True)


def test_permission_hook_returns_approval_and_retains_pending(bridge, bound_project, monkeypatch, capsys):
    project, identity = bound_project
    state, pending, clock = wait_setup(bridge, project, monkeypatch)
    path = bridge.hook_event_path(identity)
    path.parent.mkdir()
    event = dict(event="PermissionRequest", turn_id="approval-turn", tool_name="shell", tool_input="synthetic command")
    path.write_text(json.dumps(event) + "\n", encoding="utf-8")
    assert wait(bridge, project, state, pending) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "NEED_HUMAN_APPROVAL"
    assert report["permission_request"] == dict(tool_name="shell", tool_input="synthetic command", turn_id="approval-turn")
    persisted = bridge.load_state(project)
    assert persisted["round"] == 1 and persisted["pending_run"]["pending_turn_id"] == "approval-turn"
    assert persisted["pending_run"]["hook_offset"] == path.stat().st_size
    assert clock.now - 100 == 3 and len(clock.sleeps) == 3
    bridge.subprocess.run.assert_not_called()


@pytest.mark.parametrize("turn_status,report_status,exit_code", [
    ("completed", "COMPLETED", 0), ("failed", "CODEX_FAILED", 4), ("interrupted", "CODEX_INTERRUPTED", 4),
])
def test_sqlite_terminal_turn_finalizes_and_archives(bridge, bound_project, store, monkeypatch, capsys, turn_status, report_status, exit_code):
    project, identity = bound_project
    state, pending, clock = wait_setup(bridge, project, monkeypatch)
    store.turn(identity, status=turn_status, final_agent_item_id="final")
    store.item(identity, "turn-1", "final", "agentMessage", {"text": "Verified result"})
    assert wait(bridge, project, state, pending) == exit_code
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == report_status and report["signal_source"] == "sqlite"
    assert report["final_message"] == "Verified result" and report["turn_id"] == "turn-1"
    persisted = bridge.load_state(project)
    assert persisted["pending_run"] is None and persisted["last_turn_id"] == "turn-1"
    assert persisted["history"][-1]["status"] == report_status
    archive = project / ".codex-bridge" / "rounds" / "round_01_report.json"
    assert json.loads(archive.read_text(encoding="utf-8")) == report
    assert clock.sleeps == []


def test_stop_hook_fallback_cancels_permission_grace(bridge, bound_project, monkeypatch, capsys):
    project, identity = bound_project
    state, pending, clock = wait_setup(bridge, project, monkeypatch)
    path = bridge.hook_event_path(identity)
    path.parent.mkdir()
    events = [dict(event="PermissionRequest"), dict(event="Stop", turn_id="hook-turn", last_assistant_message="Done")]
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    assert wait(bridge, project, state, pending) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "COMPLETED" and report["signal_source"] == "hook"
    assert report["final_message"] == "Done" and len(clock.sleeps) == 3
