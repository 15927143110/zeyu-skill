---
name: moma-qwen-image
description: "用移动云 MoMA 平台上的 Qwen-Image-3.0 / Qwen-Image-3.0-Pro（通义实验室）生成或编辑图片：文生图、海报/封面/插图/头像/产品图、图片编辑与多图融合（1–3 张输入图），支持精确尺寸、一次 1–6 张、负向提示词、Prompt 智能改写、水印和随机种子。Use whenever the user wants to create or edit an image: 生成图片、画一张图、做张海报、做封面、做插图、头像、产品图、改图、修图、P图、图片编辑、多图融合、把这张图改成、用这几张图合成一张图、配图、壁纸、表情包、换背景, or mentions Qwen-Image-3.0 / Qwen-Image-3.0-Pro / qwen-image-3.0 — even if they don't name a model or API. 按输出张数与分辨率档位收费，提交前必须遵守下面的费用确认规则。"
---

# Qwen-Image 图片生成

通过移动云 MoMA 的同步接口调用 Qwen-Image-3.0（默认）或 Qwen-Image-3.0-Pro，支持两种用法：
- **文生图**：只给提示词
- **图片编辑 / 多图融合**：给 1–3 张图 + 编辑指令，按顺序用“图 1 / 图 2 / 图 3”指代

本文件（SKILL.md）所在的目录称为 **skill 目录**（`scripts/qwen_image.py`、`config.json`、`references/prompt-guide.md` 都在它里面，不论它被装到 `~/.claude/skills/`、`~/.codex/skills/`、`~/.pi/agent/skills/` 还是别处）。

**所有命令都在用户的工作目录（cwd）下执行**，不是 skill 目录：提示词文件、输入图、输出图片都相对工作目录。命令里的 `<skill目录>` 换成 SKILL.md 所在目录的绝对路径，只用来定位脚本；配置默认由脚本按自身位置找到 skill 目录的 `config.json`，与 cwd 无关。

## 前置条件

- 脚本：skill 目录下的 `scripts/qwen_image.py`，只用 Python 3 标准库，无需安装依赖；命令里的 `python` 在 macOS/Linux 上通常是 `python3`
- 配置：skill 目录下的 `config.json`，只需填 `api_key`；其余是默认值（模型、尺寸、张数、负向提示词、Prompt 改写、水印、种子、超时、输出目录），优先级：命令行参数 > `config.json` > 内置默认。config 里拼错或放错层级的键会在 stderr 警告并忽略
- 默认模型：`qwen/qwen-image-3.0`。要换 Pro 或临时用 Pro，改 `config.json` 的 `model` 或传 `--model qwen/qwen-image-3.0-pro`
- 需要能访问 `https://moma.cmecloud.cn` 和返回的图片下载地址；若 agent 的沙箱/权限规则拦了网络（例如 Codex 沙箱默认禁网），按该 agent 的方式申请联网权限后再运行，不要因此重新提交请求
- 报错提示缺少 `api_key`，或接口返回 401/403 时，请用户把 MoMA API Key 填进 `config.json` 的 `api_key` 字段（MoMA 控制台 → API Key 管理）；不要向用户索要 key 后自己写入

## 工作流程

1. **拆解需求**：要生成还是编辑（有没有给图）；模型用 3.0 还是 Pro；画面比例/尺寸；要几张；图上要不要出现文字。
2. **写提示词**：先读 `<skill目录>/references/prompt-guide.md`。需要精确渲染的文字用引号原样写出，并指定位置、字体、颜色、排版；长提示词存成工作目录下的 Markdown 文件（例如 `.qwen-image/prompt.md`，UTF-8，≤ 25000 字符）。提示词长度口径见“输出与错误”最后一节，关键要求放前面。
   - 编辑/多图融合：在提示词里用“图 1 / 图 2 / 图 3”按 `--image` 传入顺序指代，写清保留什么、改什么、不参考什么。
