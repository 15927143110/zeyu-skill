---
name: moma-happywan-video
description: "用移动云 MoMA 平台上的 HappyWan 模型（通义实验室）生成视频——文生视频、首帧/尾帧/首尾帧图生视频、参考生视频（参考图/参考音频声纹/参考视频），可指定旁白与人声音色、动作表情、画面比例、时长和分辨率（480P/720P/1080P）。Use whenever the user wants to generate or create a video from text, an image, or reference media: 生成视频、做个视频、文生视频、图生视频、用这张图生成视频、首帧生视频、参考生视频、声纹参考、音色参考、用这段音频的声音、给视频配旁白/配音, or mentions HappyWan / HappyWan-Prime / qwen/happywan — even if they don't name a model or API. 按输出秒数收费；任何新提交前都必须展示确认单并取得用户明确确认，见“确认流程”。"
---

# HappyWan 视频生成

通过移动云 MoMA 平台的 HappyWan 异步接口生成视频：文生视频、首帧/尾帧/首尾帧图生视频、参考生视频（参考图 / 参考音频声纹 / 参考视频，提示词里用 `@图1`、`@音频1`、`@视频1` 指代）。

本文件所在目录称为 **skill 目录**（含 `scripts/happywan.py`、`config.json`、`references/prompt-guide.md`）。**所有命令都在用户的工作目录（cwd）下执行**：提示词文件（`.happywan/prompt.md`）、素材、输出和任务记录都相对 cwd；命令里的 `<skill目录>` 只用来定位脚本，默认配置也由脚本按自身位置找到，与 cwd 无关。

## 前置条件

- 脚本：skill 目录下的 `scripts/happywan.py`，只用 Python 3 标准库，无需安装依赖；命令里的 `python` 在 macOS/Linux 上通常是 `python3`
- 配置：skill 目录下的 `config.json`，`api_key` 必填，其余字段已填好默认值。优先级：命令行参数 > `config.json` > 内置默认
- 换模型：把 `config.json` 的 `"model"` 改成 `qwen/happywan-prime`（优速版）即可
- 需要能访问 `https://moma.cmecloud.cn` 和返回的视频下载地址；若所在 agent 的沙箱/权限规则拦了网络（例如 Codex 沙箱默认禁网），按该 agent 的方式申请联网权限后再运行，不要因此重新提交任务
- 报错提示缺少 `api_key`，或接口返回 401/403 时，请用户把 MoMA API Key 填进 `config.json` 的 `api_key` 字段（MoMA 控制台 → API Key 管理）；不要向用户索要 key 后自己写入

## 工作流程

1. **拆解需求**：提示词、素材模式、比例、时长、分辨率、要不要旁白/人声。
   - **首帧/尾帧模式**（`reference_task_type=auto`）：`--first-frame` / `--last-frame`，画面严格从指定图起幅
   - **参考生视频模式**（`reference_task_type=reference`，传任一 `--reference-*` 即切换）：`--reference-image` / `--reference-audio` / `--reference-video`，可复刻声纹、参考人物外观/场景/动作，但**不锁定首帧**
   - 两种模式的素材**本脚本当前不允许混用**（提交前报错；接口层面是否互斥以 MoMA 文档为准）；没有素材就是文生视频
2. **配置选择**：用户没明确指定的关键配置（分辨率、比例、时长、有声/无声；素材用途不明确时问清）先让用户选，不能直接拿 `config.json` 默认值出确认单；用户已指定的值不再重复问。按「确认流程 › 配置选择」执行。
3. **写提示词**：先读 `<skill目录>/references/prompt-guide.md`（其中区分了官方规范与本 skill 约定）。
   - 文生视频、参考生视频需要控制全片风格、一致性和分镜细节时，按官方高级公式写：概要 +（有参考素材时）参考素材绑定 + 整体设定 + 分镜设计；简单单镜头可用基础公式或简版结构。场景/主体/美学/全局控制放进整体设定；分镜按时间顺序写清每段的主体、动作、镜头和声音，官方允许「镜头编号」或「时间戳」两种分段写法。
   - 本 skill 约定：多镜头优先用 `镜头 1（00:00–00:01.5）：……`；一镜到底若需要按时间段描述，只用纯时间戳分段（如 `00:00–00:04：……`），不要写 `镜头 1/镜头 2`，并在全局控制写明「全程一镜到底，不要切镜」——脚本按「镜头 + 数字」统计镜头数，纯时间段不会被计入；单镜头不必硬拆时间段，但要写清主体、动作、镜头和声音，不要只写没有内容的孤立标签。
   - 旁白/台词原句必须用引号并紧跟在冒号后；音色、动作表情、镜头、声音、负向约束一并写清。有明确风格时，风格词后用光线、色彩、材质等具体特征说明画面效果。首帧/尾帧图生视频可用简版结构（动作与表情 / 镜头 / 声音）；有多个镜头或要按时间段控节奏时也用分镜。
   - 存成工作目录下的 Markdown 文件（例如 `.happywan/prompt.md`，UTF-8）。纯图生视频、不写文字要求时可以完全不写 prompt。
