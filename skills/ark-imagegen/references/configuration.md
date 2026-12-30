# ark-imagegen 配置参考

## 生效优先级

命令行参数 > 环境变量 > JSON 配置文件 > 内置默认值。

API Key 的查找顺序：

1. 如果配置了 `api_key_env`，先读取该环境变量。
2. 再读取 `ARK_IMAGE_API_KEY`（`api_key_env` 默认值也是它）。
3. 最后读取配置文件中的 `api_key`。

可以使用环境变量，也可以直接把 Key 填进技能目录下的本地 `config.json`。后一种方式更直观，但必须确保该文件不进入版本控制或公共同步位置。

## 配置文件位置

默认读取技能目录下与 `SKILL.md` 同级的 `config.json`：

```text
skills/ark-imagegen/config.json
```

当前仓库中的完整路径是：

```text
D:\WorkSpace\Projects\zeyu-skill\skills\ark-imagegen\config.json
```

仓库的 `.gitignore` 已忽略 `skills/ark-imagegen/config.json`，避免填写真实 Key 后被误提交。也可以用 `--config <path>` 或环境变量 `ARK_IMAGE_CONFIG` 指定其他本地路径。显式指定的文件不存在、不是合法 JSON 或包含未知字段时，脚本会直接报错。

示例：

```json
{
  "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
  "model": "doubao-seedream-5.5",
  "size": "1.5K",
  "output_format": "png",
  "watermark": true,
  "response_format": "b64_json",
  "timeout_seconds": 180,
  "api_key_env": "ARK_IMAGE_API_KEY"
}
```

如需直接写密钥，可在 JSON 中增加：

```json
{
  "api_key": "<ARK_API_KEY>"
}
```

把 `<ARK_API_KEY>` 替换为真实密钥，并自行确保该文件不进入版本控制、不被同步到公共位置。脚本会把尖括号占位符当作未配置，避免误发请求。

## 环境变量

| 变量 | 作用 |
|---|---|
| `ARK_IMAGE_API_KEY` | API Key。 |
| `ARK_IMAGE_MODEL` | 覆盖默认 `model`；支持 `flash`、`5.5`、`pro`、完整 Agent Plan 模型名或普通方舟 Model ID。 |
| `ARK_IMAGE_BASE_URL` | 覆盖 `base_url`。 |
| `ARK_IMAGE_CONFIG` | 指定配置文件路径。 |

PowerShell 当前会话可以把密钥读入变量，避免直接写进命令历史：

```powershell
$env:ARK_IMAGE_API_KEY = Read-Host "ARK_IMAGE_API_KEY"
```

需要长期保存时，可在 Windows“系统属性 → 环境变量”中添加用户变量 `ARK_IMAGE_API_KEY`，然后重新打开终端。

## 配置字段

| 字段 | 默认值 | 说明 |
|---|---|---|
| `base_url` | `https://ark.cn-beijing.volces.com/api/plan/v3` | 方舟 API Base URL；脚本自动追加 `/images/generations`。也可直接填写完整接口地址。 |
| `model` | `doubao-seedream-5.5` | 默认模型；可写 `flash`、`5.5`、`pro`、完整 Agent Plan 模型名或普通方舟 Model ID。 |
| `api_key` | 无 | 明文 API Key；可直接填进已 gitignore 的本地 `config.json`。 |
| `api_key_env` | `ARK_IMAGE_API_KEY` | 改用自定义名称的环境变量读取密钥。 |
| `size` | `1.5K` | 分辨率档位或 `宽x高`；可用值取决于模型。 |
| `output_format` | `png` | `png` 或 `jpeg`。 |
| `background` | 不发送 | `auto`、`transparent` 或 `opaque`。不配置时由模型决定。 |
| `watermark` | `true` | 是否添加“AI 生成”水印。 |
| `response_format` | `b64_json` | `b64_json` 或 `url`；脚本都会将图片保存为本地文件。 |
| `timeout_seconds` | `180` | 单次 API 请求与图片下载超时，范围 `(0, 3600]`。 |

