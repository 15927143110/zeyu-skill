---
name: moma-aicc-video
description: "用移动云 MoMA 平台 AICC 系列的豆包 Seedance 视频模型（Seedance 2.5 / 2.5 Flash / 2.0）生成视频——文生视频、首帧/首尾帧图生视频、全模态参考生视频（参考图/参考视频/参考音频）、视频编辑与延长、样片模式，可设分辨率、比例、时长、有声/无声；支持非加密 REST 与官方 SDK 加密调用（video_encrypt）。Use whenever the user wants to generate or create a video from text, an image, or reference media: 生成视频、做个视频、文生视频、图生视频、用这张图生成视频、首帧生视频、参考生视频、音频参考、视频编辑、延长视频、seedance、AICC、doubao-seedance、AICC-doubao-seedance、加密调用 — even if they don't name a model or API. 按输出视频 token 计费；任何新提交前都必须展示确认单并取得用户明确确认，见“确认流程”。"
---

# AICC Seedance 视频生成

通过移动云 MoMA 机密模型服务调用 AICC 系列的豆包 Seedance 视频模型：文生视频、首帧/首尾帧图生视频、全模态参考生视频（提示词里用 `@图像1`、`@视频1`、`@音频1` 指代）、视频编辑/延长、样片模式（仅 2.5）。

本文件所在目录称为 **skill 目录**（含 `scripts/aicc_video.py`、`config.json`、`references/prompt-guide.md`）。**所有命令都在用户的工作目录（cwd）下执行**：提示词文件（`.aicc-video/prompt.md`）、素材、输出和任务记录都相对 cwd；命令里的 `<skill目录>` 只用来定位脚本，默认配置也由脚本按自身位置找到，与 cwd 无关。

## 模型与选型

配置里的 `model` 用接口模型名（模型广场在名字前加了 `AICC-`）：

| config `model` | 模型广场名 | 能力 | 分辨率 | 时长（秒） | 参考素材上限（图/视频/音频） |
|---|---|---|---|---|---|
| `doubao-seedance-2.5-flash`（默认） | AICC-doubao-seedance-2.5-flash | 快、便宜；支持编辑/延长/仅音频/mov；无样片模式 | 480p / 720p | 4–30 或 -1 | 10 / 5 / 5 |
| `doubao-seedance-2.5` | AICC-doubao-seedance-2.5 | 全功能：编辑/延长/样片/mov/仅音频 | 480p / 720p / 1080p / 4k | 4–30 或 -1 | 30 / 10 / 10 |
| `doubao-seedance-2.0` | AICC-doubao-seedance-2.0 | 无显式 task-type（编辑/延长用参考视频 + auto + 提示词）；无样片/mov/仅音频 | 480p / 720p / 1080p | 4–15 或 -1 | 9 / 3 / 3 |

- 模型广场 AICC 系列还有 AICC-doubao-seed-2.1-pro，它是文本/视觉理解模型（`/v1/chat/completions`），不能生成视频，本 skill 不接入。
- Seedance 2.5 的 1080p 和 4k 视频是 10bit 位深 H.265/HEVC 编码（4k 仅 2.5；2.5 Flash 只有 480p/720p）；2.0 和 2.5 系列不支持直接上传含真人人脸的参考图/视频。

## 前置条件