4. **定参数**：把用户选定的配置写成命令行参数（下表是全部可选项；用户没改的其余参数用 `config.json` 默认值）。

   | 命令行参数 | 默认 | 可选值 |
   |---|---|---|
   | `--resolution` | `720P` | `480P` / `720P` / `1080P`（接口默认 1080P；本 skill 默认 720P 以省费用） |
   | `--ratio` | `adaptive` | `adaptive` / `21:9` / `16:9` / `4:3` / `1:1` / `3:4` / `9:16` |
   | `--duration` | `-1` | `2`–`45` 的整数（秒），`-1` 为智能时长 |
   | `--audio` / `--no-audio` | 开 | 要旁白/人声必须有音轨 |
   | `--watermark` / `--no-watermark` | 关 | |
   | `--return-last-frame` / `--no-return-last-frame` | 关 | 同时返回尾帧图（JPEG），存为 `<输出文件名>-last-frame.jpg` |
   | `--output-format` | `mp4` | `mp4` / `mov` |
   | `--output` | 自动 | 保存路径；默认存到 `output_dir`（为空则当前目录）下 `happywan-<task_id>.<扩展名>` |
   | `--reference-image` | — | 参考图（可重复，最多 50 张）：本地路径 / http(s) URL / data URI |
   | `--reference-audio` | — | 参考音频/声纹（可重复，最多 10 段）：本地 MP3/WAV 自动转 Data URI，或 http(s) URL / data URI，单个 ≤15 MB |
   | `--reference-video` | — | 参考视频（可重复，最多 10 段）：仅 http(s) URL |
   | `--task-id` | — | 续查已有任务：不重新提交，只轮询并下载（生成参数会被忽略） |
   | `--poll-interval` | `15` | 轮询间隔（秒） |
   | `--max-wait` | `1800` | 最长等待（秒） |
   | `--dry-run` | — | 预检：只打印将发送的请求体、warnings 和费用估算，不提交、不花钱 |
   | `--config` | skill 目录的 `config.json` | 改用别的配置文件 |

5. **预检并确认**：按「确认流程」执行——先 `--dry-run`（不提交、不花钱）读取 `request.body`、`warnings`、`cost_estimate`，自检并展示确认单；**用户明确回复确认后**，再用去掉 `--dry-run` 的同一条命令提交。
6. **汇报**：视频保存路径、task_id、实际输出时长（`usage.output_video_duration` 秒）、估算费用（`cost_estimate`）；可顺带提 `usage.SR`（分辨率）、`usage.ratio`（比例）、`usage.fps`（帧率）。

## 确认流程（必须遵守）

**每次新提交（`generate` 不带 `--task-id`）都必须先展示确认单、等用户明确确认后再提交。** 即使需求看起来很完整、用户说“直接生成”，也要先展示——确认的对象是编译后的提示词全文、全部生效参数和费用，用户没看到就不算确认。出确认单之前，用户没明确指定的关键配置必须先按下面「配置选择」让用户选（用户已说过“用默认/不用选”除外）；配置选择不等于最终确认。`--dry-run`、`generate --task-id` 续查、`query` 不产生新费用，不需要确认。

### 配置选择（出确认单前必须做）

出确认单前，先把用户还没有明确指定的关键配置交给用户选，不能直接拿 `config.json` 的默认值进确认单（用户已说“用默认 / 不用选”除外）：

