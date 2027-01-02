# zeyu-skill

ZeYu 的个人 AI coding agent 技能集合。

## Skills

| 技能 | 说明 | 状态 |
|---|---|---|
| [zeyu-coding](skills/zeyu-coding/SKILL.md) | 开发任务编排入口：显式调用后判规模，轻/重双档。重型模式含计划审查、分阶段实施、独立审查、ledger、无 git 降级、三层巡检 | 可用 |
| [ark-imagegen](skills/ark-imagegen/SKILL.md) | 自配 Base URL 与 API Key 的火山方舟 Seedream 图片生成技能；支持 5.5、5.0 Flash、5.0 Pro 三款 Agent Plan 模型按次选择，零第三方依赖，支持文生图、参考图、透明背景与即时落盘 | 可用 |
| [moma-aicc-video](skills/moma-aicc-video/SKILL.md) | 移动云 MoMA AICC 系列豆包 Seedance 视频生成技能（Seedance 2.5 / 2.5 Flash / 2.0）：文生视频、首帧/首尾帧图生视频、全模态参考生视频、视频编辑与延长、样片模式，支持非加密 REST 与官方 SDK 加密调用 | 可用 |
| [moma-happywan-video](skills/moma-happywan-video/SKILL.md) | 移动云 MoMA 平台 HappyWan 视频生成技能（通义实验室）：文生视频、首帧/尾帧/首尾帧图生视频、参考生视频，可指定旁白与人声音色、动作表情、画面比例、时长和分辨率 | 可用 |
| [moma-qwen-image](skills/moma-qwen-image/SKILL.md) | 移动云 MoMA 平台 Qwen-Image-3.0 / Qwen-Image-3.0-Pro 图片生成与编辑技能：文生图、海报/封面/插图/头像/产品图、图片编辑与多图融合，支持精确尺寸、一次 1–6 张、负向提示词、Prompt 智能改写、水印和随机种子 | 可用 |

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
/plugin install moma-aicc-video
/plugin install moma-happywan-video
/plugin install moma-qwen-image
```

### 任意工具：复制目录

```bash
# Claude Code
cp -r skills/zeyu-coding ~/.claude/skills/
cp -r skills/ark-imagegen ~/.claude/skills/
cp -r skills/moma-aicc-video ~/.claude/skills/
cp -r skills/moma-happywan-video ~/.claude/skills/
cp -r skills/moma-qwen-image ~/.claude/skills/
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

### moma-aicc-video / moma-happywan-video / moma-qwen-image

三个移动云 MoMA 技能首次使用时，请先把对应的 `skills/<name>/config.example.json` 复制为 `skills/<name>/config.json`，再在 `config.json` 里填 `api_key`（其余字段已有默认值）。`config.json` 已加入 `.gitignore`，请勿把真实 `api_key` 提交进 git。费用确认规则见各技能 `SKILL.md`：两个视频技能每次提交视频任务前都要先出确认单并取得明确确认；Qwen-Image 仅在参数不明确或需要靠默认值推断时先确认，用户已明确给出模型、尺寸、张数等参数时可直接提交。

```powershell
# AICC Seedance 视频（先 dry-run 预检，再正式提交）
python -X utf8 skills/moma-aicc-video/scripts/aicc_video.py generate --dry-run --prompt-file .aicc-video/prompt.md
python -X utf8 skills/moma-aicc-video/scripts/aicc_video.py generate --prompt-file .aicc-video/prompt.md --model doubao-seedance-2.5 --ratio 16:9 --duration 10

# HappyWan 视频
python -X utf8 skills/moma-happywan-video/scripts/happywan.py generate --dry-run --prompt-file .happywan/prompt.md

# Qwen-Image 图片
python -X utf8 skills/moma-qwen-image/scripts/qwen_image.py --prompt "画一只橘猫，像素风格"
```

在 Codex 中可用 `$moma-aicc-video`、`$moma-happywan-video`、`$moma-qwen-image` 显式调用，或直接描述“生成视频/生成图片”等需求，技能描述里已包含触发语。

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

三个 MoMA 技能的测试统一放在仓库根目录 `tests/`（skill 目录只保留纯净技能文件）：

```powershell
# 全部测试（test_aicc_video.py 的加密用例需要 cryptography）
python -X utf8 -m unittest discover -s tests -p "test_*.py" -v
```

结构校验：

```bash
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/zeyu-coding
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/ark-imagegen
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/moma-aicc-video
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/moma-happywan-video
python -X utf8 <skill-creator-dir>/scripts/quick_validate.py skills/moma-qwen-image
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

### moma-aicc-video / moma-happywan-video / moma-qwen-image

三个 MoMA 技能目录结构一致，测试统一放在仓库根目录 `tests/`：

```
skills/moma-aicc-video/
├── SKILL.md
├── config.example.json       # 配置模板；复制为 config.json（已 gitignore）后填写 api_key
├── references/prompt-guide.md
└── scripts/aicc_video.py     # 非加密 REST 仅用标准库；加密调用需官方 SDK
skills/moma-happywan-video/
├── SKILL.md
├── config.example.json       # 配置模板；复制为 config.json 后填写 api_key
├── references/prompt-guide.md
└── scripts/happywan.py
skills/moma-qwen-image/
├── SKILL.md
├── config.example.json       # 配置模板；复制为 config.json 后填写 api_key
├── references/prompt-guide.md
└── scripts/qwen_image.py

tests/
├── test_aicc_video.py
├── test_happywan.py
└── test_qwen_image.py
```

## License

MIT