- 脚本：skill 目录下的 `scripts/aicc_video.py`，**非加密模式只用 Python 3 标准库**，无需安装依赖；加密模式需要安装官方 SDK（`cryptography` 等依赖随 SDK 安装）。命令里的 `python` 在 macOS/Linux 上通常是 `python3`
- 配置：skill 目录下的 `config.json`，**至少要填 `api_key`**，其余有默认值；优先级：命令行参数 > `config.json` > 内置默认，拼错或放错层级的键会在 stderr 警告并忽略。顶层键：`api_key`、`model`、`base_url`（默认 `https://zhenze-huhehaote.cmecloud.cn`）、`output_dir`、`request_timeout`（默认 300 秒）、`video_encrypt`（默认 false）、`public_key_path`、`private_key_path`；`defaults` 下的键见参数表的 config 列。
- **两种调用模式**（由 `video_encrypt` 决定，`--video-encrypt` / `--no-video-encrypt` 可临时覆盖）：
  - **非加密 REST（默认）**：官方《非加密调用》（文档 100962）接口，`/api/v3/contents/generations/tasks`，认证 `Authorization: Bearer <api_key>`，只用标准库
  - **加密调用（`video_encrypt: true`）**：按移动云 MoMA 帮助中心《加密调用》（文档 102191）用移动云提供的 Python SDK `maas_seedance`（机密通道），视频加密存储、下载时用 RSA 私钥解密。**只支持 `doubao-seedance-2.0` 与 `doubao-seedance-2.5`；`doubao-seedance-2.5-flash` 不是加密模型、不支持加密调用**（要加密请改用 2.5 或 2.0，否则关闭加密走非加密 REST）。需要：
    1. 装 SDK（脚本不会自动下载；缺 SDK 时报错会给出下载地址）：从 `https://ecloud.10086.cn/api/query/maas/public/backend/model/link/aicc-sdk/python/download` 下载 zip 到工作目录下的 `.aicc-video/sdk/` 并解压（得到 `maas_seedance_sdk-<版本>-py3-none-any.whl` 之类的 wheel 文件）。**不要直接 `pip install <wheel>`**：它依赖元包 `volcengine-python-sdk`，会拉 155 个 `volcenginesdk-*` 服务包、非常慢。按下面装：
       `python -m pip install --no-deps .aicc-video/sdk/<解压目录>/<wheel 文件名>`（用实际文件名；PowerShell/cmd 不会展开 `*`）
       再装实际用到的依赖（缺什么按 ImportError 补装）：`python -m pip install requests cryptography typing-extensions PyJWT wget httpx loguru openai pymerkle jwcrypto tos msgpack huggingface-hub volcengine-ark-runtime volcenginesdk-sts websocket-client`
       装完 zip 和解压目录可删（包已装进 Python 环境）
    2. RSA 4096 密钥对：`public_key_path` / `private_key_path` 留空则用 skill 目录 `keys/seedance_pub.pem`、`keys/seedance_priv.pem`，首次创建任务时自动生成（不覆盖已有文件）；**私钥只在本地用于解密，丢失后无法解密对应视频**
    3. 续查 / 查询不会生成新密钥，必须用创建任务时的同一份私钥（任务记录会保存密钥路径，可用 `--public-key-path` / `--private-key-path` 覆盖）；提交前脚本会校验密钥对（RSA 4096、公私钥匹配、OAEP 探针），不通过拒绝提交
    4. SDK 日志已重定向到 stderr（stdout 仍只有一个 JSON）；SDK 会在当前目录创建 `aicc_log/aicc.log`；`request_timeout` / `--timeout` 会设置到 SDK 请求上（SDK 初始化时的模型映射查询固定 5/10 秒，不受控）
- 需要能访问 `base_url` 和返回的视频下载地址；若所在 agent 的沙箱/权限规则拦了网络（例如 Codex 沙箱默认禁网），按该 agent 的方式申请联网权限后再运行，不要因此重新提交任务
- 报错提示缺少 `api_key`，或接口返回 401/403 时，请用户把 MoMA API Key 填进 `config.json` 的 `api_key` 字段（MoMA 控制台 → API Key 管理）；403 也可能是未订购模型资费包或资费包已过期；不要向用户索要 key 后自己写入

## 工作流程

