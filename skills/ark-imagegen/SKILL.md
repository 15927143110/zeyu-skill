---
name: ark-imagegen
description: 使用用户自行配置的 API Key、Base URL 和模型调用火山方舟 Seedream（5.5、5.0 Flash、5.0 Pro）图片生成 API。用户明确点名 ark-imagegen，或要求使用火山方舟、豆包 Seedream 文生图或参考图生图时使用；不用于视频生成、OpenAI 内置 imagegen 或纯提示词优化。
license: MIT
---

# Ark Imagegen

通过随包脚本调用火山方舟 `POST <base_url>/images/generations`。默认面向 Agent Plan：Base URL 为 `https://ark.cn-beijing.volces.com/api/plan/v3`。Agent Plan 提供三款 Seedream 生图模型，用户可按次选择，也可配置固定默认模型；Base URL 和 API Key 同样由用户自行配置。

脚本要求 Python 3.10+，只依赖标准库，支持 Windows、macOS 和 Linux。

## 模型选择

| Agent Plan 模型 | 快捷选择 | 特点 |
|---|---|---|
| `doubao-seedream-5.5` | `--model 5.5` | 成图更真、编辑更稳，适合主力高质量出图 |
| `doubao-seedream-5.0-flash` | `--model flash` | 快速档，适合高频草稿、批量创意和快速迭代 |
| `doubao-seedream-5.0-pro` | `--model pro` | 精细编辑档，适合复杂编辑、多参考图和图层拆分 |

- 用户说“用 5.0 Flash / Flash”时传 `--model flash`；说“用 5.5”时传 `--model 5.5`；说“用 Pro”时传 `--model pro`。也可以传完整模型名。
- 用户明确指定模型时，本次调用必须显式传 `--model`，不能被配置文件里的另一个默认模型覆盖。
- 用户没有指定模型时，使用配置优先级决定的默认值（内置默认仍为 `doubao-seedream-5.5`）。
- `config.json` 的 `model` 和环境变量 `ARK_IMAGE_MODEL` 也接受这些快捷值或完整模型名，用作固定默认模型。
- 不确定有哪些选项或需要向用户展示时，运行 `--list-models`；它不需要 API Key，也不会调用网络。
- 普通方舟带版本号的 Model ID（例如 `doubao-seedream-5-5-261028`）会原样透传，不做别名替换。

## 配置

脚本位于本技能目录的 `scripts/ark_imagegen.py`。

配置优先级：命令行参数 > 环境变量 > 用户配置文件 > 内置默认值。

- API Key：优先读取环境变量 `ARK_IMAGE_API_KEY`；也可在配置文件中设置 `api_key`，或用 `api_key_env` 指定其他环境变量名。
- 模型：单次调用用 `-m/--model`；固定默认值用 `ARK_IMAGE_MODEL` 或配置文件的 `model`。
- Base URL：`--base-url` 或 `ARK_IMAGE_BASE_URL`。
- 配置文件：`--config` 或 `ARK_IMAGE_CONFIG`；默认读取技能目录下与 `SKILL.md` 同级的 `config.json`。该文件已加入本仓库 `.gitignore`。
- 完整字段、普通方舟与 Agent Plan 的差异和示例见 [references/configuration.md](references/configuration.md)。

不要索取、回显或保存用户粘贴到对话中的 API Key，也不要把它写进技能文件或仓库。缺少配置时先运行 `--check-config`，让用户在本地设置后重试。

## 工作流

1. 从用户请求中整理最终提示词，以及明确的模型、尺寸、格式、透明背景、水印和参考图要求；未指定的参数不要擅自覆盖用户配置。
2. 确定输出路径：
   - 用户指定了路径时使用用户路径。
   - 未指定时交给脚本保存到当前工作区的 `output/ark-imagegen/`。
   - 不要把生成物写进技能目录。
3. 执行脚本。把 `<skill-dir>` 替换为本技能所在目录的绝对路径：

   ```powershell
   python -X utf8 "<skill-dir>/scripts/ark_imagegen.py" "完整提示词" --model flash --out "目标路径.png"
   ```

4. 常用参数：
   - `-m/--model flash|5.5|pro`、`--base-url`、`--size`：覆盖模型、端点和尺寸。
   - `--output-format png|jpeg`、`--background auto|transparent|opaque`、`--watermark/--no-watermark`：控制输出。
   - `--image`：参考图 URL、data URI 或本地文件，可重复传入。
   - `--config`：指定 JSON 配置文件。
   - `--list-models`：列出 Agent Plan 三款生图模型及快捷别名。
   - `--dry-run`：打印生效配置和请求体，不调用 API。
   - `--force`：覆盖明确指定的同名输出文件；默认自动生成 `-2`、`-3` 等版本名。
5. 脚本会立即解码或下载响应中的图片。确认命令退出码为 0、文件存在且非空；有图片查看工具时再检查主体、文字和透明背景是否符合要求。
6. 汇报实际保存的绝对路径、生效模型、最终提示词和水印状态。部分图片保存失败时要如实列出成功项和失败项。

## 约束

- Agent Plan 必须使用专属 API Key 和带 `/api/plan/v3` 的 Base URL；普通方舟使用 `/api/v3` 和对应 Model ID，两者不要混用。
- `output_format=jpeg` 不能与 `background=transparent` 同时使用；透明背景应使用 PNG。
- 默认使用 `response_format=b64_json` 并直接落盘。配置为 `url` 时脚本也会立即下载，因为方舟返回的图片链接约 24 小时后失效。
- 默认不覆盖已有文件。只有用户明确要求替换或命令带有 `--force` 时才覆盖。
- 401/403 通常表示 Key 不匹配、Key 类型与端点不匹配或权限不足。报告脱敏后的错误并停止，不要盲目换 Key 重试。
