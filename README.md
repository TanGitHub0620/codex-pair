<div align="center">

<img src="./docs/images/banner.png" alt="codex-pair banner" width="100%" />

# codex-pair

**Two agents. One clear spec. A reviewable result.**

Antigravity plans and reviews. Codex Desktop implements and tests. The bridge keeps each round bounded and resumable.

**English** | [简体中文](./README.zh-CN.md)

[![CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](./pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/runtime-stdlib--only-blue)](./scripts/codex_bridge.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](./LICENSE)

[Quick Start](#quick-start) · [Architecture](#architecture) · [Detection](#detection) · [CLI](#cli) · [Exit Codes](#exit-codes) · [Limitations](#limitations)

</div>

## Why codex-pair / Core Principles

- **One spec per round.** Keep scope and mandatory checks in a local `task.md`.
- **Clear ownership.** One agent implements; another reviews and independently verifies.
- **One background command.** Receive completion or approval notifications through Antigravity.
- **Resume after approval.** `wait` observes the same round without sending another task.
- **Bounded dispatch.** Round/stagnation caps and pending/active/queue guards stop accidental loops.
- **Local, stdlib-only tooling.** No Python runtime dependencies; bridge artifacts stay Git-ignored.

### How the workflow compares

| Concern | codex-pair | Manual copy and paste | Single-agent long chat loop |
| --- | --- | --- | --- |
| Scope control | Versionable task file with allowed files and checks | You carry and reconcile the specification | Scope stays in conversation context |
| Monitoring overhead | One background command and a completion wakeup | Check progress and transfer results manually | Usually return to the same chat for updates |
| Approval recovery | Resume the current round with `wait` | Manually reconnect task and result | Continue within the same agent session |
| Independent verification | Separate reviewer plus explicit commands | You arrange the review and checks | Same agent unless another reviewer is added |
| Circuit breakers | Round/stagnation caps and busy-work guards | Manual checklist or convention | Prompt convention unless controls are added |

### Five collaboration rules

1. **Single Writer:** Codex edits business code; Antigravity specifies and reviews.
2. **Spec-Driven Dispatch:** write a goal, file scope, constraints, verification commands, and report format in `task.md`.
3. **Event-Driven Background Execution / Zero Polling:** launch one host background command and wait for its completion notification.
4. **Independent Verification:** inspect changes and run checks before accepting the result.
5. **Hard Circuit Breakers:** stop on cap, stagnation, approval, timeout, or failure signals; reset only with user direction.

State, tasks, and reports live under `.codex-bridge/`, whose generated `.gitignore` contains `*`. Git ground-truth reporting falls back to a filesystem snapshot outside a Git repository.

<a id="architecture"></a>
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

<a id="detection"></a>
## Triple-Layer Completion & Approval Detection

| Layer | Source and behavior |
| --- | --- |
| Lifecycle hooks | `Stop` and `PermissionRequest` append JSONL under `$CODEX_HOME/bridge-events/<session_id>.jsonl`. With a valid invocation, the hook writes exactly `{}\n` to stdout and exits 0, even if input parsing or event logging fails. This is a no-op/pass-through response, not approval. |
| Local SQLite | `state_5.sqlite` supplies thread metadata; `thread_history_1.sqlite` supplies `thread_turns` and `thread_items`; `queue_1.sqlite` supplies `queued_items` counts. Connections use read-only SQLite URIs. |
| Legacy rollout | `rollout-*.jsonl` is read incrementally by byte offset, processing complete newline-terminated JSON objects and ignoring malformed lines. `event_msg` / `task_complete` is the completion signal; `.zst` files are not decoded. |

SQLite terminal states (`completed`, `failed`, `interrupted`) take precedence when available. A Stop hook can finalize after a 3-second grace period if terminal SQLite state has not appeared. PermissionRequest gets a 2.5-second grace period before returning `NEED_HUMAN_APPROVAL`; subsequent activity or Stop can clear it. Legacy completion is consulted only when no new SQLite turn is found.

Baselines record existing turn IDs and hook/rollout offsets before dispatch, preventing an ordinary old completion from satisfying a new round. Reports include the final message, available executed commands, file changes, errors, and Git/filesystem evidence. Hook-only and legacy results contain less detail, so independent verification remains essential.

The hook sanitizes the event filename and truncates `tool_input` after 600 characters and the final-message excerpt after 1,200 characters, adding a truncation suffix. Logs can still contain command inputs, paths, and message excerpts; they are not credential-redacted. Keep private logs out of published material and replace credentials with `<REDACTED>` before sharing.

<details open>
<summary>A report you can review</summary>

Illustrative output with a fictional thread, files, and timings. A Git workspace shows `GIT GROUND TRUTH`; this example uses the filesystem fallback.

```text
=== CODEX BRIDGE REPORT ===
STATUS: COMPLETED
ROUND: 2/5
THREAD: 00000000-0000-4000-8000-000000000001 (demo-project)
DURATION_SEC: 3.2
SIGNAL_SOURCE: sqlite
CODE_CHANGED: True

--- CODEX FINAL MESSAGE ---
Implemented the scoped change and ran its verification.

--- COMMANDS EXECUTED (1/1) ---
- [exit=0 | 1200ms] python -m pytest -q

--- WORKSPACE FILE CHANGES (non-git snapshot) ---
added: tests/test_example.py
modified: src/example.py

--- NEXT STEP HINT ---
Independently inspect the changes and run the specified checks.
```

</details>

<a id="quick-start"></a>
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

<a id="cli"></a>
## CLI Reference

All six subcommands are invoked as `python scripts/codex_bridge.py COMMAND ...`. Use `--help` or `COMMAND --help` for parser help. Time values are seconds.

| Command | Parameters and defaults |
| --- | --- |
| `list` | `--limit 20`; `--cwd ""` means no workspace filter; `--all` includes archived threads (default false); `--json` (default false). Results are ordered by most recently updated; the limit is applied before the optional cwd filter. |
| `bind` | Required `--thread`; `--project .`; `--max-rounds 5`; `--timeout 600`; `--idle-timeout 240`; `--queue-start-timeout 45`; `--stagnant-limit 2`. Creates/replaces binding state and creates a task template only if missing. |
| `status` | `--project .`; `--json` (default false). Shows binding, counters, pending flag, latest turn, queued count, executable/hook discovery, and workspace evidence. |
| `reset` | `--project .`; `--max-rounds` defaults to no change. Resets round/stagnation/error counters and clears pending state while keeping the bound thread. It does not cancel a Desktop turn or clear the actual queue. |
| `run` | `--project .`; `--task-file ""` selects `.codex-bridge/task.md`; `--message ""` overrides the task-file flow; `--timeout` and `--idle-timeout` default to bound settings. Boolean flags default false: `--no-resume`, `--force`, `--dry-run`, `--json`. `--force` bypasses pending/active/queue checks, never round or stagnation caps. |
| `wait` | `--project .`; `--timeout` and `--idle-timeout` default to bound settings; `--json` defaults false. Resumes pending/current work without dispatching. Queue-start timeout comes from the binding. |

Thread resolution accepts an exact UUID, exact `/rename` name, exact title, a unique UUID prefix of at least six characters, or a unique active-thread name/title substring. Ambiguous prefixes/substrings raise errors. Exact name/title matches prefer active threads, then the latest update.

`run` calls `codex queue --thread ... --resume --message ...`; `--no-resume` omits `--resume`. The queue subprocess has a 60-second timeout. Bound wait defaults are 600 seconds total, 240 seconds without activity, 45 seconds waiting for a new turn, and a stagnation limit of two terminal rounds. These do not impose a deadline on a Codex task after the bridge returns; timeout/approval exits preserve pending work for `wait`.

<a id="exit-codes"></a>
## Exit Codes & Status Reference

Read both the process exit code and report `status`/`alerts`; some utility commands print plain text or JSON summaries without a `STATUS` field.

| Exit | Actual report status / condition | Recommended action |
| --- | --- | --- |
| `0` | `COMPLETED`; successful utility commands, dry run, or `wait` with nothing pending can also return 0 without a status report. | Independently verify completion; inspect alerts before starting another round. |
| `1` | Handled setup/input failures such as a missing binding/project/task, invalid thread selection in `bind`, or missing executable; usually `ERROR:` text, no structured status. | Correct the setup or specification; do not treat it as task completion. |
| `2` | `CIRCUIT_BREAKER_MAX_ROUNDS` or pre-dispatch `STAGNATION_DETECTED`; a terminal `COMPLETED` report can also return 2 with a stagnation alert. | Stop automatic dispatch. Ask the user before `reset`; `--force` cannot bypass these caps. |
| `3` | `THREAD_BUSY` for an active Turn, pending round, or nonempty queue; also `NEED_HUMAN_APPROVAL`, `QUEUED_NOT_STARTED`, `IDLE_TIMEOUT`, `TIMEOUT`. | Inspect Desktop and the report, obtain the required user action, then use `wait` for existing work. |
| `4` | `QUEUE_FAILED`, `CODEX_FAILED`, `CODEX_INTERRUPTED`. | Inspect queue output/error details and consult the user before retrying. |

`STAGNATION_DETECTED` is both a pre-dispatch status and a terminal stagnation alert. The pre-dispatch check applies when `stagnant_limit > 0` and the count reaches that limit. `MAX_ROUNDS_REACHED` remains an alert: hitting the cap during completion adds it without necessarily changing exit 0; the next `run` is blocked. Terminal stagnation changes a successful exit to 2, while failed/interrupted exits remain 4. Argparse usage errors can also exit 2 without a circuit-breaker report; uncaught runtime errors may produce a traceback instead of a report.

<a id="limitations"></a>
## Platform Scope & Known Limitations

**Desktop integration is validated on Windows.** CI covers isolated Python behavior on Ubuntu and Windows; discovery and path handling retain Windows-specific assumptions.

**The local Desktop schema is an integration boundary.** Upstream SQLite or queue-CLI changes may require adaptation. Legacy JSONL covers uncompressed completion events. `hooks_installed()` checks event keys; review the actual Hook commands during setup.

### Dispatch protection

| Guard before `cmd_run` dispatch | Result | `--force` |
| --- | --- | --- |
| Round cap reached | `CIRCUIT_BREAKER_MAX_ROUNDS`, exit 2 | Cannot bypass |
| Stagnation reaches a positive configured limit | `STAGNATION_DETECTED`, exit 2 | Cannot bypass |
| Existing `pending_run` | `THREAD_BUSY`, exit 3 | Explicit bypass |
| Latest Turn is `inProgress` | `THREAD_BUSY`, exit 3 | Explicit bypass |
| Nonempty `queue_1.sqlite` queue for this thread | `THREAD_BUSY`, exit 3 | Explicit bypass |

Rejected dispatches leave persisted state and task archives unchanged. `--force` intentionally allows another message despite busy work and can replace the bridge's pending record; it does not approve permissions or cancel previous work. Guard and force behavior is covered by [test_codex_bridge.py](./tests/test_codex_bridge.py).

Use one orchestrator per project: state replacement is atomic, but dispatch has no cross-process lock. If a queued item has not started and no pending record exists, inspect Desktop first; `wait` attaches only to pending work or an `inProgress` Turn.

<details>
<summary>Execution and recovery details</summary>

- Antigravity's outer workflow uses one background command and a completion wakeup. The bridge internally checks local files/SQLite once per second.
- The default task-file wrapper is Chinese; `--message` supplies a custom English instruction.
- An idle `--dry-run` keeps counters unchanged but can archive the task. The same dispatch guards apply to dry runs.
- Resetting clears bridge pending state without cancelling real work or clearing the queue.
- Non-Git fingerprints use file size and modification time rather than hashing every file body.
- `.codex-bridge/.gitignore` prevents ordinary tracking of new bridge artifacts; it does not untrack existing files.
- Hook/legacy completion carries fewer details than SQLite. Review actual changes and independently run the verification commands.

</details>

## Repository Structure & Development

```text
codex-pair/
├── SKILL.md                      # Antigravity orchestration workflow
├── .gitattributes                # LF text and binary PNG handling
├── docs/images/
│   ├── banner.png                # README hero
│   └── social-preview.png        # repository sharing image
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

[CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml) defines `ubuntu-latest` / `windows-latest` × Python `3.11` / `3.13`, runs syntax compilation, then `python -m pytest -q`. Tests use temporary `CODEX_HOME` directories and synthetic SQLite databases, never the real `~/.codex` databases. Bridge subprocess calls/discovery are mocked; the actual subprocess smoke test runs only the Hook with its temporary home. Virtual clocks avoid real approval/timeout sleeps. Dispatch-guard tests assert exit codes, report statuses, unchanged rejected state/archives, and explicit force semantics.

## Real-World Usage & License

codex-pair has been used to coordinate real development of [RecallVault](https://github.com/TanGitHub0620/recallvault), a local Markdown knowledge vault and memory MCP server. That project illustrates the architect/specification → implementation/testing → independent review loop; it is not a runtime dependency.

[Repository](https://github.com/TanGitHub0620/codex-pair) · [Issues](https://github.com/TanGitHub0620/codex-pair/issues) · [MIT License](./LICENSE)