1. **拆解需求**：模式、模型、分辨率、比例、时长、有声/无声、水印、要不要尾帧。
   - **首帧 / 首尾帧图生视频**：`--first-frame`（必填）/ `--last-frame`（可选，必须和首帧一起用）；`--prompt` 可选但建议写
   - **全模态参考生视频**：`--reference-image` / `--reference-video` / `--reference-audio`；2.5 系列可仅传音频，2.0 至少要 1 张参考图或 1 个参考视频
   - **视频编辑 / 延长**：传 `--reference-video` 并在提示词写清保留/修改。2.5 可用 `--task-type edit`（`ratio=adaptive`、`duration=-1`，原视频 4–30 秒）或 `extend`（`ratio=adaptive`）；2.0 用 `--task-type auto`（默认）+ 提示词，由模型判定
   - **样片模式**（仅 2.5）：先 `--draft` 生成 480p 样片（记下 task_id），确认后 `--draft-task <样片task_id>` 生成正式视频；第二步只发送命令行显式传入的参数，未指定的由模型复用样片参数（config 默认值不发送），且必须带提示词
   - `--first-frame` / `--last-frame` 与 `--reference-*` **互斥**；用 `--reference-image` 在提示词里指定首帧属于参考生视频（不锁宽高比，见 prompt-guide）。2.5 系列首帧/编辑/延长任务 `ratio` 只能 `adaptive`；`--draft` 与 `--draft-task` 不能同时用（脚本提交前会拦）
2. **配置选择**：用户没明确指定的关键配置（模型、分辨率、比例、时长、有声/无声、加密调用；有参考视频时还要问输入视频时长，素材用途不明确时问清）先让用户选，不能直接拿 `config.json` 默认值出确认单；用户已指定的值不再重复问。按「确认流程 › 配置选择」执行。
3. **写提示词**：先读 `<skill目录>/references/prompt-guide.md`，按里面小节/分镜格式写（概述/整体设定/分镜等小节分行，分镜逐行格式见 prompt-guide）：2.5 系列用整数秒时间轴或镜头编号，2.0 只用镜头编号（不写时间戳，如 `镜头 1：……`）；5 秒单镜头也至少写 1 个镜头段落。编辑/延长写清保留什么、修改什么（不强制分镜）。画面、动作、镜头、声音（对话放双引号里）写清楚；长提示词存成工作目录下的 Markdown 文件（例如 `.aicc-video/prompt.md`，UTF-8）。有素材时提示词可选。
4. **定参数**：把用户选定的配置写成命令行参数（下表是全部可选项；用户没改的其余参数用 `config.json` 默认值）。

   | 命令行参数 | config 字段 | 默认 | 可选值 / 说明 |
   |---|---|---|---|
   | `--model` | `model` | `doubao-seedance-2.5-flash` | `doubao-seedance-2.5` / `doubao-seedance-2.5-flash` / `doubao-seedance-2.0` |
   | `--resolution` | `defaults.resolution` | `720p` | `480p` / `720p` / `1080p` / `4k`（受模型范围限制，见上表） |
   | `--ratio` | `defaults.ratio` | `adaptive` | `adaptive` / `16:9` / `4:3` / `1:1` / `3:4` / `9:16` / `21:9` |
   | `--duration` | `defaults.duration` | `5` | 整数秒（2.0: 4–15；2.5 系列: 4–30）或 `-1` 智能时长 |
   | `--generate-audio` / `--no-generate-audio` | `defaults.generate_audio` | 开 | 有声视频（人声 + 音效 + 背景音乐）；对话写进双引号效果更好 |
   | `--watermark` / `--no-watermark` | `defaults.watermark` | 关 | 右下角“AI 生成”水印 |
   | `--return-last-frame` / `--no-return-last-frame` | `defaults.return_last_frame` | 关 | 同时返回尾帧 JPEG，存为 `<输出名>-last-frame.jpg`，可作下一段首帧 |
   | `--output-format` | `defaults.output_format` | `mp4` | `mp4` / `mov`（`mov` 仅 2.5 系列） |
   | `--draft` / `--no-draft` | `defaults.draft` | 关 | 样片模式，仅 `doubao-seedance-2.5`；开启时自动用 480p |
   | `--task-type` | `defaults.task_type` | `auto` | `auto` / `reference` / `edit` / `extend`（显式 `edit`/`extend` 仅 2.5 系列；`edit`/`extend` 需参考视频；该字段只在带参考素材时发送，文生/首帧/首尾帧不发） |
   | `--priority` | `defaults.priority` | `0` | 0–9，越大越优先，仅影响排队顺序 |
   | `--web-search` / `--no-web-search` | `defaults.web_search` | 关 | 联网搜索工具（增加时延与用量） |
   | `--video-encrypt` / `--no-video-encrypt` | `video_encrypt` | 关 | 是否走官方 SDK 加密调用（见“前置条件”） |
   | `--public-key-path` / `--private-key-path` | `public_key_path` / `private_key_path` | 空（skill 目录 `keys/`） | 加密调用的 RSA 密钥 PEM 路径 |
   | `--input-video-seconds` | `defaults.input_video_seconds` | `0` | 含视频输入时的输入视频总时长（秒），仅用于费用估算（无视频输入时忽略；续查/查询可用记录里的值） |
   | `--first-frame` / `--last-frame` | — | — | 首帧/尾帧图：本地路径 / http(s) URL / `asset://` / data URI |
   | `--reference-image` | — | — | 参考图（可重复）：本地路径 / http(s) URL / `asset://` / data URI |
   | `--reference-video` | — | — | 参考视频（可重复）：仅 http(s) URL 或 `asset://` |
   | `--reference-audio` | — | — | 参考音频（可重复）：本地 MP3/WAV 自动转 data URI，或 http(s) URL / `asset://` / data URI |
   | `--draft-task` | — | — | Draft 样片任务 ID（仅 `doubao-seedance-2.5`）；只发送命令行显式参数 |
   | `--output` | `output_dir` | 自动 | 视频保存路径；默认 `<output_dir 或 cwd>/aicc-video-<task_id>.<扩展名>`；省略后缀时按 `output_format` 补全 |
   | `--task-id` | — | — | 续查已有任务，不重新提交（`generate` / `query`） |
   | `--poll-interval` / `--max-wait` | — | `15` / `1800` | 轮询间隔 / 最长等待（秒） |
   | `--timeout` | `request_timeout` | `300` | 创建/查询请求超时秒数（复杂任务创建可能要数分钟才返回 task_id） |
   | `--dry-run` | — | — | 预检：只打印将发送的请求体、warnings 和费用估算，不提交、不花钱 |
   | `--config` | — | skill 目录的 `config.json` | 改用别的配置文件 |

