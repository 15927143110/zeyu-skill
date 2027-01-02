---
name: moma-qwen-image
description: "用移动云 MoMA 的 Qwen-Image-3.0 / 3.0-Pro 生成或编辑图片：文生图、海报/封面/插图/头像/产品图、改图/修图/P图、多图融合（1–3 张参考图）。用户要生成或编辑图片、画图、做海报/封面，或提到 Qwen-Image-3.0 / qwen-image-3.0 时使用；若明确指定其他图片服务/模型，或未配置 MoMA Key 且不确定服务，则不用。按张计费，提交前遵守 SKILL.md 的费用确认规则。"
---

# Qwen-Image 图片生成

通过移动云 MoMA 的同步接口调用 Qwen-Image-3.0（默认）或 Qwen-Image-3.0-Pro，支持两种用法：
- **文生图**：只给提示词
- **图片编辑 / 多图融合**：给 1–3 张图 + 编辑指令，按顺序用“图 1 / 图 2 / 图 3”指代

本文件（SKILL.md）所在的目录称为 **skill 目录**。

**所有命令都在用户的工作目录（cwd）下执行**，不是 skill 目录：提示词文件、输入图、输出图片都相对工作目录。命令里的 `<skill目录>` 换成 SKILL.md 所在目录的绝对路径，只用来定位脚本。配置默认由脚本按自身位置读取 skill 目录下的 `config.json`，与 cwd 无关。

## 前置条件

- 脚本：skill 目录下的 `scripts/qwen_image.py`，只用 Python 3 标准库，无需安装依赖；命令里的 `python` 在 macOS/Linux 上通常是 `python3`
- 配置：首次使用将 skill 目录下的 `config.example.json` 复制为 `config.json`，只需填 `api_key`；其余为默认值（模型、尺寸、张数、负向提示词、Prompt 改写、水印、种子、超时、输出目录），优先级：命令行参数 > `config.json` > 内置默认。`config.json` 中拼错或放错层级的键会在 stderr 警告并写入 JSON `warnings` 后忽略；`defaults` 中某项写 `null` 等同未设置，会使用内置默认值
- 默认模型：`qwen/qwen-image-3.0`。要换 Pro 或临时用 Pro，改 `config.json` 的 `model` 或传 `--model qwen/qwen-image-3.0-pro`
- 选型：默认用 3.0；需要密集小字、复杂版式（报纸/菜单/试卷/图中图）、网页/游戏/直播 UI 仿真、微表情/毛孔/发丝等写实细节时再选 Pro；想控成本可先出 1K 草案再决定是否 2K。3.0 并不自动保证 10px 小字可读，提示词仍需控制字数、字体和区域
- 只使用参数表列出的参数，不要传未确认的项（如 `prompt_extend_mode`、`enable_thinking`、异步任务、`response_format=b64_json`、`consistent_edit`、`force_rgba`、蒙版/透明背景）
- 需要能访问 `https://moma.cmecloud.cn` 和返回的图片下载地址；若 agent 的沙箱/权限规则拦了网络（例如 Codex 沙箱默认禁网），按该 agent 的方式申请联网权限后再运行，不要因此重新提交请求
- 缺少 `api_key`（或少于 8 字符）或接口返回 401/403 时，请用户在 `config.json` 的 `api_key` 填写 MoMA API Key（MoMA 控制台 → API Key 管理）；不要向用户索要 API Key 或代为写入

## 工作流程

1. **拆解需求**：要生成还是编辑（有没有给图）；模型用 3.0 还是 Pro；画面比例/尺寸；要几张；图上要不要出现文字。
2. **写提示词**：先读 `<skill目录>/references/prompt-guide.md`。需要精确渲染的文字用引号原样写出，并指定位置、字体、颜色、排版；长提示词存成工作目录下的 Markdown 文件（例如 `.qwen-image/prompt.md`，UTF-8，≤ 25000 字符）。提示词长度口径见“输出与错误”最后一节，关键要求放前面。
   - 编辑/多图融合：在提示词里用“图 1 / 图 2 / 图 3”按 `--image` 传入顺序指代，写清保留什么、改什么、不参考什么。本接口没有 mask/局部重绘参数，局部修改要用文字描述区域并说明保留其余部分。
