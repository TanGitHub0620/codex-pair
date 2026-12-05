"""Load the standalone scripts against synthetic, per-test Codex homes only."""

from contextlib import closing
from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def codex_home(tmp_path, monkeypatch):
    home = tmp_path / "codex_home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("CODEX_BRIDGE_EXE", raising=False)
    return home


@lru_cache(maxsize=2)
def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def hook(codex_home):
    return load_script("codex_hook")


@pytest.fixture
def bridge(codex_home, tmp_path, monkeypatch):
    module = load_script("codex_bridge")
    monkeypatch.setattr(module, "discover_codex_exe", Mock(return_value=str(tmp_path / "fake-codex")))
    monkeypatch.setattr(module, "discover_git_exe", Mock(return_value=None))
    monkeypatch.setattr(module.subprocess, "run", Mock(side_effect=AssertionError("Unexpected process launch")))
    return module


@pytest.fixture
def store(codex_home, tmp_path):
    # Columns mirror the SELECTs in the production scripts, not a real profile.
    schemas = {
        "state_5.sqlite": """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY, name TEXT, title TEXT, cwd TEXT,
                rollout_path TEXT, history_mode TEXT, archived INTEGER,
                updated_at INTEGER
            );
        """,
        "thread_history_1.sqlite": """
            CREATE TABLE thread_turns (
                thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER,
                status TEXT, error_json TEXT, started_at INTEGER,
                completed_at INTEGER, duration_ms INTEGER,
                first_user_item_id TEXT, final_agent_item_id TEXT
            );
            CREATE TABLE thread_items (
                thread_id TEXT, turn_id TEXT, item_id TEXT, item_type TEXT,
                item_json TEXT, rollout_ordinal INTEGER, created_at_ms INTEGER
            );
        """,
        "queue_1.sqlite": "CREATE TABLE queued_items (thread_id TEXT);",
    }

    def execute(database, sql, parameters=()):
        with closing(sqlite3.connect(codex_home / database)) as connection:
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute("PRAGMA journal_mode=MEMORY")
            connection.execute(sql, parameters)
            connection.commit()

    for database, schema in schemas.items():
        with closing(sqlite3.connect(codex_home / database)) as connection:
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute("PRAGMA journal_mode=MEMORY")
            connection.executescript(schema)

    def thread(identity="abcdef00-1111-2222-3333-444444444444", **changes):
        row = dict(id=identity, name="demo-pair", title="Synthetic project",
                   cwd=str(tmp_path / "project"), rollout_path="", history_mode="sqlite",
                   archived=0, updated_at=10)
        row.update(changes)
        execute("state_5.sqlite", "INSERT INTO threads VALUES (?,?,?,?,?,?,?,?)", tuple(row.values()))
        return identity

    def turn(thread_id, turn_id="turn-1", **changes):
        row = dict(thread_id=thread_id, turn_id=turn_id, rollout_ordinal=1,
                   status="completed", error_json=None, started_at=100,
                   completed_at=200, duration_ms=100, first_user_item_id=None,
                   final_agent_item_id=None)
        row.update(changes)
        execute("thread_history_1.sqlite", "INSERT INTO thread_turns VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(row.values()))
        return row

    def item(thread_id, turn_id, item_id, item_type, data, ordinal=1, created=150):
        execute("thread_history_1.sqlite", "INSERT INTO thread_items VALUES (?,?,?,?,?,?,?)",
                (thread_id, turn_id, item_id, item_type, json.dumps(data), ordinal, created))

    return SimpleNamespace(thread=thread, turn=turn, item=item, execute=execute)


@pytest.fixture
def bound_project(bridge, store, tmp_path, capsys):
    project = tmp_path / "project"
    project.mkdir()
    identity = store.thread(cwd=str(project))
    args = bridge.build_parser().parse_args(["bind", "--thread", identity, "--project", str(project)])
    assert bridge.cmd_bind(args) == 0
    capsys.readouterr()
    return project, identity