3. **定参数**：用户说了就显式传，没说就用 `config.json` 默认值。生成参数的默认值都在 `defaults` 里；模型、输出目录、超时、`base_url` 在顶层。

   | 命令行参数 | config 字段 | 默认 | 可选值 / 说明 |
   |---|---|---|---|
   | `--size` | `defaults.size` | `auto` | `宽*高`，如 `1536*1920`（也接受 `x`/`×`）；总像素 512×512–2048×2048，宽高比 1:8–8:1；`auto`（或空/null/`自动`）由模型按提示词选尺寸和比例；要固定画幅用具体尺寸 |
   | `--n` | `defaults.n` | `1` | 1–6 张；每张单独计费 |
   | `--negative-prompt` | `defaults.negative_prompt` | 空 | 反向提示词，≤ 500 字符；超限本地报错，不提交 |
   | `--prompt-extend` / `--no-prompt-extend` | `defaults.prompt_extend` | 开 | Prompt 智能改写；要求严格按原指令改图时可关 |
   | `--watermark` / `--no-watermark` | `defaults.watermark` | 关 | 右下角加 “Qwen-Image” 水印 |
   | `--seed` | `defaults.seed` | `null`（随机） | 0–2147483647；相同 seed 只能提高稳定性，不保证完全一致 |
   | `--model` | `model` | `qwen/qwen-image-3.0` | 或 `qwen/qwen-image-3.0-pro` |
   | `--image` | — | — | 参考/待编辑图片，可重复 1–3 次：本地路径 / http(s) URL / data URI；本地自动转 Data URI |
   | `--output` | `output_dir` | 自动 | 单张：文件路径（无后缀补 `.png`）；也可传已存在目录或以 `/`、`\` 结尾的目录，存为该目录下的默认文件名。`n>1`：必须是目录（已存在、新建或以 `/`、`\` 结尾），传带文件后缀的路径会报错。默认 `<output_dir 或 cwd>/qwen-image-<request_id>.png`，多张加 `-1`、`-2` |
   | `--timeout` | `request_timeout` | `600` | 生成请求超时秒数（多图/2K 输出建议 ≥600）；图片下载固定 120 秒 |
   | `--dry-run` | — | — | 只打印将发送的请求，不提交、不花钱 |
   | `--config` | — | skill 目录的 `config.json` | 改用别的配置文件 |
   | — | `output_dir` | 空（cwd） | 默认输出目录 |
   | — | `base_url` | `https://moma.cmecloud.cn` | 一般无需修改；非 localhost 的 `http://` 会明文传输 API Key，仅本地调试用 |

4. **按费用确认规则**（下节）判断要不要先跟用户确认。
5. **运行脚本**（见“命令”），读 stdout 的 JSON。
6. **汇报**：输出图片路径、request_id、实际宽高与张数（`usage`）、估算费用；可顺带说明 `image_urls` 24 小时后失效。

## 费用与确认规则（必须遵守）

按输出图片张数计费（MoMA 模型页价格）：

| 模型 | 输出 1K 档 | 输出 2K 档 | 输入图（每张） |
|---|---|---|---|
| `qwen/qwen-image-3.0` | 0.18 元/张 | 0.18 元/张 | 0.02 元 |
| `qwen/qwen-image-3.0-pro` | 0.25 元/张 | 0.5 元/张 | 0.02 元 |

- 1K / 2K 按每张输出图的总像素分档：上游文档给的阈值是总像素 ≤ 2,250,000（1500×1500）为 1K，超过为 2K；MoMA 页面未写明分档线，实际以账单为准。默认 `size=auto`（请求里不传 `size`）时按 2K 档保守估算；固定 `1024*1024` 属 1K 档。默认模型 3.0 的 1K/2K 同价，改用 Pro 且想控成本时把 `defaults.size` 设成 1K 档尺寸。
- 估算公式：`n × 输出档单价 + 输入图张数 × 0.02`。例如 3.0 生成 2 张 1024×1024：`2 × 0.18 = 0.36 元`；Pro 用 1 张输入图编辑、`n=1`、1536×1536：`0.5 + 0.02 = 0.52 元`。
- 用户已明确要求生成/编辑、且参数能从需求直接确定 → 直接提交，完成后的回复列出参数和估算费用。
- 需要猜模型（3.0 还是 Pro）、尺寸/比例、张数，或用户只是描述想法 → 先列出参数、提示词要点和预估费用，得到确认后再提交。
- 提交前想自检请求体，用 `--dry-run`（不提交、不花钱）。

## 命令

`<skill目录>` 为 SKILL.md 所在目录的绝对路径；在用户工作目录下执行：