3. **定参数**：用户说了就显式传，没说就用 `config.json` 默认值。生成参数的默认值都在 `defaults` 里；模型、输出目录、超时、`base_url` 在顶层。

   | 命令行参数 | config 字段 | 默认 | 可选值 / 说明 |
   |---|---|---|---|
   | `--size` | `defaults.size` | `auto` | `宽*高`，如 `1536x1920`（shell 中建议用 `x`，或给 `*` 加引号）；总像素 512×512–2048×2048，宽高比 1:8–8:1；`auto`（或空/null/`自动`）由模型按提示词选尺寸和比例；要固定画幅用具体尺寸 |
   | `--n` | `defaults.n` | `1` | 1–6 张；每张单独计费 |
   | `--negative-prompt` | `defaults.negative_prompt` | 空 | 反向提示词，≤ 500 字符（本地预检）；超限本地报错，不提交 |
   | `--prompt-extend` / `--no-prompt-extend` | `defaults.prompt_extend` | 开 | Prompt 智能改写；要求严格按原指令改图时可关 |
   | `--watermark` / `--no-watermark` | `defaults.watermark` | 关 | 可见水印开关；具体样式以平台为准 |
   | `--seed` | `defaults.seed` | `null`（随机） | 0–2147483647；相同 seed 只能提高稳定性，不保证完全一致 |
   | `--model` | `model` | `qwen/qwen-image-3.0` | 或 `qwen/qwen-image-3.0-pro` |
   | `--image` | — | — | 参考/待编辑图片，可重复 1–3 次：本地路径 / http(s) URL / base64 data URI（`data:image/...;base64,...`，标准 base64，可含空白）；本地自动转 Data URI 并校验格式与 base64，不合法的会在提交前报参数错误 |
   | `--output` | `output_dir` | 自动 | 单张：`.png` 文件、无后缀文件名（自动补 `.png`）或目录（已存在或尾斜杠）；`n>1`：必须是目录（已存在、尾斜杠，或无后缀且不含点号的新路径会自动创建；含点号的新目录请加尾斜杠，如 `out.v2/`、`.out/`），任何文件路径（包括 `.png`）都会报错。默认 `<output_dir 或 cwd>/qwen-image-<request_id>.png`，多张加 `-1`、`-2` |
   | `--timeout` | `request_timeout` | `600` | 生成请求超时秒数（多图/2K 输出建议 ≥600）；图片下载固定 120 秒 |
   | `--dry-run` | — | — | 只打印将发送的请求与 `cost_estimate`，不提交、不花钱；未创建 `config.json` 时也可用内置默认参数预览 |
   | `--from-result` | — | — | 从先前成功/下载失败的结果 JSON 仅重新下载 `image_urls` 到 `output_paths`；不调用生成接口、不收费；不能与生成/提交参数（包括 `--dry-run`、`--allow-insecure-http`）同用 |
   | `--config` | — | skill 目录的 `config.json` | 改用别的配置文件（仅生成时使用；`--from-result` 不读取配置） |
   | — | `output_dir` | 空（cwd） | 默认输出目录 |
   | — | `base_url` | `https://moma.cmecloud.cn` | 一般无需修改；非 localhost 的 `http://` 会明文传输 API Key，正式提交前默认拒绝（需显式加 `--allow-insecure-http`，不推荐），dry-run 会在 stderr 与 JSON `warnings` 告警 |

4. **按费用确认规则**（下节）判断要不要先跟用户确认。
5. **运行脚本**（见“命令”），读 stdout 的 JSON。成功时检查 `status`（`SUCCEEDED` 或返回张数不足的 `PARTIAL`）、`cost_estimate`、实际宽高/张数（`usage`）和生成的图片；效果不符合预期就调整提示词后重新生成（会再次计费）。
6. **汇报**：输出图片路径、request_id、实际宽高与张数（`usage`）、`cost_estimate`；可顺带说明 `image_urls` 24 小时后失效。

## 费用与确认规则（必须遵守）

按输出图片张数计费（MoMA 模型页价格，元/张）：