- 关键配置：分辨率、比例、时长、有声/无声。用户已经说过的值直接采用，不再重复问。
- 素材用途不明确时（只给图没说是首帧还是参考图）在配置选择时一并问清。
- 其他参数（水印、尾帧、输出格式、输出路径）用 `config.json` 默认值；这些默认项不要逐条发给用户（确认单里会全部列出并标 `[默认]`），用户问起或要改再说。
- **有提问工具（如 Claude Code 的 AskUserQuestion）时必须用提问工具**，不要写一大段文本把所有问题一次性列给用户。单次最多 4 个问题、每题最多 4 个选项（用户总能选「其它」自定义）；选项多于 4 个时只列常见的 3–4 个（推荐值标「推荐」），其余留给「其它」；关键配置超过 4 项时分两轮问。没有提问工具（部分 CLI）时才退化为文本：一行一项编号列出未指定的关键项（每轮最多 4 项，超过 4 项时分轮继续；不要漏掉关键项/条件项），让用户回复。每项给出推荐值（`config.json` 默认值）和影响（如 480P 0.3 元/秒、720P 0.6 元/秒、1080P 1.2 元/秒；准确金额见确认单的 `cost_estimate`）。
- 用户回复“默认 / 按推荐 / 不用选” → 采用推荐值；用户给出选项 → 采用用户值。
- 用户回应配置选择之前，不得出确认单、不得提交。**配置选择 ≠ 最终确认**：选完后仍要按下面「确认单」展示完整提示词、全部生效参数和费用，等用户明确确认后才能提交。

配置选择选项参考（用 AskUserQuestion 时单次最多 4 题、每题最多 4 个选项，其余选项让用户填「其它」；有提问工具时不要把下面整段当文本发给用户）：

```text
- 分辨率：480P（0.3 元/秒）/ 720P（推荐，0.6 元/秒）/ 1080P（1.2 元/秒）
- 比例：adaptive（推荐）/ 16:9 / 9:16 / 1:1（其余 3:4、4:3、21:9 留给「其它」）
- 时长：智能时长 -1（推荐）/ 5 秒 / 8 秒 / 10 秒（其余 2–45 秒留给「其它」）
- 有声：开（推荐）/ 关
```

### 确认单（展示给用户）

```
【待确认】视频生成
模式：文生视频 / 首帧图生视频 / 首尾帧 / 参考生视频（参考图/参考音频/参考视频）
模型：<model> ｜ <resolution> ｜ <ratio> ｜ <duration 秒或“智能时长”>
参数：有声 <开/关> ｜ 水印 <开/关> ｜ 尾帧 <开/关> ｜ 输出格式 <mp4/mov> ｜ 素材模式 <auto/reference> ｜ 输出 <路径或路径模板>
提示词（全文）：
<完整提示词；太长时给出提示词文件路径并附全文>
素材：<本地路径或 URL，注明角色：首帧 / 参考图1 / 参考音频1 …>
预计费用：约 X 元（取自 cost_estimate，按实际输出秒数计费）
自检：未发现问题
请确认是否生成；要改哪项直接说。
```

- 参数逐项对照 `--dry-run` 的 `request.body` 填写，一个非默认参数都不能漏；每个参数标 `[指定]`（用户要求、需求明确或在配置选择中选定）或 `[默认]`（来自 `config.json` 默认值），让用户能发现默认值不合适。默认输出路径含 `<task_id>` 时写路径模板。
- 费用直接取 `--dry-run` 的 `cost_estimate`，不要自己心算；`duration=-1`（智能时长）时给 `cny_min`–`cny_max` 区间并注明按实际输出秒数计费。
- `warnings` 必须逐条列入确认单（改写成用户能理解的话）；自检发现问题时写成“问题 + 建议 + 改动后的时长/费用”，并请用户决定是否仍要继续。
- 同一轮展示确认单后必须结束回复等用户回复，不能展示完紧接着提交。

### 确认规则

- 用户明确同意（“确认 / 可以 / 生成吧”）→ 按确认单里的命令提交。
- **快速通道**：用户回复带**明确最终值**并确认（如“确认，时长改成 10 秒”）→ 按最终值提交，不得改动用户没提到的项。快速通道只适用于**上一轮已经展示过确认单**后的回复：用户第一条消息里写“确认/直接生成”不算，仍要先出确认单。按最终值提交前重跑一次 `--dry-run`，若触发新的 `warnings`，先再确认一次。
- 用户要改但没给最终值（“短一点”“换个比例”）→ 改好后重新展示确认单。
- 用户没回复或回复含糊 → 不提交。
- 除“快速通道”里用户明确给出的最终值外，提交时命令与最近一次确认单不一致（任何参数或提示词变了）→ 重新展示确认单。

