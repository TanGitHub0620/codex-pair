# codex-pair

双屏结对编程桥接工具：Antigravity 负责规划和审查，Codex Desktop 按有明确边界的任务单实现并运行验收。

[English](./README.md) | **简体中文**

[![CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](./pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/runtime-stdlib--only-blue)](./scripts/codex_bridge.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](./LICENSE)

## 为什么选择 codex-pair / 核心原则

当职责、范围和证据都清楚时，两个智能体可以有效协作。codex-pair 将协作组织为明确的轮次，避免无边界地互相发送提示词。

1. **单写入者（Single Writer）。** Codex 负责业务代码修改；Antigravity 负责探索代码库、编写任务单、审查差异并独立运行验收，避免双方同时修改同一份实现。
2. **任务单驱动（Spec-Driven Dispatch）。** 将目标、允许/禁止修改的文件、约束、必跑验收命令和汇报格式写入 `<project>/.codex-bridge/task.md`。桥接脚本只派发指向该文件的简短指令，不把完整任务单塞进 CLI 参数。
3. **事件驱动的后台执行 / 外层零轮询。** Antigravity 启动一次后台 `run` 或 `wait`，等待命令完成通知，不反复调用状态工具。Python 桥接脚本内部仍每秒检查本地 Hook、SQLite 和 rollout 文件；这里的“零轮询”不表示脚本内部没有检查循环。
4. **独立验收（Independent Verification）。** 智能体的最终消息是待核实的证据，不等于验收通过。接收一轮结果或编写下一轮任务单前，应检查实际改动并亲自执行指定命令。
5. **硬熔断（Hard Circuit Breakers）。** 执行轮数上限，默认拒绝向活跃 Turn 派发，并在审批、超时、失败信号处停止。停滞检查发生在终态结算时；尚缺失的三项派发前守卫详见下文。

状态、任务单和报告保存在 `.codex-bridge/`。自动生成的 `.gitignore` 含 `*`，使桥接产物不进入常规 Git 跟踪；它不会移除已经被跟踪的文件。没有可用 Git 仓库时，实际工作区变化报告回退为文件系统快照。

## 架构与结对循环

```mermaid
sequenceDiagram
    actor U as 用户
    participant A as Antigravity
    participant T as task.md
    participant B as codex_bridge.py
    participant C as Codex Desktop
    participant H as codex_hook.py
    participant D as 本地 SQLite
    U->>A: 提出有明确边界的改动
    A->>T: 写入范围与验收命令
    A->>B: 启动一次后台 run
    B->>C: 入队指向任务单的简短指令
    C->>T: 读取任务单
    C->>C: 实现并验收
    C->>H: Stop 或 PermissionRequest 事件
    H-->>B: 追加本地生命周期 JSONL
    C->>D: 保存 Turn 状态与条目
    B->>D: 读取权威 Turn 明细
    alt 需要审批或检查进展
        B-->>A: Exit 3 报告与命令完成唤醒
        A-->>U: 请用户在 Desktop 检查或审批
        U->>C: 审批或解除当前任务阻塞
        A->>B: 对同一轮启动 wait
        B->>D: 恢复观察而不重复派发
        B-->>A: 最终报告与完成唤醒
    else 终态结果
        B-->>A: 最终报告与完成唤醒
    end
    A->>A: 独立检查改动并执行验收
    A-->>U: 汇报已验证结果或阻塞
```

桥接脚本返回报告和进程退出码；后台命令唤醒由 Antigravity 宿主提供，脚本本身不发送桌面通知，也不会授予权限。

## 三层完成与审批检测