| 模型 | 输出 1K 档 | 输出 2K 档 | 输入图（每张） |
|---|---|---|---|
| `qwen/qwen-image-3.0` | 0.18 | 0.18 | 0.02 |
| `qwen/qwen-image-3.0-pro` | 0.25 | 0.5 | 0.02 |

- **费用以脚本输出为准**：`--dry-run` 和成功 JSON 都带 `cost_estimate`（字段含 `currency`、`cny`、`tier`、`output_unit_price`、`output_count`、`input_image_count`、`input_unit_price`、`is_upper_bound`、`basis`）。固定尺寸按请求尺寸计算；`size=auto` 按 2K 上限保守估算并标 `is_upper_bound: true`，实际以 `usage.output_image_type` / 输出宽高与账单为准。
- 1K / 2K 按每张输出图的总像素分档：上游文档给的阈值是总像素 ≤ 2,250,000（1500×1500）为 1K，超过为 2K；MoMA 页面未写明分档线，实际以账单为准。默认 `size=auto` 时按 2K 档保守估算；默认模型 3.0 的 1K/2K 同价，改用 Pro 且想控成本时把 `defaults.size` 设成 1K 档尺寸。
- 估算公式：`输出张数 × 输出档单价 + 输入图张数 × 0.02`。例如 3.0 生成 2 张 1024×1024：`2 × 0.18 = 0.36 元`；Pro 用 1 张输入图编辑、`n=1`、1536×1536（2K 档）：`0.5 + 0.02 = 0.52 元`。
- **可直接提交**必须同时满足：① 用户明确要求生成/编辑；② 用户已显式给出模型、张数和具体尺寸，或明确接受 `auto` 与 2K 上限；③ `--dry-run` 没有未解决的告警。提交后仍要汇报 `cost_estimate`、实际张数和路径。
- **其他情况一律先确认再提交**：用户只是描述想法，或模型/尺寸/张数任一需要靠默认值推断时，先列出参数、提示词要点和 `cost_estimate`（`auto` 要注明是上限），得到明确确认后再提交。
- 示例：「画一只橘猫」没有说模型/尺寸/张数 → 先确认；「用默认 3.0、auto、1 张，画一只橘猫」→ 可直提；「用 Pro、1024×1024、2 张，把这张图改成夜景」→ 可直提。
- 提交前想自检请求体和费用，用 `--dry-run`（不提交、不花钱）。

## 命令

`<skill目录>` 为 SKILL.md 所在目录的绝对路径；在用户工作目录下执行：

```bash
# 文生图（默认 3.0、尺寸 auto、1 张）
python "<skill目录>/scripts/qwen_image.py" --prompt "画一只橘猫，像素风格"

# 长提示词 + 指定尺寸 + 生成 2 张
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --size 1536x1920 --n 2

# 由模型按提示词自动选尺寸（跨 shell 更稳的写法）
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --size auto

# 单图编辑：本地图片自动转 Data URI，也接受 http(s) URL
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --image draft.png --size 1920x1280 --no-prompt-extend

# 多图融合：按 --image 顺序对应提示词里的 图 1 / 图 2 / 图 3
python "<skill目录>/scripts/qwen_image.py" --prompt-file .qwen-image/prompt.md --image a.png --image b.png --image c.png --size 2048x1152

# 临时用 Pro，并把输出放到指定文件
python "<skill目录>/scripts/qwen_image.py" --prompt "产品摄影：..." --model qwen/qwen-image-3.0-pro --output out/product.png

# 只打印将要发送的请求体和费用估算（不提交、不花钱）
python "<skill目录>/scripts/qwen_image.py" --dry-run --prompt-file .qwen-image/prompt.md

# 生成成功但下载失败：把失败输出保存为 failed.json 后仅重新下载（不发 POST、不收费）
python "<skill目录>/scripts/qwen_image.py" --from-result failed.json
```

## 尺寸速查

常用固定尺寸（`--size`，默认 `auto`）：

| 比例 | 1K 档（≤2,250,000 像素） | 2K 档（>2,250,000 像素） |
|---|---|---|
| 1:1 | `1024x1024` | `1536x1536` / `2048x2048` |
| 4:3 | `1280x960` | `2048x1536` |
| 3:4 | `960x1280` | `1536x2048` |
| 16:9 | `1280x720` / `1920x1080` | `2048x1152` |
| 9:16 | `720x1280` / `1080x1920` | `1152x2048` |
| 3:2 | `1152x768` | `1872x1248` |
| 2:3 | `768x1152` | `1248x1872` |
| 21:9 | `1344x576` / `1920x822` | `2304x988` / `2560x1098` |