### 自检清单（出确认单前逐条检查）

1. **内容量与时长**（官方原则：每段要能容纳相应的动作和台词；内容过少会给模型更多发挥空间，内容过多可能压缩动作、加快语速或导致情节/台词遗漏。官方只给出台词密度上限建议——中文不多于 10 字/秒、英文不多于 5 词/秒，没有规定每个镜头固定多少秒，也没有台词时长换算）：脚本的「镜头数 × 2 秒」「台词约 4 字/秒（英文 2.5 词/秒）」只是启发式估算，不是官方限制。若台词明显念不完、连续动作明显塞不下，或内容过少可能让画面失控 → 在确认单写“自检发现”，给出方案（加时长、精简内容、拆成多条视频），等用户选，不要默默提交；`--duration -1` 时长由模型决定，估算不出来时提醒用户可指定时长。调整内容量时优先精简次要镜头/动作/台词，不要为了凑时长把光线、色彩、材质、运镜、声音等关键描述删空。
2. **音频 vs 需求**：要旁白/台词却关了 `--audio`（或 config 的 `defaults.audio: false`）、或不要声音却开着音频 → 提醒。
3. **素材 vs 模式**：首帧/尾帧 与 参考素材（reference 模式）本脚本当前不允许混用（接口层面是否互斥以 MoMA 文档为准）；参考视频只能 http(s) URL；声纹参考要在提示词里写清 `@音频1` 的用途；帧图编号：仅首帧或仅尾帧为 `@图1`，首帧+尾帧为 `@图1`/`@图2`。
4. **分辨率/费用**：1080P 单价是 720P 的 2 倍，预览建议 720P 或 480P。
5. **提示词质量**：按 `references/prompt-guide.md` 检查主体/动作/镜头/声音/风格是否具体。有明确风格时，风格词后用光线、色彩、材质等说明画面效果；不要求固定清单（例如只有雨夜湿地才需要写倒影，只有开启音频才需要写配乐/旁白）；缺关键信息可以补，但改写后的提示词全文必须放进确认单，不能替用户默默改动意图。
6. 脚本 `warnings` 里的内容类提醒（台词、时间轴、镜头数、@ 引用编号）必须原样吸收进确认单并说明触发原因。台词和镜头数的换算只是启发式估算，仅供参考，不要为了消除告警机械改镜头数或把提示词写空；时间轴超过时长、@ 引用编号超出素材数量等明确问题应修正或请用户确认后再提交。

### 费用（用于确认单）

按输出视频秒数计费（480P 0.3 元/秒，720P 0.6 元/秒，1080P 1.2 元/秒；`--duration -1` 时实际时长 2–45 秒由模型决定）。

- 确认单直接取 `--dry-run` 的 `cost_estimate`，不要自己心算：固定时长看 `cny`（含 `unit_price_cny_per_second`、`duration_seconds`），`duration=-1` 看 `cny_min`–`cny_max`。
- 成功 JSON 的 `cost_estimate` 按 `usage.output_video_duration` 实际秒数计算（`basis: "usage.output_video_duration"`），以实际账单为准。

## 命令

`<skill目录>` 为 SKILL.md 所在目录的绝对路径；在用户工作目录下执行：

```bash
# 预检（不提交、不花钱）：确认单的参数和费用取自这里
python "<skill目录>/scripts/happywan.py" generate --dry-run --prompt-file .happywan/prompt.md

# 提交（与确认单一致，去掉 --dry-run）：文生视频（含旁白）；短提示词可直接 --prompt "……"
python "<skill目录>/scripts/happywan.py" generate --prompt-file .happywan/prompt.md --ratio 16:9 --duration 10

# 首帧图生视频（本地图片自动转 Data URI，也接受 http(s) URL；加 --last-frame 即首尾帧；只给图不带 prompt 时去掉 --prompt-file）
python "<skill目录>/scripts/happywan.py" generate --prompt-file .happywan/prompt.md --first-frame path/to/first.png --ratio 9:16 --duration 8

# 参考生视频（声纹参考）：参考图 + 参考音频，提示词里用 @图1 / @音频1 指代
python "<skill目录>/scripts/happywan.py" generate --prompt-file .happywan/prompt.md --reference-image portrait.png --reference-audio voice.mp3 --ratio 16:9 --duration 10

# 续查已有任务（不重新提交）
python "<skill目录>/scripts/happywan.py" generate --task-id <TASK_ID>

# 单次查询（已成功会自动下载；加 --wait 轮询到完成再下载）
python "<skill目录>/scripts/happywan.py" query --task-id <TASK_ID> [--wait]
```

