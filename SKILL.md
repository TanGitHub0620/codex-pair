---
name: codex-pair
description: >-
  Orchestrate split-screen pair programming where Antigravity (Gemini) acts as
  architect/reviewer and Codex Desktop acts as implementer via an atomic local
  bridge script, Codex lifecycle hooks, task specs, and hard circuit breakers.
  Use when the user asks to bind a Codex thread, delegate coding/testing rounds
  to Codex Desktop, continue waiting after approving a Codex permission prompt,
  or check/reset a Codex bridge session.
---

# Codex Split-Screen Pair Programming (`codex-pair`)

Use this workflow when pairing Antigravity (left pane: architect, codebase
explorer, reviewer) with Codex Desktop (right pane: focused implementer &
test runner).

Bridge script: [codex_bridge.py](./scripts/codex_bridge.py)
Task template: [task_template.md](./resources/task_template.md)

## Non-Negotiable Rules

1. **Single Writer Principle**:
   - **Codex owns business code edits.**
   - **Antigravity owns**: reading the codebase, architecture/planning, writing
     `<project>/.codex-bridge/task.md`, reviewing `git diff`, and running
     read-only verification/test commands.
   - Do **not** directly edit business source files while paired with Codex
     unless the user explicitly tells you to take over.
2. **Spec-Driven Dispatch (Never Stuff Long Prompts into CLI)**:
   - Write each round's clear, bounded specification into
     `<project>/.codex-bridge/task.md` using [task_template.md](./resources/task_template.md).
   - Every task spec must include: single clear goal, allowed/forbidden file
     scope, concrete constraints, and **mandatory verification commands**.
3. **Event-Driven Background Execution (Zero Polling)**:
   - Launch `codex_bridge.py run` (or `wait`) via `run_command` with
     `IsDaemon=false`, `WaitMsBeforeAsync=5000`, and
     `NotificationTimeoutSeconds=660`.
   - Stop calling tools once it backgrounds; Antigravity automatically wakes
     you up when the command finishes. Never poll in a loop.
4. **Independent Verification (Trust but Verify)**:
   - Never close a task solely based on `CODEX FINAL MESSAGE`.
   - Always inspect `git diff` / changed files and run verification commands
     yourself before declaring done or writing the next round's `task.md`.
5. **Respect Hard Circuit Breakers**:
   - **Exit 2 (`CIRCUIT_BREAKER_MAX_ROUNDS` / `STAGNATION_DETECTED`)**: Stop
     looping immediately. Summarize what succeeded, what is stuck, and ask the
     user before ever running `reset`.
   - **Exit 3 (`NEED_HUMAN_APPROVAL` / `IDLE_TIMEOUT` / `QUEUED_NOT_STARTED` /
     `TIMEOUT` / `THREAD_BUSY`)**: Notify the user to inspect or approve the
     prompt in Codex Desktop. Once the user confirms, call **`wait`** (not
     `run`) to resume monitoring the same round without duplicating messages.
   - **Exit 4 (`CODEX_FAILED` / `CODEX_INTERRUPTED` / `QUEUE_FAILED`)**:
     Inspect `CODEX ERROR` (e.g. quota limit, manual interrupt) and check with
     the user before retrying.

## Standard Procedure

All commands below use:
```powershell
# Replace with your actual checkout or installed skill path if different
$BRIDGE = "$HOME\.gemini\config\skills\codex-pair\scripts\codex_bridge.py"
```

### 1. Discover & Bind a Codex Thread (Once per Project/Session)

If the user has not given a Thread ID or `/rename` name, list recent threads
matching the current workspace:

```powershell
python $BRIDGE list --cwd "<PROJECT_DIR>"
```

Bind the workspace to the chosen thread (accepts UUID, `/rename` name, title,
or unique UUID prefix; default hard cap is 5 rounds):

```powershell
python $BRIDGE bind --thread "<THREAD_ID_OR_NAME>" --project "<PROJECT_DIR>" --max-rounds 5
```

Confirm binding health:

```powershell
python $BRIDGE status --project "<PROJECT_DIR>"
```

### 2. Author the Round Task Spec

Write `<PROJECT_DIR>\.codex-bridge\task.md` following
[task_template.md](./resources/task_template.md). Keep each round focused and
verifiable. (`.codex-bridge/.gitignore` automatically keeps bridge files out of
Git.)

### 3. Dispatch & Wait Atomically (Background Task)

Run as a non-daemon background command so Antigravity wakes up automatically on
completion or approval alert:

```powershell
python $BRIDGE run --project "<PROJECT_DIR>"
```

Optional dry-run sanity check before the first real dispatch:

```powershell
python $BRIDGE run --project "<PROJECT_DIR>" --dry-run
```

### 4. Handle Return Status

- **`STATUS: COMPLETED` (exit 0)**:
  1. Review `GIT GROUND TRUTH`, `COMMANDS EXECUTED`, and `CODEX FINAL MESSAGE`.
  2. Independently inspect `git diff` and run verification/test commands.
  3. If acceptance criteria pass -> report final summary to the user.
  4. If issues remain and rounds remain -> update `.codex-bridge/task.md` with
     exact failing evidence/diff feedback and repeat Step 3.
- **`STATUS: NEED_HUMAN_APPROVAL` / `IDLE_TIMEOUT` / `TIMEOUT` / `QUEUED_NOT_STARTED` (exit 3)**:
  1. Tell the user what Codex Desktop needs (include `tool_name` / `tool_input`
     if present).
  2. After the user approves/unblocks Codex Desktop, resume tracking the same
     round with:
     ```powershell
     python $BRIDGE wait --project "<PROJECT_DIR>"
     ```
- **`STATUS: CIRCUIT_BREAKER_MAX_ROUNDS` / `STAGNATION_DETECTED` (exit 2)**:
  - Stop and ask the user for direction. Only reset counters after explicit
    user confirmation:
    ```powershell
    python $BRIDGE reset --project "<PROJECT_DIR>" --max-rounds 5
    ```
