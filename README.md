# zeyu-skill

ZeYu 的个人 AI coding agent 技能集合。

## Skills

| 技能 | 说明 | 状态 |
|---|---|---|
| [zeyu-coding](skills/zeyu-coding/SKILL.md) | 开发任务编排入口：显式调用后判规模，轻/重双档。重型模式含计划审查、分阶段实施、独立审查、ledger、无 git 降级、三层巡检 | 可用 |

## 支持的工具

该技能由平台中立的 Markdown 指令与 Python 脚本组成，面向多 harness 设计：

| 工具 | 调用方式 | 说明 |
|---|---|---|
| Claude Code | `/zeyu-coding` | 插件市场安装或复制到 `~/.claude/skills/` |
| Codex | `$zeyu-coding` 或明确点名 | 把 skill 目录放到 Codex 的技能目录；工具映射见 `references/portability.md` |
| 其他 harness | 按 harness 的显式调用语法 | 技能正文只写工具中立动作，宿主差异集中在 `references/portability.md` |

## 安装

### Claude Code：插件市场

```
/plugin marketplace add https://gitee.com/suzeyuiliuli/zeyu-skill.git
/plugin install zeyu-coding
```

### 任意工具：复制目录

```bash
# Claude Code
cp -r skills/zeyu-coding ~/.claude/skills/
# Codex：复制到 Codex 的技能目录（按你的 Codex 版本约定）
```

## 使用

技能只在**显式调用**时启用，不做隐式触发：

```
/zeyu-coding 修一下这个 bug          # 判为轻型，直接改并验证
/zeyu-coding 按方案分三阶段实现 xxx   # 判为重型，走完整编排流程
```

## 测试

技能脚本自带回归测试（需要 Python 3.10+、pytest，配置测试另需 PyYAML）：

```bash
cd skills/zeyu-coding
python -X utf8 -m pytest scripts/ -q
```

结构校验：

```bash
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/zeyu-coding
```

## 评测

真实执行结果见 [evals/results](skills/zeyu-coding/evals/results/)。5 个场景全部通过（轻型修复、前提不符零改动、重型三阶段 ×2、失败报告）。

## 目录结构

```
skills/zeyu-coding/
├── SKILL.md                  # 入口：触发边界、入口状态、判档、模式表、停止条件
├── config.yaml               # 出厂默认配置
├── references/
│   ├── heavy-mode.md         # 重型执行细则
│   ├── review.md             # 计划/阶段/最终三套审查口径
│   ├── configuration.md      # 配置契约与校验
│   └── portability.md        # Claude Code / Codex 工具映射
├── scripts/
│   ├── patrol.py             # 子 agent 转录巡检
│   ├── config_validate.py    # 配置校验
│   └── test_*.py             # 回归测试（27 个）
└── evals/                    # 评测定义、fixture、真实结果
```

## License

MIT