未知字段会被拒绝，避免拼写错误被静默忽略。脚本不会输出 API Key 的实际值，只显示其来源。

## Agent Plan 与普通方舟

Agent Plan 使用专属 Key、专属 Base URL 和支持的模型别名。官方当前列出的三款生图模型及技能内快捷值：

| 模型 | 快捷值 | 建议场景 |
|---|---|---|
| `doubao-seedream-5.5` | `5.5` | 主力高质量出图，编辑更稳、成图更真 |
| `doubao-seedream-5.0-flash` | `flash` | 快速出图、批量草稿和快速迭代 |
| `doubao-seedream-5.0-pro` | `pro` | 精细编辑、多参考图和图层拆分 |

快捷值不区分大小写，例如 `FLASH`、`Flash` 都会解析到 `doubao-seedream-5.0-flash`。代码内置的完整别名还包括 `5-5`、`seedream-5-5`、`5.0-flash`、`5-0-flash`、`seedream-5.0-flash`、`5.0-pro`、`5-0-pro`、`seedream-5.0-pro`。不认识的字符串会作为普通方舟 Model ID 原样发送。

默认配置即 Agent Plan：

```json
{
  "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
  "model": "doubao-seedream-5.5"
}
```

把固定默认模型改成 Flash 或 5.5：

```json
{
  "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
  "model": "flash"
}
```

```json
{
  "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
  "model": "doubao-seedream-5.5"
}
```

普通方舟 API 的 Base URL 为 `https://ark.cn-beijing.volces.com/api/v3`，模型通常使用带版本号的 Model ID，例如 `doubao-seedream-5-5-261028`。实际可用模型以账号控制台和官方模型列表为准。

Agent Plan 专属 API Key 不能与普通方舟或 Coding Plan 端点混用，否则可能返回 401/403，或产生非预期费用。

## 调用示例

检查配置（只显示 Key 来源，不显示密钥）：

```powershell
python -X utf8 scripts/ark_imagegen.py --check-config
```

查看全部可选模型（无需 Key，不访问网络）：

```powershell
python -X utf8 scripts/ark_imagegen.py --list-models
```

查看实际请求但不发送：

```powershell
python -X utf8 scripts/ark_imagegen.py "雨夜霓虹灯下的橘猫" --dry-run
```

用 Flash 文生图：

```powershell
python -X utf8 scripts/ark_imagegen.py "雨夜霓虹灯下的橘猫" --model flash --out "output/cat-flash.png"
```

用 Seedream 5.5 文生图：

```powershell
python -X utf8 scripts/ark_imagegen.py "雨夜霓虹灯下的橘猫" --model 5.5 --out "output/cat-55.png"
```

透明背景 PNG：

```powershell
python -X utf8 scripts/ark_imagegen.py "透明背景的陶瓷咖啡杯，产品摄影" `
  --model 5.5 --background transparent --output-format png --out "output/cup.png"
```

参考图编辑：

```powershell
python -X utf8 scripts/ark_imagegen.py "把背景换成雪山日落，保持主体不变" `
  --model pro --image "D:\images\input.png" --out "output\edited.png"
```

临时切换模型或普通方舟端点：

```powershell
python -X utf8 scripts/ark_imagegen.py "产品海报" `
  --base-url "https://ark.cn-beijing.volces.com/api/v3" `
  --model "doubao-seedream-5-5-261028"
```

参考图参数可传 HTTP(S) URL、`data:image/...;base64,...` 或本地图片路径。可重复传入多个 `--image`，上限和可用能力由所选模型决定。

## 输出行为

- 未传 `--out` 时保存到当前工作目录的 `output/ark-imagegen/seedream-<时间>-<随机串>.<后缀>`。
- `--out` 可以是文件，也可以是已存在的目录或以 `/`、`\` 结尾的目录。
- 明确指定文件名但未加 `--force` 时，若文件已存在则自动改用 `name-2.ext`、`name-3.ext`。
- 响应返回多张图片时会全部保存；普通文生图通常只返回一张。
- 写入使用临时文件加原子替换，避免中断后留下半张图片。
