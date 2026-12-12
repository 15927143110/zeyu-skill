# 配置

唯一配置文件：`<仓库根>/.vibe-coding/config.yaml`。无全局配置、无环境变量覆盖。

## 权威与写入

- 默认值的**唯一来源**是技能目录的 `config.yaml`。`scripts/config_validate.py` 直接读它，不再维护 Python 副本。
- **向导负责写入；config_validate.py 只负责校验**。校验时缺字段按默认值解释，不会自动改写文件。
- 轻型：不读、不写、不向导，全部用默认值；用户显式说「保存配置」时才落盘。
- 首次进入重型：跑一次配置向导（分组提问），结果写入 `<repo>/.vibe-coding/config.yaml`。此后沿用，不再问。
- 用户说「重配 zeyu-coding」时重跑向导。

## 字段与消费位置

| 字段 | 默认 | 消费位置 |
|---|---|---|
| `tier_policy` | auto | SKILL.md 判档 |
| `stage_gate` | off | heavy-mode 阶段循环 |
| `fix_rounds` | 3 | heavy-mode 缺陷回流 |
| `replan_rounds` | 2 | heavy-mode 重规划 |
| `parallel_stages` | off | heavy-mode 并行 |
| `models` | 四个角色均 inherit | heavy-mode 派发时指定模型 |
| `workspace_dir` | .vibe-coding/runs | heavy-mode 工作区路径 |
| `patrol_interval_minutes` | 10 | 巡检 |
| `silence_seconds` | 600 | 心跳/转录静默阈值，传给巡检 |
| `restart_context_limit` | 500000 | context 重启阈值，传给巡检 |
| `worktree` | auto | 开工准备 |
| `final_review` | on | 收尾 |
| `frontend_design` | frontend-design | 设计级前端阶段 |
| `skills_setup` | ask | 预检发现流程技能缺失时：ask 问一次 / local 从 `skills_source` 复制 / native 走 harness 安装 / off 用降级 |
| `skills_source` | 空 | `skills_setup=local` 时的本地技能源目录（不联网） |

废弃字段（出现即报错）：`auto_resume`、`final_pass`（改用 `final_review`）、`patrol_interval`（改用 `patrol_interval_minutes`）。

## 校验

```bash
python -X utf8 <skill-dir>/scripts/config_validate.py <repo>/.vibe-coding/config.yaml
```

校验内容：

- 未知字段、废弃字段报错。
- 枚举值越界、正整数非法（如 `fix_rounds: 0`）报错。
- `models` 必须是 mapping，角色键限定 `planner/reviewer/implementer/verifier`，值必须是非空字符串。
- `workspace_dir` 必须非空相对路径，不得绝对、不得含 `..`。
- `skills_setup=local` 时 `skills_source` 必须是存在的目录。
- 无 PyYAML 时用内置简化解析器（已正确处理 `value  # comment` 行尾注释）。

## 交付给巡检脚本

主 agent 从配置读出阈值，显式传给巡检脚本（脚本自身不读配置）：

```bash
python -X utf8 <skill-dir>/scripts/patrol.py \
  --agents <id,...> \
  --transcript-root <path> \
  --context-limit <restart_context_limit> \
  --silence-limit <silence_seconds>
```

`transcript-root` 由 references/portability.md 给出；无此根的 harness 明确报告「不支持此层巡检」，不伪造 0 报警。