## 输出与续查

- stdout 只输出一个 JSON（参数错误也是；`--help` 除外），进度日志走 stderr；退出码 0 成功，非 0 失败。
  - 成功：`{"ok": true, "status": "SUCCEEDED", "task_id", "model", "output_path", "video_url", "usage", "parameters", "warnings", "cost_estimate"}`；`warnings` 是非阻塞告警数组（没有则为 `[]`），`cost_estimate` 按 `usage.output_video_duration` 计算；有尾帧时（`--return-last-frame` 或 `defaults.return_last_frame`）还有 `last_frame_path`、`last_frame_url`
  - 失败：`{"ok": false, "error": "...", ...}`；`status` 可能是 `FAILED` / `CANCELED` / `UNKNOWN` / `TIMEOUT` / `POLL_ERROR`；先看 `error`，接口层看 `output.code` / `output.message`，HTTP 层看 `http_status` / `response_body`
- 提交成功后写 `happywan-<task_id>.task.json`（固定在 `output_dir`，不随 `--output` 走），并在 stderr 打印 task_id。
- 轮询默认 15 秒一次、最多 30 分钟；网络错误或 HTTP 5xx / 429 重试，连续 3 次失败才停（`POLL_ERROR`）；其他 4xx 立即失败。命令被超时打断或看到 `TIMEOUT` / `POLL_ERROR` / 下载失败时：**不要重新提交**，用 `generate --task-id <TASK_ID>` 续查（沿用记录里的 model 和 output_path；找不到记录时回退 config 默认并在 stderr 提示）。
- `task_id` 和 `video_url` 有效期均为 24 小时；成功后视频已自动下载到 `output_path`，不要把 `video_url` 当长期存储。
- `--return-last-frame` 尾帧自动下载为 `<输出名>-last-frame.jpg`；尾帧下载失败不影响视频成功，只在 stderr 警告。
- `--output` 不能指向输入文件或配置，也不能是目录（`--dry-run` 也检查）；覆盖已有文件会在 stderr 提示；`--poll-interval` 必须大于 0、`--max-wait` 不能为负。
- 素材限制：首帧/尾帧各最多 1 张（≤ 30 MB，单边 240–8000 像素，JPEG/PNG/BMP/WEBP/HEIC/HEIF/TIFF/GIF，可传 data: URI）；参考图最多 50 张（规则同首帧）；参考音频最多 10 段（MP3/WAV，单段 2–45 秒、≤ 15 MB、总时长 ≤ 45 秒）；参考视频最多 10 段（仅 http(s) URL，单段 2–45 秒、≤ 200 MB、总时长 ≤ 45 秒）。脚本只校验本地文件的存在性、扩展名、大小和数量，其余由接口校验。
- prompt 与图片/素材至少提供一项；prompt 上限 25000 字符。`warnings` 为非阻断提醒，内容/时长类包含两类：
  - 确定性检查：时间轴（`N 秒`、`0-4s`/`0–4 秒`、`00:00–00:05` 等形式，包括概要里的总时长；引号内文字不计入）超过 `--duration`（`-1` 时按 45 秒上限）、`@图N`/`@图像N`/`@图片N`/`@视频N`/`@音频N` 编号为 0 或超过素材数量（首帧/尾帧计入图片）、关闭音频但提示词含台词/旁白；
  - 启发式估算：冒号后引号内的台词按中文 4 字/秒（英文 2.5 词/秒）估算念完所需时间（字幕、标题、标语、招牌、文字等非台词标签后的引号不计入）、`镜头 N` 个数 × 2 秒超过时长（`-1` 时按 45 秒上限）。
  两类都只告警、不阻断提交，用于提示确认单；其中确定性检查（时间轴、素材引用编号、音频开关）应修正或请用户明确确认后再提交。