```bash
# 文生图（默认 3.0、尺寸 auto、1 张）
python "<skill目录>/scripts/qwen_image.py" --prompt "画一只橘猫，像素风格"

# 长提示词 + 指定尺寸 + 生成 2 张
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --size 1536*1920 --n 2

# 由模型按提示词自动选尺寸（跨 shell 更稳的写法）
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --size auto

# 单图编辑：本地图片自动转 Data URI，也接受 http(s) URL
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --image draft.png --size 1920*1280 --no-prompt-extend

# 多图融合：按 --image 顺序对应提示词里的 图 1 / 图 2 / 图 3
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --image a.png --image b.png --image c.png --size 2048*1152

# 临时用 Pro，并把输出放到指定文件
python "<skill目录>/scripts/qwen_image.py" --prompt "产品摄影：..." --model qwen/qwen-image-3.0-pro --output out/product.png

# 只打印将要发送的请求体（不提交、不花钱）
python "<skill目录>/scripts/qwen_image.py" --dry-run --prompt-file .qwen-image/prompt.md
```

## 尺寸速查

常用固定尺寸（`--size`，默认 `auto`）：

| 比例 | 1K 档（≤2,250,000 像素） | 2K 档（>2,250,000 像素） |
|---|---|---|
| 1:1 | `1024*1024` | `1536*1536` / `2048*2048` |
| 4:3 | `1280*960` | `2048*1536` |
| 3:4 | `960*1280` | `1536*2048` |
| 16:9 | `1280*720` / `1920*1080` | `2048*1152` |
| 9:16 | `720*1280` / `1080*1920` | `1152*2048` |
| 3:2 | `1152*768` | `1872*1248` |
| 2:3 | `768*1152` | `1248*1872` |
| 21:9 | `1344*576` / `2048*872` | —（2048 宽以内总像素不足 2K 档） |

## 输出与错误

- stdout 只输出一个 JSON 对象（参数错误也是；`--help` 除外），进度日志走 stderr；退出码 0 成功，非 0 失败。
  - 成功：`{"ok": true, "status": "SUCCEEDED", "model", "request_id", "image_count", "output_paths", "image_urls", "usage", "parameters", "input_images", "warnings"}`；`output_paths` 是已下载到本地的绝对路径；`warnings` 是提示词超长等非阻塞告警数组（没有则为 `[]`）。
  - 失败：`{"ok": false, "error": "...", ...}`；HTTP 层看 `http_status` / `response_body`，接口层看 `code` / `message` / `request_id`；下载失败时会带 `request_id`、`image_urls` 和已下载的 `saved_paths`。
- 同步接口：一次 POST 直接返回图片，没有任务 ID 可续查。请求超时或网络中断时不要自动重试（可能已生成并扣费），先查 MoMA 模型日志/用量再决定是否重新提交。
- 图片链接有效期 24 小时；成功后脚本已自动下载到 `output_paths`，不要把 `image_urls` 当长期存储。
- 默认文件名：`qwen-image-<request_id>.png`；`n>1` 时为 `qwen-image-<request_id>-1.png`、`-2.png`……；`output_dir` 为空时存到当前目录。
- 提交前会检查输出路径：父目录是文件、输出目录不可写、目标路径是目录等问题会在发请求前报错，避免扣费后才失败；`--output` 不能指向输入文件或配置（`config.json`、prompt 文件、`--image` 本地路径；`--dry-run` 也检查）；覆盖已有文件会在 stderr 提示。
- 输入图：1–3 张，JPG/JPEG/PNG/BMP/TIFF/WEBP/GIF，单张 ≤ 10 MB；本地图自动转 Data URI，URL/data URI 原样透传；脚本只校验格式、存在性、非空和大小，像素与内容由接口校验，URL 需公网可访问（建议宽高 384–3072 像素）。多图融合时按数组顺序定义图像顺序（图 1 / 图 2 / 图 3）。
- 提示词必须提供（`--prompt` 或 `--prompt-file` 二选一），硬上限 25000 字符。长度口径：MoMA 帮助文档写 3.0 系列 800 Token 后自动截断，模型卡/上游文档建议 ≤ 4500 Token，两套说法不一致；脚本只用标准库粗略估算（汉字/中文标点/假名/韩文按 1 Token，其他按 4 字符≈1 Token），超过 800 时在 stderr 和 stdout JSON 的 `warnings` 里告警。关键要求放最前，长提示词尽量精简。`--negative-prompt` 必须 ≤ 500 字符，超限本地报错。