5. **预检并确认**：按「确认流程」执行——先 `--dry-run`（不提交、不花钱）读取 `request.body`、`warnings`、`cost_estimate`，自检并展示确认单；**用户明确回复确认后**，再用去掉 `--dry-run` 的同一条命令提交。
6. **汇报**：视频保存路径、task_id、实际时长/分辨率/比例（`actual`）、`usage.completion_tokens`、估算费用（`cost_estimate`）；有尾帧时给尾帧路径。

## 确认流程（必须遵守）

**每次新提交（`generate` 不带 `--task-id`，含 `--draft` 与 `--draft-task`）都必须先展示确认单、等用户明确确认后再提交。** 即使需求看起来很完整、用户说“直接生成”，也要先展示——确认的对象是编译后的提示词全文、全部生效参数和费用，用户没看到就不算确认。出确认单之前，用户没明确指定的关键配置必须先按下面「配置选择」让用户选（用户已说过“用默认/不用选”除外）；配置选择不等于最终确认。`--dry-run`、`generate --task-id` 续查、`query` 不产生新费用，不需要确认。

### 配置选择（出确认单前必须做）

出确认单前，先把用户还没有明确指定的关键配置交给用户选，不能直接拿 `config.json` 的默认值进确认单（用户已说“用默认 / 不用选”除外）：

