# codex-pair

A split-screen pair programming bridge: Antigravity plans and reviews, while Codex Desktop implements bounded task specifications and runs verification.

**English** | [简体中文](./README.zh-CN.md)

[![CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](./pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/runtime-stdlib--only-blue)](./scripts/codex_bridge.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](./LICENSE)

## Why codex-pair / Core Principles

Two agents can help each other when responsibility, scope, and evidence stay clear. codex-pair turns that collaboration into explicit rounds rather than an unbounded exchange of prompts.

1. **Single Writer.** Codex owns business code edits. Antigravity explores the codebase, specifies the change, reviews the diff, and independently runs verification. Avoid concurrent edits to the same implementation.
2. **Spec-Driven Dispatch.** Put the goal, allowed/forbidden files, constraints, mandatory verification commands, and report format in `<project>/.codex-bridge/task.md`. The bridge queues a short instruction pointing to that file instead of embedding the entire specification in a CLI argument.
3. **Event-Driven Background Execution / Zero Polling.** Antigravity launches one background `run` or `wait` command and receives its completion notification. It should not repeatedly call status tools while waiting. The Python bridge itself checks local hooks/SQLite/rollout files once per second; this principle does not mean the bridge has no internal polling.
4. **Independent Verification.** A final agent message is evidence to review, not acceptance by itself. Inspect actual changes and run the specified commands before accepting a round or drafting the next one.
5. **Hard Circuit Breakers.** Enforce the round cap, reject an active turn by default, and stop on approval/timeout/failure signals. Stagnation checks apply at terminal completion; three missing pre-dispatch guards are documented below.

Bridge state, task files, and reports live under `.codex-bridge/`. Its generated `.gitignore` contains `*`, keeping bridge artifacts out of ordinary Git tracking. This does not remove artifacts that were already tracked. Git ground-truth reporting falls back to a filesystem snapshot when a Git repository is unavailable.

## Architecture & Pairing Loop

```mermaid
sequenceDiagram
    actor U as User
    participant A as Antigravity
    participant T as task.md
    participant B as codex_bridge.py
    participant C as Codex Desktop
    participant H as codex_hook.py
    participant D as Local SQLite
    U->>A: Request a bounded change
    A->>T: Write scope and verification commands
    A->>B: Launch run as one background command
    B->>C: Queue short task file instruction
    C->>T: Read the specification
    C->>C: Implement and verify
    C->>H: Stop or PermissionRequest event
    H-->>B: Append local lifecycle JSONL
    C->>D: Persist turn status and items
    B->>D: Read authoritative turn details
    alt Approval or progress needs attention
        B-->>A: Exit 3 report and command completion wakeup
        A-->>U: Request inspection or approval in Desktop
        U->>C: Approve or unblock the existing turn
        A->>B: Launch wait for the same round
        B->>D: Resume observation without queueing
        B-->>A: Final report and completion wakeup
    else Terminal result
        B-->>A: Final report and completion wakeup
    end
    A->>A: Independently inspect changes and run checks
    A-->>U: Report verified outcome or blocker
```

The bridge returns reports and process exit codes. Antigravity's host supplies the background-command wakeup; the script does not send its own desktop notification or grant permissions.

## Triple-Layer Completion & Approval Detection

| Layer | Source and behavior |
| --- | --- |
| Lifecycle hooks | `Stop` and `PermissionRequest` append JSONL under `$CODEX_HOME/bridge-events/<session_id>.jsonl`. With a valid invocation, the hook writes exactly `{}\n` to stdout and exits 0, even if input parsing or event logging fails. This is a no-op/pass-through response, not approval. |
| Local SQLite | `state_5.sqlite` supplies thread metadata; `thread_history_1.sqlite` supplies `thread_turns` and `thread_items`; `queue_1.sqlite` supplies `queued_items` counts. Connections use read-only SQLite URIs. |
| Legacy rollout | `rollout-*.jsonl` is read incrementally by byte offset, processing complete newline-terminated JSON objects and ignoring malformed lines. `event_msg` / `task_complete` is the completion signal; `.zst` files are not decoded. |

SQLite terminal states (`completed`, `failed`, `interrupted`) take precedence when available. A Stop hook can finalize after a 3-second grace period if terminal SQLite state has not appeared. PermissionRequest gets a 2.5-second grace period before returning `NEED_HUMAN_APPROVAL`; subsequent activity or Stop can clear it. Legacy completion is consulted only when no new SQLite turn is found.

