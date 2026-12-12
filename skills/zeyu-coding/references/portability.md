# 宿主工具映射

正文只写工具中立动作（提问、停止 agent、读取文件修改时间、生成差异）；本文件把动作映射到具体 harness 的工具与命令。按所在 harness 选一列。

## 动作对照

| 动作 | Claude Code | Codex / 其他 harness |
|---|---|---|
| 提问 | AskUserQuestion | harness 的交互提问；无则正文问题 + 编号选项 |
| 派发子 agent | Agent 工具 | harness 的派生任务/子会话；无则 heavy-inline |
| 等 agent 结束 | Task 通知；Monitor 的 until 条件 | harness 的等待任务完成；无则轮询心跳文件 |
| 停止卡死 agent | TaskStop | harness 的终止任务；无则记录并请用户手动终止 |
| 定时巡检 | Monitor，不可用改 CronCreate | harness 原生调度；无则跳过定时层 |
| 读取文件修改时间 | `os.path.getmtime`（Python）或 `stat` | 同左（Python 跨平台） |
| 生成差异 | `git diff -U10 base..head` | 无 git 时用 Python `difflib.unified_diff` |
| 工具发现 | ToolSearch | harness 原生机制 |

## 巡检脚本（Claude Code 转录层）

转录根：`~/.claude/projects`，结构 `*/subagents/agent-*.jsonl` + 同名 `.meta.json`（`finished` 字段）。

```bash
python -X utf8 <skill-dir>/scripts/patrol.py \
  --agents <id,...> \
  --transcript-root "$HOME/.claude/projects" \
  --context-limit <restart_context_limit> \
  --silence-limit <silence_seconds>
```

退出码契约（与脚本一致，Monitor 判断时以 stdout 为准）：

| 退出码 | 含义 |
|---|---|
| 0 | 扫描完成（**可能含 ALERT 告警**，不代表无告警；必须读 stdout 的 ALERT 行） |
| 1 | 参数错误或转录根不存在 |
| 2 | 指定的 agent 一个都没找到 |

部分 agent 找不到时打印 `MISS` 行，退出码仍为 0——Monitor 应把 `MISS` 当作需处理事件，不要静默忽略。

行为约束：`--agents` 与 `--transcript-root` 必填，不扫全库；已完成（finished=true）的 agent 不报静默/重复，未完成的不受时间窗口过滤；重复签名用完整 canonical JSON。

Codex 下不要调用此脚本（目录约定不成立），改用心跳文件层：读取 `task-N-progress.txt` 的 mtime 判断静默。

## 降级

| 缺失 | 处理 |
|---|---|
| 子 agent 派发 | heavy-inline：主 agent 逐阶段自执行，汇报声明自审弱于独立审查 |
| 原生长等待 | 心跳文件轮询 |
| 定时巡检 | 跳过定时层，子 agent 返回时核对 report/ledger 与心跳 |
| git | ledger 记文件清单 + SHA256；审查包用 difflib 快照 diff |
| 外部设计/审查技能 | 用 references/review.md，或做功能性验收并注明 |

任何能力缺失都要在汇报里注明「走了哪条降级」，不静默降级。