- 关键配置：模型（`doubao-seedance-2.5-flash` 默认 / `doubao-seedance-2.5` / `doubao-seedance-2.0`）、分辨率、比例、时长、有声/无声、加密调用（`video_encrypt`，默认关；开启需安装官方 SDK + RSA 密钥对，见“前置条件”）。用户已经说过的值直接采用，不再重复问。
- 含参考视频的任务，配置选择时还要问清输入视频总时长（秒，`--input-video-seconds`，用于估算费用）；素材用途不明确时（只给图没说是首帧还是参考图）一并问清。
- 其他参数（水印、尾帧、输出格式、任务类型、优先级、联网搜索、输出路径、样片模式 `--draft`）用 `config.json` 默认值；`--draft-task` 在已生成样片、用样片出正式片时才提供。这些默认项不要逐条发给用户（确认单里会全部列出并标 `[默认]`），用户问起或要改再说。
- **有提问工具（如 Claude Code 的 AskUserQuestion）时必须用提问工具，并且一次只问一项**：每个问题单独发起，等用户回答后再问下一项，不要在一条消息或一次调用里把所有问题一起抛给用户。提问顺序：素材用途（不明确时）→ 模型 → 分辨率 → 比例 → 时长 → 有声/无声 → 加密调用 → 输入视频时长（含参考视频时），只问用户没指定的项。每题最多 4 个选项（用户总能选「其它」自定义），选项多于 4 个时只列常见的 3–4 个（推荐值标「推荐」），其余留给「其它」。用户答“默认 / 按推荐”→ 该项用推荐值，接着问下一项；用户说“全部按默认 / 别问了”→ 余下有默认值的项用 `config.json` 默认值并直接进入预检（素材用途不明确时仍要问清；含参考视频的输入视频时长可跳过，确认单费用标下限，用户同意即可）。没有提问工具（部分 CLI）时才退化为文本：一行一项编号列出未指定的关键项（每轮最多 4 项，超过 4 项时分轮继续；不要漏掉加密调用、素材用途、输入视频时长等关键项/条件项），让用户回复。每项给出推荐值（`config.json` 默认值）和影响（如分辨率越高费用越高；准确金额见确认单的 `cost_estimate`）。
- 逐项提问时，用户回“不用选”仅指当前项用推荐值；要跳过余下全部提问，需说“全部按默认 / 别问了”。用户给出选项 → 采用用户值。
- 用户回应配置选择之前，不得出确认单、不得提交。**配置选择 ≠ 最终确认**：选完后仍要按下面「确认单」展示完整提示词、全部生效参数和费用，等用户明确确认后才能提交。

配置选择选项参考（AskUserQuestion 一次只问一项、每题最多 4 个选项，其余选项让用户填「其它」；有提问工具时不要把下面整段当文本发给用户）：

```text
- 模型：doubao-seedance-2.5-flash（推荐）/ doubao-seedance-2.5 / doubao-seedance-2.0
- 分辨率：480p / 720p（推荐）/ 1080p / 4k（Flash 仅 480p/720p；1080p 支持 2.0/2.5；4k 仅 2.5）
- 比例：adaptive（推荐）/ 16:9 / 9:16 / 1:1（其余 3:4、4:3、21:9 留给「其它」）
- 时长：5 秒（推荐）/ 8 / 10（其他秒数或 -1 智能时长留给「其它」；2.0 为 4–15）
- 有声：开（推荐）/ 关
- 加密调用：关（推荐）/ 开（需安装官方 SDK 与 RSA 密钥；仅支持 2.0/2.5，2.5-flash 不支持加密，开时需改用 doubao-seedance-2.5 或 2.0）
```

### 确认单（展示给用户）

```
【待确认】视频生成
模式：文生视频 / 首帧图生视频 / 首尾帧 / 参考生视频 / 视频编辑 / 延长 / 样片
模型：<model> ｜ <resolution> ｜ <ratio> ｜ <duration 秒或“智能时长”>
参数：有声 <开/关> ｜ 水印 <开/关> ｜ 尾帧 <开/关> ｜ 输出格式 <mp4/mov> ｜ 任务类型 <auto/reference/edit/extend> ｜ 优先级 <0-9> ｜ 联网搜索 <开/关> ｜ 加密调用 <开/关> ｜ 输入视频时长 <N 秒/未填> ｜ 样片任务 <ID/—> ｜ 输出 <路径或路径模板>
提示词（全文）：
<完整提示词；太长时给出提示词文件路径并附全文>
素材：<本地路径或 URL，注明角色：首帧 / 参考图1 / 参考音频1 …>
预计费用：约 X 元（取自 cost_estimate，实际以 usage.completion_tokens 为准）
自检：未发现问题
请确认是否生成；要改哪项直接说。
```