Baselines record existing turn IDs and hook/rollout offsets before dispatch, preventing an ordinary old completion from satisfying a new round. Reports include the final message, available executed commands, file changes, errors, and Git/filesystem evidence. Hook-only and legacy results contain less detail, so independent verification remains essential.

The hook sanitizes the event filename and truncates `tool_input` after 600 characters and the final-message excerpt after 1,200 characters, adding a truncation suffix. Logs can still contain command inputs, paths, and message excerpts; they are not credential-redacted. Keep private logs out of published material and replace credentials with `<REDACTED>` before sharing.

## Quick Start & Setup

### Prerequisites and checkout

Use Python **3.11+**, Antigravity, and an installed, signed-in Codex Desktop with a target chat open in the intended project. The scripts use only the Python standard library; pytest is a development dependency. This is a standalone `scripts/` repository, not a package that needs `pip install -e .`.

```powershell
git clone https://github.com/TanGitHub0620/codex-pair.git
cd codex-pair
$PAIR = (Get-Location).Path
$BRIDGE = Join-Path $PAIR "scripts\codex_bridge.py"
```

Run directly from the checkout, or install the repository's contents as an Antigravity Skill at `~/.gemini/config/skills/codex-pair`. Keep [SKILL.md](./SKILL.md), `scripts/`, and `resources/` together so the bridge can find its [task template](./resources/task_template.md). In the installed layout:

```powershell
$BRIDGE = "$HOME\.gemini\config\skills\codex-pair\scripts\codex_bridge.py"
```

Choose one layout and keep its absolute path stable. Do not overwrite an existing live Skill installation without reviewing its contents.

### Configure lifecycle hooks

Merge the entries from [examples/hooks.json](./examples/hooks.json) into `~/.codex/hooks.json`, preserving other hooks. **Stop has no `matcher`; only PermissionRequest has `"matcher": ".*"`.** Both command hooks specify `"timeout": 10`.

Replace `<PATH_TO_CODEX_PAIR>` with the checkout or installed Skill's actual absolute path, and replace `python` with the intended Python executable if necessary. Quote executable/script paths correctly when they contain spaces; the placeholder example is not ready to run unchanged. The commands invoke `scripts/codex_hook.py --event Stop` and `--event PermissionRequest` respectively. Reload the hook configuration in the client as needed.

Both scripts honor `CODEX_HOME`; without it they use `~/.codex`. If you select a custom home, use the same environment for the bridge and Codex Desktop/hook processes, and put the hooks configuration there. A shell-only environment change does not update an already running Desktop process.

`CODEX_BRIDGE_EXE` can select an existing Codex executable explicitly. Automatic discovery checks local app-server-daemon releases, `CODEX_CLI_PATH` in the local configuration, WindowsApps, and PATH. Codex must support the `queue` command used by the bridge.

### End-to-end PowerShell flow

Replace the project and thread placeholders below. Use a thread ID or name returned by `list`, not the illustrative UUID `00000000-0000-4000-8000-000000000001`.

```powershell
$PROJECT = (Resolve-Path "<PROJECT_DIR>").Path
python $BRIDGE list --cwd "$PROJECT"
$THREAD = "<THREAD_ID_OR_NAME>"
python $BRIDGE bind --thread "$THREAD" --project "$PROJECT" --max-rounds 5

# bind creates task.md from resources/task_template.md if it is missing.
# Write the specific goal, file scope, constraints, verification, and report format.
notepad "$PROJECT\.codex-bridge\task.md"

python $BRIDGE run --project "$PROJECT" --dry-run
python $BRIDGE run --project "$PROJECT"
$RESULT = $LASTEXITCODE
```

Review the task before dispatch. `run --dry-run` does not queue a message or increment the round, but the task-file path still archives the task under `.codex-bridge/rounds/`; it is not entirely free of filesystem writes. A real successful queue increments `round` and persists `pending_run` before waiting. The default `task.md` dispatch wrapper is **Simplified Chinese** and points Codex to the file; it does not inline the task contents.

For a custom English dispatch instruction, use `--message`; it replaces the task-file wrapper, normalizes multiline input into one line, and skips task-file validation/archiving. Include your specification path or sufficient scope yourself:

```powershell
python $BRIDGE run --project "$PROJECT" --message "Read .codex-bridge/task.md, implement only its allowed scope, run its verification commands, and report results."
```

If `$RESULT` is 3, inspect the reported status and ask the user to approve or unblock the existing turn in Codex Desktop. After the user confirms, resume the **same round**:

