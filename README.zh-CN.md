<div align="center">

<img src="./docs/images/banner.png" alt="codex-pair banner" width="100%" />

# codex-pair

**两个智能体，一份清晰任务单，一份可核验的结果。**

Antigravity 规划与审查，Codex Desktop 实现与测试，桥接脚本为每轮协作限定范围并保留恢复入口。

[English](./README.md) | **简体中文**

[![CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](./pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/runtime-stdlib--only-blue)](./scripts/codex_bridge.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](./LICENSE)

[快速开始](#quick-start) · [架构](#architecture) · [检测机制](#detection) · [CLI](#cli) · [退出码](#exit-codes) · [使用边界](#limitations)

</div>

## 为什么选择 codex-pair / 核心原则

- **一轮一份任务单。** 在本地 `task.md` 写清范围与必跑验收。
- **职责清楚。** 一个智能体实现，另一个审查并独立验证。
- **一次后台调用。** 通过 Antigravity 接收完成或审批通知。
- **审批后继续。** `wait` 恢复同一轮观察，不重复发送任务。
- **有边界的派发。** 轮数、停滞上限与 pending/活跃/队列守卫阻止意外循环。
- **本地标准库工具。** 零第三方 Python 运行时依赖，桥接产物由 Git 忽略。

### 协作方式对比

| 关注点 | codex-pair | 手动复制粘贴 | 单智能体长对话循环 |
| --- | --- | --- | --- |
| 范围控制 | 可版本管理的任务单，明确文件与验收 | 手动传递并核对规格 | 范围保留在对话上下文中 |
| 观察开销 | 一次后台命令与完成唤醒 | 手动检查进度、搬运结果 | 通常回到同一聊天查看更新 |
| 审批中断恢复 | `wait` 继续当前轮次 | 手动衔接任务与结果 | 在同一智能体会话中继续 |
| 独立验收 | 单独的审查者与明确命令 | 自行安排审查和验证 | 默认由同一智能体检查，除非增加审查者 |
| 熔断保护 | 轮数/停滞上限与忙碌守卫 | 手动清单或约定 | 未增加控制时依赖提示词约定 |

### 五条协作规则

1. **单写入者：** Codex 修改业务代码，Antigravity 编写任务并审查。
2. **任务单驱动：** 在 `task.md` 写入目标、文件范围、约束、验收命令和汇报格式。
3. **事件驱动后台执行 / 外层零轮询：** 启动一次宿主后台命令，等待完成通知。
4. **独立验收：** 接收结果前先检查改动并执行验收。
5. **硬熔断：** 遇到上限、停滞、审批、超时或失败信号即停止，重置前取得用户指示。

状态、任务单和报告位于 `.codex-bridge/`，其自动生成的 `.gitignore` 含 `*`。不在 Git 仓库中时，工作区变化报告回退为文件系统快照。

<a id="architecture"></a>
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

<a id="detection"></a>
## 三层完成与审批检测

| 层级 | 来源与行为 |
| --- | --- |
| 生命周期 Hook | `Stop`、`PermissionRequest` 将 JSONL 追加到 `$CODEX_HOME/bridge-events/<session_id>.jsonl`。有效调用下，即使输入解析或日志写入失败，Hook 仍严格向 stdout 输出 `{}\n` 并退出 0。这是无操作/透传响应，不代表批准权限。 |
| 本地 SQLite | `state_5.sqlite` 提供会话元数据；`thread_history_1.sqlite` 中的 `thread_turns`、`thread_items` 提供轮次及条目；`queue_1.sqlite` 中的 `queued_items` 提供队列计数。连接使用只读 SQLite URI。 |
| 旧版 rollout | 对 `rollout-*.jsonl` 按字节偏移增量读取，只处理以换行结尾的完整 JSON 对象，忽略损坏行。以 `event_msg` / `task_complete` 作为完成信号，不解码 `.zst` 文件。 |

可用时优先采用 SQLite 的 `completed`、`failed`、`interrupted` 终态。Stop Hook 触发后，若 SQLite 终态尚未出现，经过 3 秒宽限期可通过 Hook 结算。PermissionRequest 经过 2.5 秒宽限期后返回 `NEED_HUMAN_APPROVAL`；后续活动或 Stop 可以清除该等待信号。仅当没有发现新的 SQLite Turn 时，才检查旧版 rollout 完成事件。

派发前记录已有 Turn ID 以及 Hook/rollout 偏移量，避免普通的旧完成事件满足新一轮条件。报告包含最终消息、可提取的执行命令、文件变化、错误，以及 Git/文件系统证据。仅通过 Hook 或旧版日志得到的结果明细较少，因此仍需独立验收。

Hook 会清洗事件文件名，并将 `tool_input` 截断到 600 字符、最终消息片段截断到 1,200 字符，再添加截断后缀。日志仍可能包含命令输入、路径和消息片段，并不执行凭据脱敏。请勿发布私人日志；分享前将凭据替换为 `<REDACTED>`。

<details open>
<summary>可以逐项核查的终端报告</summary>

以下为使用虚构会话、文件和耗时的格式示例。Git 工作区会显示 `GIT GROUND TRUTH`；此处展示文件系统回退报告。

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

<a id="cli"></a>
## CLI 命令参考

六个子命令的调用形式均为 `python scripts/codex_bridge.py COMMAND ...`，可使用 `--help` 或 `COMMAND --help` 查看解析器帮助。时间单位均为秒。

| 命令 | 参数与默认值 |
| --- | --- |
| `list` | `--limit 20`；`--cwd ""` 表示不按工作区过滤；`--all` 包含已归档会话，默认为 false；`--json` 默认为 false。按最近更新时间排序，先限制数量，再执行可选 cwd 过滤。 |
| `bind` | 必填 `--thread`；`--project .`；`--max-rounds 5`；`--timeout 600`；`--idle-timeout 240`；`--queue-start-timeout 45`；`--stagnant-limit 2`。创建或替换绑定状态，仅在任务单缺失时创建模板。 |
| `status` | `--project .`；`--json` 默认为 false。显示绑定、计数、pending 标志、最新 Turn、队列数量、可执行文件/Hook 发现结果及工作区证据。 |
| `reset` | `--project .`；`--max-rounds` 默认不改原上限。重置轮数、停滞和错误计数并清除 pending，保留已绑定会话；不会取消 Desktop Turn 或清空真实队列。 |
| `run` | `--project .`；`--task-file ""` 表示使用 `.codex-bridge/task.md`；`--message ""` 可替换任务单流程；`--timeout`、`--idle-timeout` 默认继承绑定设置。布尔开关均默认 false：`--no-resume`、`--force`、`--dry-run`、`--json`。`--force` 绕过 pending/活跃/队列检查，不能绕过轮数或停滞上限。 |
| `wait` | `--project .`；`--timeout`、`--idle-timeout` 默认继承绑定设置；`--json` 默认为 false。不重新派发，仅恢复观察当前任务；队列启动超时沿用绑定设置。 |

会话解析支持精确 UUID、精确 `/rename` 名称、精确标题、至少六字符且唯一的 UUID 前缀，或唯一的活跃会话名称/标题子串。前缀或子串有歧义时会报错；精确名称/标题存在多个结果时，优先未归档会话，再取最近更新项。

`run` 调用 `codex queue --thread ... --resume --message ...`，`--no-resume` 可移除 `--resume`。入队子进程超时为 60 秒。绑定默认设置为：总等待 600 秒、无活动等待 240 秒、新 Turn 启动等待 45 秒，连续停滞终态轮次上限为 2。这些超时不会在桥接返回后强制结束 Codex 任务；超时或审批退出会保留 pending，供 `wait` 恢复。

<a id="exit-codes"></a>
## 退出码与状态参考

应同时检查进程退出码、报告 `status` 与 `alerts`；部分工具命令只输出普通文本或 JSON 摘要，不含 `STATUS` 字段。

| 退出码 | 真实报告状态 / 条件 | 建议处理方式 |
| --- | --- | --- |
| `0` | `COMPLETED`；工具命令成功、dry run，或无待处理任务的 `wait` 也可返回 0，且不含状态报告。 | 独立验收完成结果；开始下一轮前检查告警。 |
| `1` | 已处理的配置/输入问题，例如绑定、项目、任务文件缺失，`bind` 会话选择无效或找不到可执行文件；通常输出 `ERROR:`，没有结构化状态。 | 修正配置或任务单，不应视作任务完成。 |
| `2` | `CIRCUIT_BREAKER_MAX_ROUNDS` 或派发前的 `STAGNATION_DETECTED`；终态 `COMPLETED` 含停滞告警时也可返回 2。 | 停止自动派发，取得用户同意后才可 `reset`；`--force` 无法绕过这些上限。 |
| `3` | 活跃 Turn、未结轮次或非空队列对应的 `THREAD_BUSY`，以及 `NEED_HUMAN_APPROVAL`、`QUEUED_NOT_STARTED`、`IDLE_TIMEOUT`、`TIMEOUT`。 | 检查 Desktop 和报告，请用户完成必要操作，再对已有任务执行 `wait`。 |
| `4` | `QUEUE_FAILED`、`CODEX_FAILED`、`CODEX_INTERRUPTED`。 | 检查入队输出或错误详情，重试前与用户确认。 |

`STAGNATION_DETECTED` 既是派发前状态，也是终态停滞告警。派发前检查在 `stagnant_limit > 0` 且计数达到该阈值时触发。`MAX_ROUNDS_REACHED` 仍是告警：完成某轮时达到上限会添加它，不一定改变退出码 0，下一次 `run` 才会被阻止。终态停滞将成功退出码改为 2，失败或中断仍保持 4。Argparse 参数用法错误也可退出 2，但没有熔断报告；未捕获的运行时异常可能输出 traceback，而非结构化报告。

<a id="limitations"></a>
## 平台范围与已知限制

**Desktop 接入已在 Windows 实机验证。** CI 覆盖 Ubuntu 与 Windows 上隔离的 Python 行为，可执行文件发现和路径处理仍包含 Windows 特有假设。

**Desktop 本地 schema 是集成边界。** 上游 SQLite 或入队 CLI 变化可能需要适配。旧版 JSONL 支持未压缩的完成事件回退；`hooks_installed()` 检查事件键，配置时仍需核对实际 Hook 命令。

### 派发保护

| `cmd_run` 派发前守卫 | 结果 | `--force` |
| --- | --- | --- |
| 达到轮数上限 | `CIRCUIT_BREAKER_MAX_ROUNDS`，exit 2 | 不可绕过 |
| 停滞达到正数配置阈值 | `STAGNATION_DETECTED`，exit 2 | 不可绕过 |
| 已有 `pending_run` | `THREAD_BUSY`，exit 3 | 可显式绕过 |
| 最新 Turn 为 `inProgress` | `THREAD_BUSY`，exit 3 | 可显式绕过 |
| 当前会话在 `queue_1.sqlite` 的队列非空 | `THREAD_BUSY`，exit 3 | 可显式绕过 |

拒绝派发时，已持久化的状态和任务归档保持不变。`--force` 表示明确允许在已有工作时追加消息，并可能替换桥接 pending 记录；它不会批准权限或取消此前任务。[test_codex_bridge.py](./tests/test_codex_bridge.py) 覆盖守卫及 force 行为。

每个项目使用一个编排者：状态替换是原子的，但没有跨进程派发锁。若队列项尚未启动且没有 pending 记录，请先检查 Desktop；`wait` 仅能恢复 pending 或附着到 `inProgress` Turn。

<details>
<summary>执行与恢复细节</summary>

- Antigravity 外层通过一次后台命令等待完成唤醒，桥接脚本内部仍每秒检查本地文件和 SQLite。
- 默认任务单封装为中文，`--message` 可提供自定义英文指令。
- 空闲状态的 `--dry-run` 不改变计数，但可能归档任务；同样受派发守卫保护。
- reset 清除桥接 pending，不会取消真实工作或清空队列。
- 非 Git 指纹基于文件大小和修改时间，不逐个哈希正文。
- `.codex-bridge/.gitignore` 防止新增桥接产物进入常规跟踪，不会取消已有文件的跟踪。
- Hook/旧版日志提供的明细少于 SQLite，应检查实际改动并独立运行验收命令。

</details>

## 仓库结构与开发

```text
codex-pair/
├── SKILL.md                      # Antigravity 编排流程
├── .gitattributes                # 文本 LF 换行与 PNG 二进制标记
├── docs/images/
│   ├── banner.png                # README 首屏横幅
│   └── social-preview.png        # 仓库分享图片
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

[CI](https://github.com/TanGitHub0620/codex-pair/actions/workflows/ci.yml) 配置 `ubuntu-latest` / `windows-latest` × Python `3.11` / `3.13`，先语法编译，再运行 `python -m pytest -q`。测试使用临时 `CODEX_HOME` 与合成 SQLite，绝不读取真实 `~/.codex` 数据库。桥接进程调用与发现逻辑使用 mock，真实子进程冒烟仅运行 Hook，并使用临时 `CODEX_HOME`。虚拟时钟避免真实的审批或超时睡眠；派发守卫测试断言退出码、报告状态、拒绝时状态/归档不变，以及显式 force 的语义。

## 实战案例与许可证

codex-pair 已用于协调 [RecallVault](https://github.com/TanGitHub0620/recallvault) 的真实开发。RecallVault 是本地 Markdown 知识库与长期记忆 MCP 服务，展示了“架构与任务单 → 实现与测试 → 独立审查”的协作循环，并非本项目的运行时依赖。

[项目仓库](https://github.com/TanGitHub0620/codex-pair) · [问题反馈](https://github.com/TanGitHub0620/codex-pair/issues) · [MIT 许可证](./LICENSE)