| 层级 | 来源与行为 |
| --- | --- |
| 生命周期 Hook | `Stop`、`PermissionRequest` 将 JSONL 追加到 `$CODEX_HOME/bridge-events/<session_id>.jsonl`。有效调用下，即使输入解析或日志写入失败，Hook 仍严格向 stdout 输出 `{}\n` 并退出 0。这是无操作/透传响应，不代表批准权限。 |
| 本地 SQLite | `state_5.sqlite` 提供会话元数据；`thread_history_1.sqlite` 中的 `thread_turns`、`thread_items` 提供轮次及条目；`queue_1.sqlite` 中的 `queued_items` 提供队列计数。连接使用只读 SQLite URI。 |
| 旧版 rollout | 对 `rollout-*.jsonl` 按字节偏移增量读取，只处理以换行结尾的完整 JSON 对象，忽略损坏行。以 `event_msg` / `task_complete` 作为完成信号，不解码 `.zst` 文件。 |

可用时优先采用 SQLite 的 `completed`、`failed`、`interrupted` 终态。Stop Hook 触发后，若 SQLite 终态尚未出现，经过 3 秒宽限期可通过 Hook 结算。PermissionRequest 经过 2.5 秒宽限期后返回 `NEED_HUMAN_APPROVAL`；后续活动或 Stop 可以清除该等待信号。仅当没有发现新的 SQLite Turn 时，才检查旧版 rollout 完成事件。

派发前记录已有 Turn ID 以及 Hook/rollout 偏移量，避免普通的旧完成事件满足新一轮条件。报告包含最终消息、可提取的执行命令、文件变化、错误，以及 Git/文件系统证据。仅通过 Hook 或旧版日志得到的结果明细较少，因此仍需独立验收。

Hook 会清洗事件文件名，并将 `tool_input` 截断到 600 字符、最终消息片段截断到 1,200 字符，再添加截断后缀。日志仍可能包含命令输入、路径和消息片段，并不执行凭据脱敏。请勿发布私人日志；分享前将凭据替换为 `<REDACTED>`。

## 快速开始与配置

### 前置条件与源码获取

使用 **Python 3.11+**、Antigravity，以及已安装并登录的 Codex Desktop，在目标项目中打开对应聊天。脚本仅使用 Python 标准库，pytest 是开发依赖。本仓库采用独立 `scripts/` 布局，不需要通过 `pip install -e .` 安装为包。

```powershell
git clone https://github.com/TanGitHub0620/codex-pair.git
cd codex-pair
$PAIR = (Get-Location).Path
$BRIDGE = Join-Path $PAIR "scripts\codex_bridge.py"
```

可直接从仓库运行，或将仓库内容安装到 `~/.gemini/config/skills/codex-pair`，作为 Antigravity Skill 使用。保持 [SKILL.md](./SKILL.md)、`scripts/`、`resources/` 的相对布局，使桥接脚本能够找到[任务模板](./resources/task_template.md)。采用 Skill 安装布局时：

```powershell
$BRIDGE = "$HOME\.gemini\config\skills\codex-pair\scripts\codex_bridge.py"
```

选择其中一种布局并保持绝对路径稳定。已有实时 Skill 安装时，应先审查其内容，不要直接覆盖。

### 配置生命周期 Hook

将 [examples/hooks.json](./examples/hooks.json) 中的条目合并到 `~/.codex/hooks.json`，保留已有其他 Hook。**Stop 不包含 `matcher`，只有 PermissionRequest 包含 `"matcher": ".*"`。** 两个 command Hook 均设置 `"timeout": 10`。

将 `<PATH_TO_CODEX_PAIR>` 替换为仓库或已安装 Skill 的实际绝对路径；必要时将 `python` 替换为目标 Python 可执行文件。路径含空格时，应正确引用解释器及脚本路径，不能直接使用未替换的占位示例。两条命令分别调用 `scripts/codex_hook.py --event Stop` 和 `--event PermissionRequest`。按客户端要求重新加载 Hook 配置。

两个脚本均支持 `CODEX_HOME`，未设置时使用 `~/.codex`。使用自定义目录时，桥接脚本与 Codex Desktop/Hook 进程应使用一致的环境，Hook 配置也应放在对应目录。只修改当前终端的环境变量，不会更新已经运行的 Desktop 进程。