```powershell
python $BRIDGE wait --project "$PROJECT"
python $BRIDGE status --project "$PROJECT" --json
```

Do not use another `run` to resume an approval wait: it can duplicate a task. `wait` does not consume another round; with no pending record it can attach to a latest `inProgress` turn. With neither, it returns 0 without waiting.

After a cap or stagnation stop, summarize the evidence and obtain explicit user direction before resetting. Only then:

```powershell
python $BRIDGE reset --project "$PROJECT" --max-rounds 5
```

For Antigravity orchestration, [SKILL.md](./SKILL.md) specifies the host's `run_command` settings `IsDaemon=false`, `WaitMsBeforeAsync=5000`, and `NotificationTimeoutSeconds=660`. Launch one `run`/`wait`, stop making polling calls after it backgrounds, and let the host wake the reviewer. These are host-tool settings, not Python CLI flags. If you increase bridge timeouts, adjust the host notification window accordingly.

## CLI Reference

All six subcommands are invoked as `python scripts/codex_bridge.py COMMAND ...`. Use `--help` or `COMMAND --help` for parser help. Time values are seconds.

| Command | Parameters and defaults |
| --- | --- |
| `list` | `--limit 20`; `--cwd ""` means no workspace filter; `--all` includes archived threads (default false); `--json` (default false). Results are ordered by most recently updated; the limit is applied before the optional cwd filter. |
| `bind` | Required `--thread`; `--project .`; `--max-rounds 5`; `--timeout 600`; `--idle-timeout 240`; `--queue-start-timeout 45`; `--stagnant-limit 2`. Creates/replaces binding state and creates a task template only if missing. |
| `status` | `--project .`; `--json` (default false). Shows binding, counters, pending flag, latest turn, queued count, executable/hook discovery, and workspace evidence. |
| `reset` | `--project .`; `--max-rounds` defaults to no change. Resets round/stagnation/error counters and clears pending state while keeping the bound thread. It does not cancel a Desktop turn or clear the actual queue. |
| `run` | `--project .`; `--task-file ""` selects `.codex-bridge/task.md`; `--message ""` overrides the task-file flow; `--timeout` and `--idle-timeout` default to bound settings. Boolean flags default false: `--no-resume`, `--force`, `--dry-run`, `--json`. `--force` bypasses only the active-turn check, not the round cap. |
| `wait` | `--project .`; `--timeout` and `--idle-timeout` default to bound settings; `--json` defaults false. Resumes pending/current work without dispatching. Queue-start timeout comes from the binding. |

Thread resolution accepts an exact UUID, exact `/rename` name, exact title, a unique UUID prefix of at least six characters, or a unique active-thread name/title substring. Ambiguous prefixes/substrings raise errors. Exact name/title matches prefer active threads, then the latest update.

`run` calls `codex queue --thread ... --resume --message ...`; `--no-resume` omits `--resume`. The queue subprocess has a 60-second timeout. Bound wait defaults are 600 seconds total, 240 seconds without activity, 45 seconds waiting for a new turn, and a stagnation limit of two terminal rounds. These do not impose a deadline on a Codex task after the bridge returns; timeout/approval exits preserve pending work for `wait`.

## Exit Codes & Status Reference

Read both the process exit code and report `status`/`alerts`; some utility commands print plain text or JSON summaries without a `STATUS` field.

| Exit | Actual report status / condition | Recommended action |
| --- | --- | --- |
| `0` | `COMPLETED`; successful utility commands, dry run, or `wait` with nothing pending can also return 0 without a status report. | Independently verify completion; inspect alerts before starting another round. |
| `1` | Handled setup/input failures such as a missing binding/project/task, invalid thread selection in `bind`, or missing executable; usually `ERROR:` text, no structured status. | Correct the setup or specification; do not treat it as task completion. |
| `2` | `CIRCUIT_BREAKER_MAX_ROUNDS`; a terminal `COMPLETED` report can also return 2 when it includes a `STAGNATION_DETECTED` alert. | Stop automatic dispatch. Ask the user before `reset`. |
| `3` | `THREAD_BUSY`, `NEED_HUMAN_APPROVAL`, `QUEUED_NOT_STARTED`, `IDLE_TIMEOUT`, `TIMEOUT`. | Inspect Desktop and the report, obtain the required user action, then use `wait` for existing work. |
| `4` | `QUEUE_FAILED`, `CODEX_FAILED`, `CODEX_INTERRUPTED`. | Inspect queue output/error details and consult the user before retrying. |