尺寸只受总像素（512×512–2048×2048）和宽高比（1:8–8:1）约束，单边并不限于 2048；表中只是常用取整示例。

## 输出与错误

- stdout 只输出一个 JSON 对象（参数错误也是；`--help` 除外），进度日志走 stderr；退出码 0 成功，非 0 失败。
  - 成功：`{"ok": true, "status": "SUCCEEDED|PARTIAL", "model", "request_id", "image_count", "requested_count", "actual_count", "output_paths", "image_urls", "usage", "cost_estimate", "parameters", "input_images", "warnings"}`；`output_paths` 是已下载到本地的绝对路径；返回张数少于请求 `n` 时 `status` 为 `PARTIAL` 并在 `warnings` 说明；`cost_estimate` 按实际张数/usage 重算。
  - 失败：`{"ok": false, "error": "...", ...}`；HTTP 层看 `http_status` / `response_body`，接口层看 `code` / `message` / `request_id`；下载失败时会带 `request_id`、`image_urls`、按序对应的 `output_paths`、已下载的 `saved_paths` 和 `cost_estimate`。
- 同步接口：一次 POST 直接返回图片，没有任务 ID 可续查。请求超时或网络中断时不要自动重试（可能已生成并扣费），先查 MoMA 模型日志/用量再决定是否重新提交。429/5xx 也只建议告知用户后由用户决定，不要自动重发付费 POST。
- 图片链接有效期 24 小时；成功后脚本已自动下载到 `output_paths`，不要把 `image_urls` 当长期存储。若已生成但下载失败，把 stdout 的 JSON 保存成文件（如 `failed.json`），用 `--from-result failed.json` 只重下图片、不调用生成接口也不收费；不要重跑生成命令。
- 默认文件名：`qwen-image-<request_id>.png`；`n>1` 时为 `qwen-image-<request_id>-1.png`、`-2.png`……；`output_dir` 为空时存到当前目录。
- 提交前会检查输出路径：父目录是文件、输出目录不可写、目标路径是目录等问题会在发请求前报错，避免扣费后才失败；`--output` 不能指向输入文件或配置（`config.json`、prompt 文件、`--image` 本地路径；`--dry-run` 也检查）；覆盖已有文件会在 stderr 提示。
- 输入图：1–3 张，JPG/JPEG/PNG/BMP/TIFF/WEBP/GIF，单张 ≤ 10 MB；本地图自动转 Data URI，URL 原样透传；data URI 仅接受标准 base64 形式（`data:image/...;base64,...`），脚本会校验 MIME 类型、参数与 base64，去除数据部分空白并规范化后再发送；本地图只校验格式、存在性、非空和大小，像素与内容由接口校验，URL 需公网可访问。上游建议输入图宽高 384–2048 像素，硬限制每边 1–8000 像素、宽高比 1:10–10:1、单张 ≤ 10 MB，GIF 通常只取首帧（硬限制由接口校验）。多图融合时按数组顺序定义图像顺序（图 1 / 图 2 / 图 3）。本接口没有 mask/局部重绘和透明背景参数；局部改图用文字描述区域。
- 提示词必须提供（`--prompt` 或 `--prompt-file` 二选一），本地预检上限 25000 字符（接口本身的长度限制以平台为准；长提示词建议存 Markdown 文件避免 shell argv 过长）。长度口径：MoMA 帮助文档写 3.0 系列 800 Token 后自动截断，上游文档建议 ≤ 4500 Token，两套说法不一致；脚本只用标准库粗略估算（汉字/中文标点/假名/韩文按 1 Token，其他按 4 字符≈1 Token），超过 800 时在 stderr 和 stdout JSON 的 `warnings` 里告警。把 800 当 MoMA 下的写作预算，关键要求放最前，长提示词尽量精简。`--negative-prompt` 必须 ≤ 500 字符，超限本地报错（同为本地预检限制）。