- 参数逐项对照 `--dry-run` 的 `request.body` 和顶层字段（`video_encrypt` / `encryption`）填写，一个非默认参数都不能漏；每个参数标 `[指定]`（用户要求、需求明确或在配置选择中选定）、`[默认]`（来自 `config.json` 默认值）或 `[继承]`（`--draft-task` 时来自样片），让用户能发现默认值不合适。默认输出路径含 `<task_id>` 时写路径模板。
- `--draft-task` 的未显式参数继承自样片：`--dry-run` 输出带 `draft_task_inherited` 时按它展示继承值并标 `[继承]`；若 `cost_estimate.incomplete` 且 `basis` 为 `draft_task_record_missing`，确认单费用写“待定”并请用户显式指定分辨率/比例/时长，不要把 config 默认值当成实际生效值。
- 费用直接取 `--dry-run` 的 `cost_estimate`，不要自己心算；`duration=-1`（智能时长）时给 `cny_min`–`cny_max` 区间并注明时长由模型决定；`incomplete: true` 时说明“含参考视频但未给输入视频时长，费用是下限”，并建议用 `--input-video-seconds` 重新估算。
- `warnings` 必须逐条列入确认单（改写成用户能理解的话）；自检发现问题时写成“问题 + 建议 + 改动后的时长/费用”，并请用户决定是否仍要继续。
- 同一轮展示确认单后必须结束回复等用户回复，不能展示完紧接着提交。

### 确认规则

- 用户明确同意（“确认 / 可以 / 生成吧”）→ 按确认单里的命令提交。
- **快速通道**：用户回复带**明确最终值**并确认（如“确认，时长改成 10 秒”）→ 按最终值提交，不得改动用户没提到的项。快速通道只适用于**上一轮已经展示过确认单**后的回复：用户第一条消息里写“确认/直接生成”不算，仍要先出确认单。按最终值提交前重跑一次 `--dry-run`，若触发新的 `warnings`，先再确认一次。
- 用户要改但没给最终值（“短一点”“换个比例”）→ 改好后重新展示确认单。
- 用户没回复或回复含糊 → 不提交。
- 除“快速通道”里用户明确给出的最终值外，提交时命令与最近一次确认单不一致（任何参数或提示词变了）→ 重新展示确认单。

### 自检清单（出确认单前逐条检查）

1. **内容量 vs 时长**（经验估算，官方没有固定换算；2.5 官方只说每段内容太多会过度剪切或漏剧情、太少会自由发挥）：5 秒大约只装得下一个动作或一个转折；每多一个镜头/场景按 2–3 秒算；中文台词约 4 字/秒、英文约 2.5 词/秒；2.0 不响应时间戳，按镜头数估。台词念不完或镜头塞不下 → 在确认单写“自检发现”，给方案（加时长、删内容、拆成多条视频；2.5 可先用 `--draft` 样片试），等用户选，不要默默提交。
2. **音频 vs 需求**：要旁白/台词却关了有声、或不要声音却开着有声 → 提醒。
3. **素材 vs 模式**：首帧/首尾帧与参考素材互斥；参考视频只接受 http(s) URL 或 `asset://`（不接受本地文件/Base64）；2.5 系列首帧/编辑/延长 ratio 只能 adaptive；含参考视频的任务要估输入视频时长（`--input-video-seconds`）。
4. **分辨率/费用**：4k/1080p 只适合最终大屏使用，预览建议 720p，或用 2.5 的 `--draft` 样片（480p）先看效果。
5. **提示词质量**：按 `references/prompt-guide.md` 检查主体/动作/镜头/风格/声音是否齐；缺关键信息可以补，但改写后的提示词全文必须放进确认单，不能替用户默默改动意图。
6. 脚本 `warnings` 里的提醒（台词、时间轴、镜头数、@ 引用编号、提示词超长、Flash 加密提示等）必须原样吸收进确认单。