可通过 `CODEX_BRIDGE_EXE` 显式指定已存在的 Codex 可执行文件。自动发现依次检查本地 app-server-daemon 发布目录、本地配置中的 `CODEX_CLI_PATH`、WindowsApps 和 PATH。所选 Codex 必须支持桥接脚本使用的 `queue` 命令。

### 完整 PowerShell 流程

替换下方项目和会话占位符。会话 ID 或名称应来自 `list` 的实际结果，不要使用仅用于文档展示的 UUID `00000000-0000-4000-8000-000000000001`。

```powershell
$PROJECT = (Resolve-Path "<PROJECT_DIR>").Path
python $BRIDGE list --cwd "$PROJECT"
$THREAD = "<THREAD_ID_OR_NAME>"
python $BRIDGE bind --thread "$THREAD" --project "$PROJECT" --max-rounds 5

# task.md 缺失时，bind 会从 resources/task_template.md 创建它。
# 写入具体目标、文件范围、约束、验收命令与汇报格式，并保存。
notepad "$PROJECT\.codex-bridge\task.md"

python $BRIDGE run --project "$PROJECT" --dry-run
python $BRIDGE run --project "$PROJECT"
$RESULT = $LASTEXITCODE
```

派发前先审阅任务单。`run --dry-run` 不会入队消息或递增轮数，但走任务单路径时仍会在 `.codex-bridge/rounds/` 下归档任务，并非完全不写文件。真正成功入队后，脚本会先递增 `round` 并持久化 `pending_run`，再进入等待。默认 `task.md` 派发封装为**简体中文**，只引导 Codex 读取文件，不内联整份任务正文。

需要自定义英文指令时使用 `--message`：它替换任务单派发封装，将多行输入合并为一行，并跳过任务文件验证和归档。应自行包含任务单路径或足够清晰的范围：

```powershell
python $BRIDGE run --project "$PROJECT" --message "Read .codex-bridge/task.md, implement only its allowed scope, run its verification commands, and report results."
```

若 `$RESULT` 为 3，先检查报告状态，并请用户在 Codex Desktop 中审批或解除当前 Turn 的阻塞。用户确认后，继续观察**同一轮**：

```powershell
python $BRIDGE wait --project "$PROJECT"
python $BRIDGE status --project "$PROJECT" --json
```

不要用另一次 `run` 恢复审批等待，否则可能重复派发。`wait` 不消耗新轮次；没有 pending 记录时，可附着到最新的 `inProgress` Turn；两者均不存在时返回 0，不继续等待。

因上限或停滞而停止时，先汇报证据并取得用户明确指示，再重置计数。得到授权后才执行：

```powershell
python $BRIDGE reset --project "$PROJECT" --max-rounds 5
```

Antigravity 编排应遵循 [SKILL.md](./SKILL.md) 的宿主 `run_command` 设置：`IsDaemon=false`、`WaitMsBeforeAsync=5000`、`NotificationTimeoutSeconds=660`。启动一次 `run`/`wait`，后台化后停止轮询工具，等待宿主唤醒审查者。这些是宿主工具参数，不是 Python CLI 开关。提高桥接超时值时，应同步调整宿主通知窗口。

## CLI 命令参考

六个子命令的调用形式均为 `python scripts/codex_bridge.py COMMAND ...`，可使用 `--help` 或 `COMMAND --help` 查看解析器帮助。时间单位均为秒。

