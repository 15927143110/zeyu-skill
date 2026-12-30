# zeyu-skill

ZeYu 的个人 AI coding agent 技能集合。

## Skills

| 技能 | 说明 | 状态 |
|---|---|---|
| [zeyu-coding](skills/zeyu-coding/SKILL.md) | 开发任务编排入口：显式调用后判规模，轻/重双档。重型模式含计划审查、分阶段实施、独立审查、ledger、无 git 降级、三层巡检 | 可用 |
| [ark-imagegen](skills/ark-imagegen/SKILL.md) | 自配 Base URL 与 API Key 的火山方舟 Seedream 图片生成技能；支持 5.5、5.0 Flash、5.0 Pro 三款 Agent Plan 模型按次选择，零第三方依赖，支持文生图、参考图、透明背景与即时落盘 | 可用 |

## 支持的工具

这些技能由平台中立的 Markdown 指令与 Python 脚本组成，面向多 harness 设计：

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
/plugin install ark-imagegen
```

### 任意工具：复制目录

```bash
# Claude Code
cp -r skills/zeyu-coding ~/.claude/skills/
cp -r skills/ark-imagegen ~/.claude/skills/
# Codex：复制到 Codex 的技能目录（按你的 Codex 版本约定）
```

## 使用

### zeyu-coding

技能只在**显式调用**时启用，不做隐式触发：

```
/zeyu-coding 修一下这个 bug          # 判为轻型，直接改并验证
/zeyu-coding 按方案分三阶段实现 xxx   # 判为重型，走完整编排流程
```

### ark-imagegen

先在本地配置 API Key，可直接填进 `skills/ark-imagegen/config.json`（该文件已加入 `.gitignore`），也可使用环境变量 `ARK_IMAGE_API_KEY`。默认使用 Agent Plan 端点 `https://ark.cn-beijing.volces.com/api/plan/v3`。Agent Plan 三款 Seedream 生图模型可按次选择：`--model 5.5` 对应 `doubao-seedream-5.5`，`--model flash` 对应 `doubao-seedream-5.0-flash`，`--model pro` 对应 `doubao-seedream-5.0-pro`。未传 `--model` 时使用配置默认值（内置默认仍是 5.5），可通过 `ARK_IMAGE_MODEL` 或配置文件改为 Flash/Pro。完整配置见 [skills/ark-imagegen/references/configuration.md](skills/ark-imagegen/references/configuration.md)。

```powershell
$env:ARK_IMAGE_API_KEY = Read-Host "ARK_IMAGE_API_KEY"
python -X utf8 skills/ark-imagegen/scripts/ark_imagegen.py --list-models
python -X utf8 skills/ark-imagegen/scripts/ark_imagegen.py --check-config
python -X utf8 skills/ark-imagegen/scripts/ark_imagegen.py "雨夜霓虹灯下的橘猫" --model flash --out "output/cat-flash.png"
python -X utf8 skills/ark-imagegen/scripts/ark_imagegen.py "雨夜霓虹灯下的橘猫" --model 5.5 --out "output/cat-55.png"
```

在 Codex 中可用 `$ark-imagegen` 显式调用，例如：`使用 $ark-imagegen 和 Flash 模型生成一张透明背景的陶瓷咖啡杯产品图`。

## 测试

`zeyu-coding` 的回归测试需要 Python 3.10+、pytest，配置测试另需 PyYAML：

```bash
cd skills/zeyu-coding
python -X utf8 -m pytest scripts/ -q
```

`ark-imagegen` 只依赖 Python 标准库：

```powershell
cd skills/ark-imagegen
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```

结构校验：

```bash
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/zeyu-coding
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/ark-imagegen
```

## 评测

真实执行结果见 [evals/results](skills/zeyu-coding/evals/results/)。5 个场景全部通过（轻型修复、前提不符零改动、重型三阶段 ×2、失败报告）。

## 目录结构

### zeyu-coding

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

### ark-imagegen

```
skills/ark-imagegen/
├── SKILL.md
├── config.example.json
├── config.json               # 本地实际配置（已 gitignore）
├── agents/openai.yaml
├── references/configuration.md
└── scripts/
    ├── ark_imagegen.py
    └── test_ark_imagegen.py
```

## License

MIT
