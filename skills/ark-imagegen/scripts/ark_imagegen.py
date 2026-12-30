#!/usr/bin/env python3
"""调用用户配置的火山方舟 Seedream 图片生成 API。

零第三方依赖，支持 Agent Plan 与普通方舟 Base URL。
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib import error, parse, request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

VERSION = "1.1.0"

ENV_API_KEY = "ARK_IMAGE_API_KEY"
ENV_BASE_URL = "ARK_IMAGE_BASE_URL"
ENV_MODEL = "ARK_IMAGE_MODEL"
ENV_CONFIG = "ARK_IMAGE_CONFIG"
SKILL_DIR = Path(__file__).resolve().parent.parent

DEFAULT_BASE_URL = "https://ark.cn-beijing.volces.com/api/plan/v3"
DEFAULT_MODEL = "doubao-seedream-5.5"
DEFAULT_SIZE = "1.5K"
DEFAULT_OUTPUT_FORMAT = "png"
DEFAULT_RESPONSE_FORMAT = "b64_json"
DEFAULT_TIMEOUT_SECONDS = 180.0
DEFAULT_WATERMARK = True

ALLOWED_CONFIG_KEYS = {
    "api_key",
    "api_key_env",
    "base_url",
    "model",
    "size",
    "output_format",
    "background",
    "watermark",
    "response_format",
    "timeout_seconds",
}
OUTPUT_FORMATS = {"png", "jpeg"}
BACKGROUNDS = {"auto", "transparent", "opaque"}
RESPONSE_FORMATS = {"b64_json", "url"}
MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
FORMAT_SUFFIX = {"png": ".png", "jpeg": ".jpeg"}
SUFFIX_FORMAT = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}


@dataclass(frozen=True)
class SeedreamModel:
    model_id: str
    aliases: tuple[str, ...]
    description: str


AGENT_PLAN_MODELS: tuple[SeedreamModel, ...] = (
    SeedreamModel(
        model_id="doubao-seedream-5.5",
        aliases=("5.5", "5-5", "seedream-5.5", "seedream-5-5"),
        description="高质量主力档：成图更真、编辑更稳，支持透明背景与可编辑文字图层。",
    ),
    SeedreamModel(
        model_id="doubao-seedream-5.0-flash",
        aliases=("flash", "5.0-flash", "5-0-flash", "seedream-5.0-flash"),
        description="快速出图档：适合高频草稿和批量创意，支持参考图、透明背景与图层拆分。",
    ),
    SeedreamModel(
        model_id="doubao-seedream-5.0-pro",
        aliases=("pro", "5.0-pro", "5-0-pro", "seedream-5.0-pro"),
        description="精细编辑档：适合复杂图像编辑、多参考图与图层拆分。",
    ),
)


def _build_model_alias_map() -> dict[str, str]:
    alias_map: dict[str, str] = {}
    for option in AGENT_PLAN_MODELS:
        alias_map[option.model_id.lower()] = option.model_id
        for alias in option.aliases:
            alias_map[alias.lower()] = option.model_id
    return alias_map


MODEL_ALIAS_MAP = _build_model_alias_map()


class ConfigError(Exception):
    """配置、参数或本地输入不合法。"""


class ApiError(Exception):
    """远程 API 或网络请求失败。"""


@dataclass(frozen=True)
class Settings:
    base_url: str
    model: str
    size: str
    output_format: str
    background: str | None
    watermark: bool
    response_format: str
    timeout_seconds: float
    api_key: str | None
    api_key_source: str | None
    config_path: Path
    config_exists: bool


def default_config_path() -> Path:
    return SKILL_DIR / "config.json"


def _validate_config_data(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ConfigError("配置文件顶层必须是 JSON object")

    errors: list[str] = []
    unknown = sorted(set(data) - ALLOWED_CONFIG_KEYS)
    if unknown:
        errors.append(f"未知字段: {', '.join(unknown)}")

    for key in (
        "api_key",
        "api_key_env",
        "base_url",
        "model",
        "size",
        "output_format",
        "background",
        "response_format",
    ):
        if key in data and data[key] is not None and not isinstance(data[key], str):
            errors.append(f"{key} 必须是字符串")

    for key in ("api_key_env", "base_url", "model", "size"):
        if key in data and isinstance(data[key], str) and not data[key].strip():
            errors.append(f"{key} 不能为空")

    if (
        "output_format" in data
        and data["output_format"] is not None
        and isinstance(data["output_format"], str)
        and data["output_format"].lower() not in OUTPUT_FORMATS
    ):
        errors.append("output_format 只能是 png 或 jpeg")

    if (
        "background" in data
        and data["background"] is not None
        and isinstance(data["background"], str)
        and data["background"].lower() not in BACKGROUNDS
    ):
        errors.append("background 只能是 auto、transparent 或 opaque")

    if (
        "response_format" in data
        and data["response_format"] is not None
        and isinstance(data["response_format"], str)
        and data["response_format"].lower() not in RESPONSE_FORMATS
    ):
        errors.append("response_format 只能是 b64_json 或 url")

    if "watermark" in data and not isinstance(data["watermark"], bool):
        errors.append("watermark 必须是 true 或 false")

    if "timeout_seconds" in data:
        timeout = data["timeout_seconds"]
        if (
            not isinstance(timeout, (int, float))
            or isinstance(timeout, bool)
            or timeout <= 0
            or timeout > 3600
        ):
            errors.append("timeout_seconds 必须是大于 0 且不超过 3600 的数字")

    if errors:
        raise ConfigError("；".join(errors))
    return data


def load_config_file(path: Path, required: bool) -> dict[str, Any]:
    if not path.exists():
        if required:
            raise ConfigError(f"配置文件不存在: {path}")
        return {}
    if not path.is_file():
        raise ConfigError(f"配置路径不是文件: {path}")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"配置文件不是合法 JSON {path}: {exc.msg} (line {exc.lineno})") from exc
    return _validate_config_data(data)


def _choose_str(
    cli_value: str | None,
    env_value: str | None,
    config_value: Any,
    default: str,
) -> str:
    if cli_value is not None:
        return cli_value.strip()
    if env_value is not None and env_value.strip():
        return env_value.strip()
    if isinstance(config_value, str) and config_value.strip():
        return config_value.strip()
    return default


def resolve_model_name(raw_model: str) -> str:
    """把内置快捷别名解析为 Agent Plan 模型名；其他 Model ID 原样透传。"""
    value = raw_model.strip()
    return MODEL_ALIAS_MAP.get(value.lower(), value)


def build_settings(args: argparse.Namespace, env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env

    cli_config = getattr(args, "config", None)
    env_config = env.get(ENV_CONFIG)
    if cli_config:
        config_path = Path(cli_config).expanduser()
        config_required = True
    elif env_config and env_config.strip():
        config_path = Path(env_config.strip()).expanduser()
        config_required = True
    else:
        config_path = default_config_path()
        config_required = False

    config_exists = config_path.is_file()
    config = load_config_file(config_path, config_required)

    base_url = _choose_str(
        getattr(args, "base_url", None),
        env.get(ENV_BASE_URL),
        config.get("base_url"),
        DEFAULT_BASE_URL,
    )
    model = resolve_model_name(
        _choose_str(
            getattr(args, "model", None),
            env.get(ENV_MODEL),
            config.get("model"),
            DEFAULT_MODEL,
        )
    )
    size = _choose_str(
        getattr(args, "size", None),
        None,
        config.get("size"),
        DEFAULT_SIZE,
    )

    cli_output_format = getattr(args, "output_format", None)
    output_format = (
        str(cli_output_format).strip().lower()
        if cli_output_format is not None
        else str(config.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
    )

    cli_background = getattr(args, "background", None)
    if cli_background is not None:
        background: str | None = cli_background.strip().lower()
    elif "background" in config and config["background"] is not None:
        background = str(config["background"]).strip().lower()
    else:
        background = None

    cli_watermark = getattr(args, "watermark", None)
    watermark = cli_watermark if cli_watermark is not None else config.get("watermark", DEFAULT_WATERMARK)

    cli_response_format = getattr(args, "response_format", None)
    response_format = (
        str(cli_response_format).strip().lower()
        if cli_response_format is not None
        else str(config.get("response_format", DEFAULT_RESPONSE_FORMAT)).strip().lower()
    )

    cli_timeout = getattr(args, "timeout", None)
    timeout_value = cli_timeout if cli_timeout is not None else config.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)

    api_key: str | None = None
    api_key_source: str | None = None
    env_names: list[str] = []
    configured_env = config.get("api_key_env")
    if isinstance(configured_env, str) and configured_env.strip():
        env_names.append(configured_env.strip())
    if ENV_API_KEY not in env_names:
        env_names.append(ENV_API_KEY)
    for name in env_names:
        candidate = env.get(name)
        if candidate and candidate.strip():
            api_key = candidate.strip()
            api_key_source = f"env:{name}"
            break
    if api_key is None:
        configured_key = config.get("api_key")
        if isinstance(configured_key, str) and configured_key.strip():
            api_key = configured_key.strip()
            api_key_source = f"config:{config_path}"

    settings = Settings(
        base_url=base_url,
        model=model,
        size=size,
        output_format=output_format,
        background=background,
        watermark=watermark if isinstance(watermark, bool) else DEFAULT_WATERMARK,
        response_format=response_format,
        timeout_seconds=float(timeout_value),
        api_key=api_key,
        api_key_source=api_key_source,
        config_path=config_path,
        config_exists=config_exists,
    )
    validate_settings(settings)
    return settings


def validate_settings(settings: Settings) -> None:
    parsed = parse.urlsplit(settings.base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigError(f"base_url 必须是合法的 http(s) URL: {settings.base_url!r}")
    if parsed.username or parsed.password:
        raise ConfigError("base_url 不应包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise ConfigError("base_url 不应包含 query 或 fragment")
    if not settings.model:
        raise ConfigError("model 不能为空")
    if not settings.size:
        raise ConfigError("size 不能为空")
    if settings.output_format not in OUTPUT_FORMATS:
        raise ConfigError("output_format 只能是 png 或 jpeg")
    if settings.background is not None and settings.background not in BACKGROUNDS:
        raise ConfigError("background 只能是 auto、transparent 或 opaque")
    if settings.response_format not in RESPONSE_FORMATS:
        raise ConfigError("response_format 只能是 b64_json 或 url")
    if not isinstance(settings.watermark, bool):
        raise ConfigError("watermark 必须是 true 或 false")
    if not (0 < settings.timeout_seconds <= 3600):
        raise ConfigError("timeout_seconds 必须是大于 0 且不超过 3600 的数字")
    if settings.output_format == "jpeg" and settings.background == "transparent":
        raise ConfigError("output_format=jpeg 不能与 background=transparent 同时使用")


def endpoint_for_base_url(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/images/generations"):
        return url
    return f"{url}/images/generations"


def _is_placeholder_key(api_key: str) -> bool:
    value = api_key.strip().lower()
    return (
        (value.startswith("<") and value.endswith(">"))
        or value.startswith(("your_", "replace_", "paste_"))
        or "replace_me" in value
    )


def require_api_key(settings: Settings) -> str:
    key = settings.api_key
    if not key:
        raise ConfigError(
            f"缺少 API Key。请设置环境变量 {ENV_API_KEY}，"
            f"或在 {settings.config_path} 中配置 api_key"
        )
    if _is_placeholder_key(key):
        raise ConfigError("API Key 仍是占位符，请替换为可用密钥")
    return key


def load_reference_images(values: Sequence[str] | None) -> str | list[str] | None:
    if not values:
        return None
    result: list[str] = []
    for raw_value in values:
        value = raw_value.strip()
        if not value:
            raise ConfigError("--image 不能为空")
        lower = value.lower()
        if lower.startswith("data:image/"):
            result.append(value)
            continue
        if lower.startswith(("http://", "https://")):
            result.append(value)
            continue
        path = Path(value).expanduser()
        if path.is_file():
            mime = MIME_BY_SUFFIX.get(path.suffix.lower())
            if not mime:
                allowed = ", ".join(sorted(MIME_BY_SUFFIX))
                raise ConfigError(f"不支持的参考图后缀 {path.suffix!r}；可用: {allowed}")
            try:
                encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            except OSError as exc:
                raise ConfigError(f"无法读取参考图 {path}: {exc}") from exc
            result.append(f"data:{mime};base64,{encoded}")
            continue
        parsed = parse.urlsplit(value)
        if parsed.scheme and not (len(parsed.scheme) == 1 and value[1:2] == ":"):
            raise ConfigError(f"不支持的参考图 URL 协议: {parsed.scheme}")
        raise ConfigError(f"参考图不存在: {value}")
    return result[0] if len(result) == 1 else result


def build_payload(
    settings: Settings,
    prompt: str,
    reference_images: str | list[str] | None = None,
) -> dict[str, Any]:
    if not prompt or not prompt.strip():
        raise ConfigError("提示词不能为空")
    payload: dict[str, Any] = {
        "model": settings.model,
        "prompt": prompt,
        "size": settings.size,
        "output_format": settings.output_format,
        "response_format": settings.response_format,
        "watermark": settings.watermark,
    }
    if settings.background is not None:
        payload["background"] = settings.background
    if reference_images:
        payload["image"] = reference_images
    return payload


def _redact(text: str, secret: str | None) -> str:
    if secret:
        return text.replace(secret, "[REDACTED]")
    return text


def _api_error_text(raw: bytes, secret: str | None = None) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    message = text
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            code = err.get("code")
            detail = err.get("message") or err.get("msg")
            if code or detail:
                message = f"{code}: {detail}".strip(": ")
        elif isinstance(err, str):
            message = err
        elif data.get("message"):
            message = str(data["message"])
    message = " ".join(message.split())
    if len(message) > 1200:
        message = message[:1200] + "..."
    return _redact(message or "服务端未返回错误详情", secret)


def post_json(endpoint: str, api_key: str, payload: dict[str, Any], timeout_seconds: float) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"ark-imagegen-skill/{VERSION}",
        },
    )
    try:
        with request.urlopen(req, timeout=timeout_seconds) as response:
            raw = response.read()
    except error.HTTPError as exc:
        raw_error = exc.read()
        raise ApiError(f"HTTP {exc.code}: {_api_error_text(raw_error, api_key)}") from exc
    except error.URLError as exc:
        raise ApiError(f"网络请求失败: {_redact(str(exc.reason), api_key)}") from exc
    except TimeoutError as exc:
        raise ApiError(f"请求超时（{timeout_seconds:g} 秒）") from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        preview = _redact(raw.decode("utf-8", errors="replace")[:500], api_key)
        raise ApiError(f"API 返回了无法解析的响应: {preview}") from exc
    if not isinstance(data, dict):
        raise ApiError("API 响应的顶层不是 JSON object")
    if data.get("error"):
        raise ApiError(_api_error_text(raw, api_key))
    return data


def normalize_format(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized in {"jpg", "jpeg"}:
        return "jpeg"
    if normalized == "png":
        return "png"
    return None


def decode_b64_image(value: Any) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise ApiError("响应中的 b64_json 为空")
    raw = value.strip()
    if raw.startswith("data:image/"):
        try:
            raw = raw.split(",", 1)[1]
        except IndexError as exc:
            raise ApiError("响应中的 data URI 缺少 base64 内容") from exc
    compact = "".join(raw.split())
    try:
        return base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ApiError("响应中的 b64_json 不是合法 Base64") from exc


def download_image(url: str, timeout_seconds: float, secret: str | None = None) -> bytes:
    parsed = parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ApiError("响应中的图片 URL 不是合法的 http(s) 地址")
    # 返回的图片地址可能位于其他域名，不向它转发 API Key。
    req = request.Request(
        url,
        method="GET",
        headers={"User-Agent": f"ark-imagegen-skill/{VERSION}"},
    )
    try:
        with request.urlopen(req, timeout=timeout_seconds) as response:
            data = response.read()
    except error.HTTPError as exc:
        raise ApiError(f"下载生成图片失败: HTTP {exc.code}") from exc
    except error.URLError as exc:
        raise ApiError(f"下载生成图片失败: {_redact(str(exc.reason), secret)}") from exc
    except TimeoutError as exc:
        raise ApiError(f"下载生成图片超时（{timeout_seconds:g} 秒）") from exc
    if not data:
        raise ApiError("下载到的图片内容为空")
    return data


def collect_image_items(response: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    data = response.get("data")
    if not isinstance(data, list) or not data:
        raise ApiError("API 响应中没有 data 图片数组")
    valid: list[dict[str, Any]] = []
    item_errors: list[str] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            item_errors.append(f"data[{index}] 不是 object")
            continue
        item_error = item.get("error")
        if item_error:
            if isinstance(item_error, dict):
                code = item_error.get("code")
                message = item_error.get("message")
                item_errors.append(f"data[{index}]: {code or 'Error'}: {message or '未知错误'}")
            else:
                item_errors.append(f"data[{index}]: {item_error}")
            continue
        if not item.get("b64_json") and not item.get("url"):
            item_errors.append(f"data[{index}]: 缺少 b64_json 或 url")
            continue
        valid.append(item)
    if not valid:
        raise ApiError("没有可保存的图片；" + "；".join(item_errors))
    return valid, item_errors


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 10000):
        candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise ConfigError(f"无法为 {path} 找到可用的不冲突文件名")


def plan_output_paths(
    items: Sequence[dict[str, Any]],
    settings: Settings,
    out_arg: str | None,
    force: bool,
    timestamp: str | None = None,
    nonce: str | None = None,
) -> list[Path]:
    formats = [normalize_format(item.get("output_format")) or settings.output_format for item in items]
    timestamp = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    nonce = nonce or uuid.uuid4().hex[:6]

    if out_arg is None:
        directory = Path.cwd() / "output" / "ark-imagegen"
        stem = f"seedream-{timestamp}-{nonce}"
        if len(items) == 1:
            names = [f"{stem}{FORMAT_SUFFIX[formats[0]]}"]
        else:
            names = [f"{stem}-{index + 1}{FORMAT_SUFFIX[fmt]}" for index, fmt in enumerate(formats)]
        return [unique_path(directory / name) for name in names]

    raw_out = str(out_arg)
    path = Path(raw_out).expanduser()
    trailing_separator = raw_out.endswith(("/", "\\"))
    is_directory = trailing_separator or (path.exists() and path.is_dir())

    if is_directory:
        stem = f"seedream-{timestamp}-{nonce}"
        names = [f"{stem}{FORMAT_SUFFIX[formats[0]]}"] if len(items) == 1 else [
            f"{stem}-{index + 1}{FORMAT_SUFFIX[fmt]}" for index, fmt in enumerate(formats)
        ]
        return [unique_path(path / name) for name in names]

    suffix = path.suffix.lower()
    if suffix and suffix not in SUFFIX_FORMAT:
        raise ConfigError(f"输出文件后缀 {suffix!r} 不受支持，请使用 .png、.jpg 或 .jpeg")
    if suffix and SUFFIX_FORMAT[suffix] != formats[0]:
        raise ConfigError(
            f"输出后缀 {suffix} 与图片格式 {formats[0]} 不一致；"
            "请调整 --output-format 或输出文件名"
        )

    parent = path.parent
    stem = path.stem if suffix else path.name
    first = path if suffix else parent / f"{stem}{FORMAT_SUFFIX[formats[0]]}"

    if len(items) == 1:
        return [first if force else unique_path(first)]

    targets: list[Path] = []
    for index, fmt in enumerate(formats):
        candidate = first if index == 0 else parent / f"{stem}-{index + 1}{FORMAT_SUFFIX[fmt]}"
        targets.append(candidate if force else unique_path(candidate))
    return targets


def write_bytes_atomic(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"无法创建输出目录 {path.parent}: {exc}") from exc
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp_path.write_bytes(data)
        os.replace(temp_path, path)
    except OSError as exc:
        raise ConfigError(f"无法写入输出文件 {path}: {exc}") from exc
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def save_generated_images(
    response: dict[str, Any],
    settings: Settings,
    out_arg: str | None,
    force: bool,
) -> tuple[list[Path], list[str]]:
    items, item_errors = collect_image_items(response)
    prepared: list[tuple[dict[str, Any], bytes]] = []
    for index, item in enumerate(items):
        try:
            b64_value = item.get("b64_json")
            if b64_value:
                data = decode_b64_image(b64_value)
            else:
                data = download_image(str(item["url"]), settings.timeout_seconds, settings.api_key)
        except ApiError as exc:
            item_errors.append(f"保存 data 中第 {index + 1} 张图片失败: {exc}")
            continue
        if not data:
            item_errors.append(f"data 中第 {index + 1} 张图片内容为空")
            continue
        prepared.append((item, data))

    if not prepared:
        raise ApiError("图片已生成但下载或解码失败；" + "；".join(item_errors))

    targets = plan_output_paths(
        [item for item, _ in prepared],
        settings,
        out_arg,
        force,
    )
    saved: list[Path] = []
    for target, (_, data) in zip(targets, prepared):
        write_bytes_atomic(target, data)
        saved.append(target)
    return saved, item_errors


def _print_effective_config(settings: Settings) -> None:
    endpoint = endpoint_for_base_url(settings.base_url)
    print(f"配置文件: {settings.config_path} ({'存在' if settings.config_exists else '不存在'})")
    print(f"Base URL: {settings.base_url}")
    print(f"Endpoint: {endpoint}")
    print(f"模型: {settings.model}")
    print(f"尺寸: {settings.size}")
    print(f"输出格式: {settings.output_format}")
    print(f"背景: {settings.background or '未指定（由模型默认）'}")
    print(f"水印: {'开启' if settings.watermark else '关闭'}")
    print(f"响应格式: {settings.response_format}")
    print(f"超时: {settings.timeout_seconds:g} 秒")
    print(f"API Key: {settings.api_key_source or '未配置'}")


def print_model_catalog() -> None:
    print("Agent Plan 可选 Seedream 生图模型：")
    for option in AGENT_PLAN_MODELS:
        aliases = "、".join(option.aliases)
        print(f"- {option.model_id}")
        print(f"  快捷选择: {aliases}")
        print(f"  说明: {option.description}")
    print()
    print("单次调用示例: --model flash、--model 5.5、--model pro 或完整模型名。")
    print(f"固定默认模型: 在 config.json 的 model 或环境变量 {ENV_MODEL} 中设置。")
    print("普通方舟带版本号的 Model ID 会原样透传，不做别名替换。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="使用用户配置的火山方舟 Seedream 模型生成或编辑图片。",
    )
    parser.add_argument("prompt", nargs="?", help="图片提示词")
    parser.add_argument("--out", help="输出文件或目录；默认写入 ./output/ark-imagegen/")
    parser.add_argument(
        "-m",
        "--model",
        help="选择模型：flash、5.5、pro、完整 Agent Plan 模型名或普通方舟 Model ID",
    )
    parser.add_argument("--base-url", help="覆盖 Base URL（Agent Plan 或普通方舟）")
    parser.add_argument("--size", help="图像尺寸，例如 1.5K、2K、1K 或 2048x2048")
    parser.add_argument("--output-format", choices=sorted(OUTPUT_FORMATS), help="png 或 jpeg")
    parser.add_argument("--background", choices=sorted(BACKGROUNDS), help="auto、transparent 或 opaque")
    parser.add_argument(
        "--watermark",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="开启或关闭 AI 生成水印（--watermark / --no-watermark）",
    )
    parser.add_argument(
        "--response-format",
        choices=sorted(RESPONSE_FORMATS),
        help="b64_json（默认）或 url；url 会在生成后立即下载",
    )
    parser.add_argument("--image", action="append", help="参考图 URL、data URI 或本地文件；可重复")
    parser.add_argument("--timeout", type=float, help="请求超时秒数")
    parser.add_argument("--config", help="JSON 配置文件路径")
    parser.add_argument("--force", action="store_true", help="允许覆盖明确指定的输出文件")
    parser.add_argument("--dry-run", action="store_true", help="只打印请求，不调用 API")
    parser.add_argument("--check-config", action="store_true", help="显示脱敏后的生效配置")
    parser.add_argument("--list-models", action="store_true", help="列出 Agent Plan 可选生图模型与快捷别名")
    parser.add_argument("--version", action="version", version=f"ark-imagegen {VERSION}")
    return parser


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.list_models:
            print_model_catalog()
            return 0

        settings = build_settings(args, env)
        if args.check_config:
            _print_effective_config(settings)
            if not settings.api_key:
                print(
                    f"API Key 未配置。请设置环境变量 {ENV_API_KEY}，"
                    f"或在 {settings.config_path} 中配置 api_key。",
                    file=sys.stderr,
                )
                return 1
            if _is_placeholder_key(settings.api_key):
                print("API Key 仍是占位符，请替换为可用密钥。", file=sys.stderr)
                return 1
            print("配置检查通过")
            return 0

        if not args.prompt or not args.prompt.strip():
            raise ConfigError("请提供图片提示词")

        reference_images = load_reference_images(args.image)
        payload = build_payload(settings, args.prompt, reference_images)

        if args.dry_run:
            _print_effective_config(settings)
            print("请求体:")
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        api_key = require_api_key(settings)
        endpoint = endpoint_for_base_url(settings.base_url)
        response = post_json(endpoint, api_key, payload, settings.timeout_seconds)
        saved, item_errors = save_generated_images(response, settings, args.out, args.force)
        for warning in item_errors:
            print(f"警告: {warning}", file=sys.stderr)
        for path in saved:
            print(f"已保存: {path.resolve()}")
        print(f"模型: {settings.model}")
        return 0
    except ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    except ApiError as exc:
        print(f"API 错误: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