| 命令 | 参数与默认值 |
| --- | --- |
| `list` | `--limit 20`；`--cwd ""` 表示不按工作区过滤；`--all` 包含已归档会话，默认为 false；`--json` 默认为 false。按最近更新时间排序，先限制数量，再执行可选 cwd 过滤。 |
| `bind` | 必填 `--thread`；`--project .`；`--max-rounds 5`；`--timeout 600`；`--idle-timeout 240`；`--queue-start-timeout 45`；`--stagnant-limit 2`。创建或替换绑定状态，仅在任务单缺失时创建模板。 |
| `status` | `--project .`；`--json` 默认为 false。显示绑定、计数、pending 标志、最新 Turn、队列数量、可执行文件/Hook 发现结果及工作区证据。 |
| `reset` | `--project .`；`--max-rounds` 默认不改原上限。重置轮数、停滞和错误计数并清除 pending，保留已绑定会话；不会取消 Desktop Turn 或清空真实队列。 |
| `run` | `--project .`；`--task-file ""` 表示使用 `.codex-bridge/task.md`；`--message ""` 可替换任务单流程；`--timeout`、`--idle-timeout` 默认继承绑定设置。布尔开关均默认 false：`--no-resume`、`--force`、`--dry-run`、`--json`。`--force` 仅绕过活跃 Turn 检查，不绕过轮数上限。 |
| `wait` | `--project .`；`--timeout`、`--idle-timeout` 默认继承绑定设置；`--json` 默认为 false。不重新派发，仅恢复观察当前任务；队列启动超时沿用绑定设置。 |

会话解析支持精确 UUID、精确 `/rename` 名称、精确标题、至少六字符且唯一的 UUID 前缀，或唯一的活跃会话名称/标题子串。前缀或子串有歧义时会报错；精确名称/标题存在多个结果时，优先未归档会话，再取最近更新项。

`run` 调用 `codex queue --thread ... --resume --message ...`，`--no-resume` 可移除 `--resume`。入队子进程超时为 60 秒。绑定默认设置为：总等待 600 秒、无活动等待 240 秒、新 Turn 启动等待 45 秒，连续停滞终态轮次上限为 2。这些超时不会在桥接返回后强制结束 Codex 任务；超时或审批退出会保留 pending，供 `wait` 恢复。

## 退出码与状态参考

应同时检查进程退出码、报告 `status` 与 `alerts`；部分工具命令只输出普通文本或 JSON 摘要，不含 `STATUS` 字段。

| 退出码 | 真实报告状态 / 条件 | 建议处理方式 |
| --- | --- | --- |
| `0` | `COMPLETED`；工具命令成功、dry run，或无待处理任务的 `wait` 也可返回 0，且不含状态报告。 | 独立验收完成结果；开始下一轮前检查告警。 |
| `1` | 已处理的配置/输入问题，例如绑定、项目、任务文件缺失，`bind` 会话选择无效或找不到可执行文件；通常输出 `ERROR:`，没有结构化状态。 | 修正配置或任务单，不应视作任务完成。 |
| `2` | `CIRCUIT_BREAKER_MAX_ROUNDS`；终态报告为 `COMPLETED` 但包含 `STAGNATION_DETECTED` 告警时，也可返回 2。 | 停止自动派发，取得用户同意后才可 `reset`。 |
| `3` | `THREAD_BUSY`、`NEED_HUMAN_APPROVAL`、`QUEUED_NOT_STARTED`、`IDLE_TIMEOUT`、`TIMEOUT`。 | 检查 Desktop 和报告，请用户完成必要操作，再对已有任务执行 `wait`。 |
| `4` | `QUEUE_FAILED`、`CODEX_FAILED`、`CODEX_INTERRUPTED`。 | 检查入队输出或错误详情，重试前与用户确认。 |

当前实现中的 `STAGNATION_DETECTED`、`MAX_ROUNDS_REACHED` 是**告警**，不是独立的 `status` 值。某轮完成时触及轮数上限会添加 `MAX_ROUNDS_REACHED`，不一定改变退出码 0；下一次 `run` 才会被阻止。停滞会将成功终态退出码改为 2，失败或中断仍保持 4。Argparse 参数用法错误也可退出 2，但没有熔断报告；未捕获的运行时异常不保证输出结构化报告。

## 平台范围与已知限制

本集成面向 **Windows + Codex Desktop**，已用于真实项目。Ubuntu/Windows 测试矩阵覆盖隔离的 Python 行为，并不证明每个平台都完成了真实 Desktop 接入验证；可执行文件发现和路径处理仍含 Windows 特有假设。