`STAGNATION_DETECTED` and `MAX_ROUNDS_REACHED` are **alerts**, not standalone `status` values in the current implementation. Reaching the cap during a completed round adds `MAX_ROUNDS_REACHED` without necessarily changing exit 0; the next `run` is blocked. Stagnation changes a successful terminal exit to 2, while failed/interrupted exits remain 4. Argparse usage errors can also exit 2 without a circuit-breaker report, and uncaught runtime errors are not guaranteed to produce a structured report.

## Platform Scope & Known Limitations

The integration targets **Windows with Codex Desktop**, where it has been used on a real project. The Ubuntu/Windows test matrix covers isolated Python behavior; it is not proof of live Desktop integration on every platform. Discovery and path handling contain Windows-specific assumptions.

The bridge reads Codex Desktop's internal SQLite schemas and uses its local queue CLI. Upstream schema/command changes can require adaptation. Legacy JSONL is a limited fallback, not a guarantee of compatibility with every Desktop release or compressed transcript. `hooks_installed()` checks for the two event keys, not the validity of every configured command.

Three required pre-dispatch guards are **not implemented**, tracked as strict expected failures in [test_codex_bridge.py](./tests/test_codex_bridge.py):

| Missing guard | Current behavior / operational consequence |
| --- | --- |
| `stagnant_rounds >= stagnant_limit` before dispatch | Checked when terminal rounds finish, not at entry to `cmd_run`; a caller that ignores the prior exit can dispatch again. |
| Existing `pending_run` | Not rejected before a new `run`; another successful dispatch can replace the pending record. Resume with `wait` instead. |
| Nonempty `queued_items` | Counts appear in status and queue-start timeout reports, but a queued item alone does not prevent another dispatch. |

Strict `xfail` keeps these defects visible; an unexpected pass fails the test so the marker must be revisited when a fix lands. A passing CI job does not mean these guards exist. Use one orchestrator per project and respect every returned stop/approval/failure signal. State writes use atomic replacement but there is no cross-process dispatch lock.

Other boundaries: default task-file wrapper text is Chinese; use `--message` for an English instruction. Dry runs can write task archives. Resetting clears bridge pending state without cancelling real work. Non-Git workspace fingerprints use file size and modification time rather than hashing every file's contents. Completion signals and reported commands do not replace code review or verification.

## Repository Structure & Development

```text
codex-pair/
├── SKILL.md                      # Antigravity orchestration workflow
├── scripts/
│   ├── codex_bridge.py            # dispatch, observation, state and reports
│   └── codex_hook.py              # fail-open lifecycle event recorder
├── resources/task_template.md    # five-section round specification
├── examples/hooks.json           # Stop and PermissionRequest configuration
├── tests/
│   ├── conftest.py               # script loading and isolated SQLite fixtures
│   ├── test_codex_hook.py         # protocol, input/error cases and subprocess smoke
│   └── test_codex_bridge.py       # readers, state, guards and virtual-clock waits
├── pyproject.toml                # metadata and pytest configuration
├── .github/workflows/ci.yml      # two OSes by two Python versions
└── LICENSE

<project>/.codex-bridge/
├── .gitignore                    # ignores bridge artifacts
├── task.md
├── state.json                    # binding, counters, pending offsets and history
└── rounds/                       # task archives and JSON result reports
```

From the checkout root:

```powershell
python -m pip install --upgrade pip pytest
python -m py_compile scripts/codex_bridge.py scripts/codex_hook.py
pytest -q
```

[CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml) defines `ubuntu-latest` / `windows-latest` × Python `3.11` / `3.13`, runs syntax compilation, then `python -m pytest -q`. Tests use temporary `CODEX_HOME` directories and synthetic SQLite databases, never the real `~/.codex` databases. Bridge subprocess calls/discovery are mocked; the actual subprocess smoke test runs only the Hook with its temporary home. Virtual clocks avoid real approval/timeout sleeps. Three strict `xfail` cases track the guard gaps above.

## Real-World Usage & License

codex-pair has been used to coordinate real development of [RecallVault](https://github.com/TanGitHub0620/recallvault), a local Markdown knowledge vault and memory MCP server. That project illustrates the architect/specification → implementation/testing → independent review loop; it is not a runtime dependency.

[Repository](https://github.com/TanGitHub0620/codex-pair) · [Issues](https://github.com/TanGitHub0620/codex-pair/issues) · [MIT License](./LICENSE)