### 费用（用于确认单）

按输出视频 token 计费，只有成功生成的视频计费（审核等原因失败不收费）；实际以接口返回的 `usage.completion_tokens` 和账单为准（有最低 token 用量，实际可能高于估算）。

- 确认单直接取 `--dry-run` 的 `cost_estimate`，不要自己心算：固定时长看 `cny`，`duration=-1`（智能时长）看 `cny_min`–`cny_max`。
- 含参考视频的任务用 `--input-video-seconds <输入视频总时长>` 估算；未提供时 `cost_estimate.incomplete: true`，`cny` 只是下限，应请用户补充输入视频时长后重算。

## 命令

`<skill目录>` 为 SKILL.md 所在目录的绝对路径；在用户工作目录下执行：

```bash
# 预检（不提交、不花钱）：确认单的参数和费用取自这里
python "<skill目录>/scripts/aicc_video.py" generate --dry-run --prompt-file .aicc-video/prompt.md

# 提交（与确认单一致，去掉 --dry-run）：默认 doubao-seedance-2.5-flash、720p、5 秒、有声；短提示词可直接 --prompt "……"
python "<skill目录>/scripts/aicc_video.py" generate --prompt-file .aicc-video/prompt.md

# 指定模型/比例/时长；首帧图（2.5 系列首帧任务 ratio 只能 adaptive；加 --last-frame 即首尾帧）
python "<skill目录>/scripts/aicc_video.py" generate --prompt-file .aicc-video/prompt.md --model doubao-seedance-2.5 --ratio 16:9 --duration 10
python "<skill目录>/scripts/aicc_video.py" generate --prompt-file .aicc-video/prompt.md --first-frame first.png --duration 8

# 参考生视频（提示词里用 @图像1 / @视频1 / @音频1 指代；估算费用时给输入视频时长）
python "<skill目录>/scripts/aicc_video.py" generate --prompt-file .aicc-video/prompt.md --reference-image product.png --reference-video https://example.com/ref.mp4 --reference-audio voice.mp3 --input-video-seconds 10

# 视频编辑（2.5）：保留/修改写进提示词；ratio 必须 adaptive、duration 必须 -1
python "<skill目录>/scripts/aicc_video.py" generate --prompt-file .aicc-video/prompt.md --model doubao-seedance-2.5 --reference-video https://example.com/src.mp4 --task-type edit --ratio adaptive --duration -1

# 样片模式（2.5）：先生成 480p 样片，再用样片 task_id 出正式片
python "<skill目录>/scripts/aicc_video.py" generate --model doubao-seedance-2.5 --prompt-file .aicc-video/prompt.md --draft
python "<skill目录>/scripts/aicc_video.py" generate --model doubao-seedance-2.5 --prompt-file .aicc-video/prompt.md --draft-task <样片task_id>

# 加密调用（仅支持 2.0/2.5；2.5-flash 不支持加密）：config 设 video_encrypt 为 true（或加 --video-encrypt），按“前置条件”装好 SDK 和密钥
python "<skill目录>/scripts/aicc_video.py" generate --video-encrypt --model doubao-seedance-2.5 --prompt-file .aicc-video/prompt.md

# 续查已有任务（不重新提交；加密任务用记录里的 video_encrypt 和同一份私钥）
python "<skill目录>/scripts/aicc_video.py" generate --task-id <TASK_ID>

# 单次查询（已成功会自动下载；还在跑只返回状态；加 --wait 轮询到完成再下载）
python "<skill目录>/scripts/aicc_video.py" query --task-id <TASK_ID> [--wait]
```

## 输出与续查