桥接脚本依赖 Codex Desktop 内部 SQLite schema 与本地入队 CLI，上游字段或命令变化可能需要适配。旧版 JSONL 仅提供有限回退，不保证兼容所有 Desktop 版本或压缩日志。`hooks_installed()` 仅检查两个事件键是否存在，并不验证所有配置命令是否正确。

以下三项派发前守卫**尚未实现**，已在 [test_codex_bridge.py](./tests/test_codex_bridge.py) 中通过严格预期失败跟踪：

| 缺失守卫 | 当前行为 / 使用影响 |
| --- | --- |
| 派发前检查 `stagnant_rounds >= stagnant_limit` | 检查发生在终态轮次结算时，而非 `cmd_run` 入口；调用者忽略前一轮退出码后仍可能继续派发。 |
| 已有 `pending_run` | 新的 `run` 不会因此直接拒绝；再次成功派发可能替换旧 pending 记录，应通过 `wait` 恢复已有任务。 |
| `queued_items` 非空 | `status` 和队列启动超时报告会显示数量，但仅队列非空并不会阻止再次派发。 |

严格 `xfail` 保持缺陷可见，修复后出现意外通过时会让测试失败，提醒移除或调整标记。CI 通过不意味着这些守卫已经存在。每个项目仅使用一个编排者，并遵守每次返回的停止、审批或失败信号。状态文件采用原子替换，但没有跨进程派发锁。

其他边界：默认任务单封装为中文，英文指令可通过 `--message` 提供；dry run 可能写任务归档；reset 清除桥接 pending 但不会取消真实任务；非 Git 工作区指纹基于文件大小和修改时间，不逐个哈希文件正文。完成信号与报告中的命令不能代替代码审查和验收。

## 仓库结构与开发

```text
codex-pair/
├── SKILL.md                      # Antigravity 编排流程
├── scripts/
│   ├── codex_bridge.py            # 派发、观察、状态与报告
│   └── codex_hook.py              # fail-open 生命周期事件记录
├── resources/task_template.md    # 五节式轮次任务单
├── examples/hooks.json           # Stop 与 PermissionRequest 配置
├── tests/
│   ├── conftest.py               # 脚本加载及隔离 SQLite 夹具
│   ├── test_codex_hook.py         # 协议、输入/异常与子进程冒烟
│   └── test_codex_bridge.py       # 读取、状态、守卫和虚拟时钟等待
├── pyproject.toml                # 元数据与 pytest 配置
├── .github/workflows/ci.yml      # 两个系统与两个 Python 版本
└── LICENSE

<project>/.codex-bridge/
├── .gitignore                    # 忽略桥接产物
├── task.md
├── state.json                    # 绑定、计数、待处理偏移与历史
└── rounds/                       # 任务归档与 JSON 结果报告
```

在仓库根目录执行：

```powershell
python -m pip install --upgrade pip pytest
python -m py_compile scripts/codex_bridge.py scripts/codex_hook.py
pytest -q
```

[CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml) 配置 `ubuntu-latest` / `windows-latest` × Python `3.11` / `3.13`，先语法编译，再运行 `python -m pytest -q`。测试使用临时 `CODEX_HOME` 与合成 SQLite，绝不读取真实 `~/.codex` 数据库。桥接进程调用与发现逻辑使用 mock，真实子进程冒烟仅运行 Hook，并使用临时 `CODEX_HOME`。虚拟时钟避免真实的审批或超时睡眠；三项严格 `xfail` 跟踪上述守卫缺口。

## 实战案例与许可证

codex-pair 已用于协调 [RecallVault](https://github.com/TanGitHub0620/recallvault) 的真实开发。RecallVault 是本地 Markdown 知识库与长期记忆 MCP 服务，展示了“架构与任务单 → 实现与测试 → 独立审查”的协作循环，并非本项目的运行时依赖。

[项目仓库](https://github.com/TanGitHub0620/codex-pair) · [问题反馈](https://github.com/TanGitHub0620/codex-pair/issues) · [MIT 许可证](./LICENSE)