- stdout 只输出一个 JSON（参数错误也是；`--help` 除外），进度日志走 stderr；退出码 0 成功，非 0 失败。
  - 成功：`{"ok": true, "status": "succeeded", "task_id", "model", "output_path", "video_url", "usage", "parameters", "actual", "warnings", "cost_estimate"}`；`actual` 是实际分辨率/比例/时长/帧率/seed；`warnings` 是非阻塞告警数组（没有则为 `[]`）；有尾帧时还有 `last_frame_url`、`last_frame_path`
  - 失败：`{"ok": false, "error": "...", ...}`；`status` 可能是 `failed` / `cancelled` / `expired` / `timeout` / `poll_error`；接口层看 `error_code` / `error_message` / `output`，HTTP 层看 `http_status` / `response_body`，SDK 层看 `sdk_error`
- 提交成功后写 `aicc-video-<task_id>.task.json`（固定在 `output_dir`，不随 `--output` 走），记录 model、parameters、output_path、input_paths、has_video_input、video_encrypt、input_video_seconds，加密任务还记录密钥路径；并在 stderr 打印 task_id。
- 轮询默认 15 秒一次、最多 30 分钟；网络错误或 HTTP 5xx / 429 重试，连续 3 次失败才停（`poll_error`）；其他 4xx 立即失败。命令被超时打断或看到 `timeout` / `poll_error` / 下载失败时：**不要重新提交**，用 `generate --task-id <TASK_ID>` 续查（沿用记录里的 model、video_encrypt、output_path；找不到记录时回退 config 默认并在 stderr 提示）。
- 创建请求超时/断线（错误 JSON 带 `submitted_uncertain: true`）时任务可能已创建并计费：先查任务列表/用量，不要直接重复提交。
- 服务端任务记录保留 7 天（本地 `aicc-video-<task_id>.task.json` 不会自动清理）；`video_url` / `last_frame_url` 有效期 24 小时，2.5 系列（含 Flash）下载次数上限 100 次；Draft 样片任务 ID 有效期 14 天。成功后视频已自动下载到 `output_path`，不要把 `video_url` 当长期存储。
- `--return-last-frame` 时尾帧自动下载为 `<输出名>-last-frame.jpg`；尾帧下载失败不影响视频成功，只在 stderr 警告。
- 输出检查：`--output` 不能指向输入文件或配置，也不能是目录；省略后缀时按 `output_format` 补全，给了后缀必须与 `output_format` 一致（2.0 固定 mp4）；覆盖已有文件会在 stderr 提示；续查 / 查询用命令行参数 + 任务记录里的 input_paths 做同样检查。`--poll-interval` 必须大于 0、`--max-wait` 不能为负。
- 素材限制：图片 JPEG/PNG/BMP/WEBP/TIFF/GIF/HEIC/HEIF，单张 < 30 MB，宽高比 [0.4, 2.5]、宽高像素 [300, 6000]；音频 MP3/WAV ≤ 15 MB（2.0 单段 2–15 秒/总 ≤ 15 秒，2.5 系列单段 2–30 秒/总 ≤ 30 秒）；视频 MP4/MOV（H.264/H.265）≤ 200 MB、24–60fps（2.0 单个 2–15 秒、最多 3 个、总 ≤ 15 秒；2.5 单个 2–30 秒、最多 10 个（Flash 5 个）、总 ≤ 30 秒）；整个请求体 ≤ 64 MB（超限请改用公网 URL / `asset://`）。脚本只校验本地文件的存在性、扩展名、大小和数量，其余由接口校验；URL 需公网可访问。2.0 不可仅传音频；2.5 系列可仅传音频。
- 提示词：有素材时可选（`--draft-task` 必须写）；建议中文 ≤ 500 字、英文 ≤ 1000 词；`warnings` 是启发式提醒（阈值见自检清单第 1、6 条），`--dry-run` 和成功结果都会返回，不阻断提交。
- 加密：查询响应带 `encrypted_key` 的任务会自动用创建时的私钥解密下载（找不到私钥会报错并提示 `--video-encrypt`）；下载时无 `x-tos-meta-enc-dek` 头的对象（如样片）按未加密保存并警告，非加密下载遇到该头会直接报错、不保存密文；解密失败可换回原私钥用 `query --task-id` 重试下载。
