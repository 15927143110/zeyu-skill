#!/usr/bin/env python3
# coding=utf-8
"""Qwen-Image-3.0 / Qwen-Image-3.0-Pro（移动云 MoMA）图像生成命令行工具，仅依赖 Python 3 标准库。"""

import argparse
import base64
import http.client
import json
import math
import os
import re
import sys
import tempfile
import time
import traceback
import zlib
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = SKILL_ROOT / "config.json"

GENERATE_PATH = "/api/v1/services/aigc/multimodal-generation/generation"

MODELS = ("qwen/qwen-image-3.0", "qwen/qwen-image-3.0-pro")
IMAGE_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".gif": "image/gif",
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGES = 3
MAX_PROMPT_CHARS = 25000
PROMPT_TOKEN_WARN = 800
PROMPT_TOKEN_HINT = 4500
MAX_NEGATIVE_PROMPT_CHARS = 500
MAX_N = 6
MAX_SEED = 2147483647
MIN_PIXELS = 512 * 512
MAX_PIXELS = 2048 * 2048
MAX_ASPECT = 8
DEFAULT_TIMEOUT = 600.0
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
ALLOWED_DOWNLOAD_CONTENT_TYPES = ("application/octet-stream", "binary/octet-stream")
SUCCESS_CODES = {"", "0", "200", "success", "ok"}
MIN_REDACT_LENGTH = 8
OUTPUT_PRICES_CNY = {
    "qwen/qwen-image-3.0": {"1K": 0.18, "2K": 0.18},
    "qwen/qwen-image-3.0-pro": {"1K": 0.25, "2K": 0.5},
}
INPUT_IMAGE_PRICE_CNY = 0.02
TIER_PIXEL_THRESHOLD = 2_250_000
KNOWN_TOP_LEVEL = ("api_key", "model", "base_url", "output_dir", "request_timeout", "defaults")
BUILTIN_DEFAULTS = {
    "size": "auto",
    "n": 1,
    "negative_prompt": "",
    "prompt_extend": True,
    "watermark": False,
    "seed": None,
}


class QwenImageError(Exception):
    def __init__(self, error_message, **detail):
        super().__init__(error_message)
        self.message = error_message
        self.detail = detail


class JsonArgumentParser(argparse.ArgumentParser):
    """参数解析错误也走 JSON 输出，而不是 argparse 默认的 stderr + 退出码 2。"""

    def error(self, message):
        raise QwenImageError(f"参数错误：{message}")


_SECRETS = []


def redact_text(text):
    for secret in _SECRETS:
        if len(secret) >= MIN_REDACT_LENGTH:
            text = text.replace(secret, "***")
    return text


def sanitize(obj):
    """只对字符串值脱敏，保持 JSON 结构（尤其 dict 的键）不变。"""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {key: sanitize(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(item) for item in obj]
    return obj


def log(message):
    print(f"[qwen-image] {redact_text(message)}", file=sys.stderr, flush=True)


def emit(obj):
    print(json.dumps(sanitize(obj), ensure_ascii=False, indent=2), flush=True)


class SameOriginRedirectHandler(HTTPRedirectHandler):
    """只跟随同源、且不降级协议的重定向，避免把 Authorization 头转发给其它主机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlparse(req.full_url), urlparse(newurl)
        if old.netloc.lower() != new.netloc.lower():
            return None
        if old.scheme.lower() == "https" and new.scheme.lower() != "https":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = build_opener(SameOriginRedirectHandler)


class DownloadRedirectHandler(HTTPRedirectHandler):
    """下载不带鉴权头：允许跨源 http(s) 重定向，但拒绝非 http(s) 和 https 降级。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlparse(req.full_url), urlparse(newurl)
        if new.scheme.lower() not in ("http", "https"):
            return None
        if old.scheme.lower() == "https" and new.scheme.lower() != "https":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


DOWNLOAD_OPENER = build_opener(DownloadRedirectHandler)


def safe_name(value):
    """把 request_id 等外部值清洗成安全的文件名片段。"""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(value))


def load_config(path, allow_missing=False):
    config_path = Path(path).expanduser()
    if config_path.exists() and not config_path.is_file():
        raise QwenImageError(f"配置路径不是文件：{config_path}")
    if not config_path.is_file():
        if allow_missing:
            return None
        raise QwenImageError(f"找不到配置文件：{config_path}（若尚无配置，请先复制 skill 目录下的 config.example.json 为 config.json 并填写 api_key）")
    try:
        text = config_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise QwenImageError(f"配置文件不是 UTF-8 编码：{config_path}（请另存为 UTF-8 后再试）")
    except OSError as exc:
        raise QwenImageError(f"读取配置文件失败：{config_path}（{exc}）")
    try:
        config = json.loads(text)
    except json.JSONDecodeError as exc:
        raise QwenImageError(f"配置文件不是合法 JSON：{config_path}（{exc}）")
    if not isinstance(config, dict):
        raise QwenImageError(f"配置文件顶层必须是 JSON 对象：{config_path}")
    return config


def validate_model(model, label="model"):
    model = str(model).strip()
    if model not in MODELS:
        raise QwenImageError(f"{label} 必须是 {' / '.join(MODELS)} 之一，当前为 {model!r}")
    return model


def resolve_settings(config):
    config_warnings = []

    def warn_config(message):
        log(message)
        config_warnings.append(message)

    unknown_top = sorted(set(config) - set(KNOWN_TOP_LEVEL))
    if unknown_top:
        warn_config(
            f"警告：config.json 中有未识别的键：{', '.join(map(str, unknown_top))}（已忽略）；"
            f"合法键：{', '.join(KNOWN_TOP_LEVEL)}"
        )
    configured = config.get("defaults")
    if configured is None:
        configured = {}
    if not isinstance(configured, dict):
        raise QwenImageError("config.json 的 defaults 必须是 JSON 对象")
    unknown_defaults = sorted(set(configured) - set(BUILTIN_DEFAULTS))
    if unknown_defaults:
        warn_config(
            f"警告：config.json 的 defaults 中有未识别的键：{', '.join(map(str, unknown_defaults))}（已忽略）；"
            f"合法键：{', '.join(BUILTIN_DEFAULTS)}"
        )
    defaults = dict(BUILTIN_DEFAULTS)
    for key in BUILTIN_DEFAULTS:
        if key in configured and configured[key] is not None:
            defaults[key] = configured[key]

    base_url = config.get("base_url")
    if base_url is None or (isinstance(base_url, str) and not base_url.strip()):
        base_url = "https://moma.cmecloud.cn"
    if not isinstance(base_url, str):
        raise QwenImageError(f"config.json 的 base_url 必须是字符串，当前为 {base_url!r}")
    base_url = base_url.strip().rstrip("/")
    if not base_url.lower().startswith(("http://", "https://")):
        raise QwenImageError(f"config.json 的 base_url 必须以 http:// 或 https:// 开头，当前为 {base_url!r}")
    parsed_base = urlparse(base_url)
    host = (parsed_base.hostname or "").lower()
    insecure_http = parsed_base.scheme.lower() == "http" and host not in ("localhost", "127.0.0.1", "::1")
    if insecure_http:
        warn_config("警告：base_url 使用了非本机 http://，API Key 会以明文传输；仅限本地调试，建议改用 https://（确需正式提交须显式加 --allow-insecure-http）")

    output_dir = config.get("output_dir", "")
    if output_dir is None:
        output_dir = ""
    if not isinstance(output_dir, str):
        raise QwenImageError(f"config.json 的 output_dir 必须是字符串，当前为 {output_dir!r}")

    api_key = config.get("api_key", "")
    if api_key is None:
        api_key = ""
    if not isinstance(api_key, str):
        raise QwenImageError(f"config.json 的 api_key 必须是字符串，当前为 {api_key!r}")

    timeout = config.get("request_timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise QwenImageError(f"config.json 的 request_timeout 必须是大于 0 的有限数，当前为 {timeout!r}")

    model = config.get("model")
    if model is None or (isinstance(model, str) and not model.strip()):
        model = "qwen/qwen-image-3.0"
    if not isinstance(model, str):
        raise QwenImageError(f"config.json 的 model 必须是字符串，当前为 {model!r}")
    model = model.strip()
    settings = {
        "api_key": api_key.strip(),
        "model": model,
        "base_url": base_url,
        "output_dir": output_dir.strip(),
        "request_timeout": float(timeout),
        "defaults": defaults,
        "warnings": config_warnings,
        "insecure_http": insecure_http,
    }
    if settings["api_key"] and settings["api_key"] not in _SECRETS:
        _SECRETS.append(settings["api_key"])
    return settings


def pick(value, defaults, key):
    return defaults[key] if value is None else value


def require_api_key(settings):
    if not settings["api_key"]:
        raise QwenImageError(
            "config.json 里缺少 api_key：请在 skill 根目录的 config.json 中填写 MoMA API Key（MoMA 控制台 → API Key 管理）"
        )
    if len(settings["api_key"]) < MIN_REDACT_LENGTH:
        raise QwenImageError(
            f"config.json 的 api_key 过短（{len(settings['api_key'])} 字符，至少 {MIN_REDACT_LENGTH} 字符），请检查是否填错"
        )


def resolve_timeout(settings, value):
    if value is None:
        return settings["request_timeout"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise QwenImageError(f"--timeout 必须是大于 0 的有限数，当前为 {value!r}")
    return float(value)


def normalize_size(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise QwenImageError(f"size 必须是字符串（宽*高，例如 1024*1024）或留空，当前为 {value!r}")
    value = value.strip()
    if not value or value.lower() in ("auto", "自动"):
        return ""
    match = re.match(r"^(\d+)\s*[*xX×]\s*(\d+)$", value)
    if not match:
        raise QwenImageError(f"size 格式应为 宽*高（例如 1024*1024），当前为 {value!r}")
    width, height = int(match.group(1)), int(match.group(2))
    total = width * height
    if total < MIN_PIXELS or total > MAX_PIXELS:
        raise QwenImageError(
            f"size 的总像素必须在 512*512 到 2048*2048 之间，当前为 {width}*{height}（{total} 像素）"
        )
    if max(width, height) > MAX_ASPECT * min(width, height):
        raise QwenImageError(f"size 的宽高比必须在 1:8 到 8:1 之间，当前为 {width}*{height}")
    return f"{width}*{height}"


def build_parameters(args, defaults):
    size = normalize_size(pick(args.size, defaults, "size"))
    n = pick(args.n, defaults, "n")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_N:
        raise QwenImageError(f"n 必须是 1–{MAX_N} 的整数，当前为 {n!r}")
    negative_prompt = pick(args.negative_prompt, defaults, "negative_prompt")
    if negative_prompt is None:
        negative_prompt = ""
    if not isinstance(negative_prompt, str):
        raise QwenImageError(f"negative_prompt 必须是字符串，当前为 {negative_prompt!r}")
    negative_prompt = negative_prompt.strip()
    if len(negative_prompt) > MAX_NEGATIVE_PROMPT_CHARS:
        raise QwenImageError(
            f"negative_prompt 共 {len(negative_prompt)} 个字符，超过上限 {MAX_NEGATIVE_PROMPT_CHARS}"
        )
    prompt_extend = pick(args.prompt_extend, defaults, "prompt_extend")
    if not isinstance(prompt_extend, bool):
        raise QwenImageError(f"prompt_extend 必须是 true / false，当前为 {prompt_extend!r}")
    watermark = pick(args.watermark, defaults, "watermark")
    if not isinstance(watermark, bool):
        raise QwenImageError(f"watermark 必须是 true / false，当前为 {watermark!r}")
    seed = pick(args.seed, defaults, "seed")
    if seed is not None:
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= MAX_SEED:
            raise QwenImageError(f"seed 必须是 0–{MAX_SEED} 的整数或 null，当前为 {seed!r}")
    parameters = {}
    if size:
        parameters["size"] = size
    parameters["n"] = n
    if negative_prompt:
        parameters["negative_prompt"] = negative_prompt
    parameters["prompt_extend"] = prompt_extend
    parameters["watermark"] = watermark
    if seed is not None:
        parameters["seed"] = seed
    return parameters


def estimate_tokens(text):
    """粗略估算 Token：汉字、中文标点、假名、韩文按 1 Token，其余按 4 字符≈1 Token。"""
    def is_cjk(ch):
        code = ord(ch)
        return (
            0x3000 <= code <= 0x303F
            or 0x3040 <= code <= 0x30FF
            or 0x3400 <= code <= 0x4DBF
            or 0x4E00 <= code <= 0x9FFF
            or 0xAC00 <= code <= 0xD7AF
            or 0xF900 <= code <= 0xFAFF
            or 0xFF00 <= code <= 0xFFEF
            or 0x20000 <= code <= 0x2FFFF
        )

    cjk = sum(1 for ch in text if is_cjk(ch))
    other = len(text) - cjk
    return cjk + math.ceil(other / 4)


def read_prompt(args, warnings):
    if args.prompt is not None and args.prompt_file is not None:
        raise QwenImageError("--prompt 与 --prompt-file 只能二选一")
    if args.prompt_file is not None:
        path = Path(args.prompt_file).expanduser()
        if not path.is_file():
            raise QwenImageError(f"找不到提示词文件：{path}")
        try:
            raw = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raise QwenImageError(f"提示词文件不是 UTF-8 编码：{path}（请另存为 UTF-8 后再试）")
        except OSError as exc:
            raise QwenImageError(f"读取提示词文件失败：{path}（{exc}）")
        text = raw.replace("\r\n", "\n").strip()
    elif args.prompt is not None:
        text = args.prompt.strip()
    else:
        raise QwenImageError("必须提供提示词：--prompt 或 --prompt-file")
    if not text:
        raise QwenImageError("提示词为空")
    if len(text) > MAX_PROMPT_CHARS:
        raise QwenImageError(f"提示词共 {len(text)} 个字符，超过上限 {MAX_PROMPT_CHARS}")
    estimated = estimate_tokens(text)
    warning = None
    if estimated > PROMPT_TOKEN_HINT:
        warning = (
            f"提示词约 {estimated} Token（估算），已超过上游建议的 {PROMPT_TOKEN_HINT} Token；"
            "MoMA 帮助文档对 3.0 系列写 800 Token 后自动截断，建议大幅精简并前置关键要求"
        )
    elif estimated > PROMPT_TOKEN_WARN:
        warning = (
            f"提示词约 {estimated} Token（估算）；MoMA 帮助文档对 3.0 系列写 800 Token 后自动截断"
            f"（模型卡/上游文档建议 ≤{PROMPT_TOKEN_HINT} Token），建议精简并前置关键要求"
        )
    if warning:
        warnings.append(warning)
        log(warning)
    return text


_MIME_TOKEN = r"[A-Za-z0-9!#$%&'*+\-.^_`|~{}]+"
DATA_URI_MEDIA_TYPE_RE = re.compile(rf"image/{_MIME_TOKEN}", re.IGNORECASE)
DATA_URI_PARAM_RE = re.compile(
    rf"{_MIME_TOKEN}=(?:{_MIME_TOKEN}|\"(?:[^\"\\]|\\.)*\")",
    re.IGNORECASE,
)


def _partition_unquoted(text, separator):
    in_quote = False
    escaped = False
    for index, ch in enumerate(text):
        if escaped:
            escaped = False
        elif in_quote:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = False
        elif ch == '"':
            in_quote = True
        elif ch == separator:
            return text[:index], text[index + 1:]
    if in_quote or escaped:
        raise QwenImageError("data URI 的 MIME 参数引号未闭合")
    return text, None


def _split_unquoted(text, separator):
    parts = []
    rest = text
    while True:
        head, tail = _partition_unquoted(rest, separator)
        parts.append(head)
        if tail is None:
            return parts
        rest = tail


def validate_data_uri(value):
    if value[:5].lower() != "data:":
        raise QwenImageError(f"data URI 必须以 data: 开头，当前为 {value[:100]!r}")
    header_body, payload = _partition_unquoted(value[5:], ",")
    if payload is None:
        raise QwenImageError("data URI 缺少逗号或数据部分，格式应为 data:image/png;base64,...")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in header_body):
        raise QwenImageError(f"data URI 头部包含控制字符，当前为 {header_body!r}")
    parts = _split_unquoted(header_body, ";")
    media_type = parts[0]
    if not DATA_URI_MEDIA_TYPE_RE.fullmatch(media_type):
        raise QwenImageError(f"data URI 必须是 image/* 类型，当前为 {header_body!r}")
    params = parts[1:]
    if not params or params[-1].lower() != "base64":
        raise QwenImageError("data URI 仅支持 base64 编码，格式应为 data:image/png;base64,...")
    for raw_param in params[:-1]:
        if not DATA_URI_PARAM_RE.fullmatch(raw_param):
            raise QwenImageError(f"data URI 的 MIME 参数不合法：{raw_param!r}")
    compact = "".join(payload.split())
    if not compact:
        raise QwenImageError("data URI 的 base64 数据为空")
    try:
        base64.b64decode(compact, validate=True)
    except ValueError:
        raise QwenImageError("data URI 的 base64 数据不合法")
    normalized_header = ";".join([media_type.lower(), *params[:-1], "base64"])
    return f"data:{normalized_header},{compact}"


def image_to_data_uri(value):
    value = value.strip()
    if not value:
        raise QwenImageError("图片路径为空")
    lower = value.lower()
    if lower.startswith("data:"):
        return validate_data_uri(value)
    if lower.startswith(("http://", "https://")):
        return value
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        raise QwenImageError(f"图片只支持本地路径、http(s) URL 或 data: URI：{value}")
    path = Path(value).expanduser()
    if not path.is_file():
        raise QwenImageError(f"找不到图片文件：{path}")
    mime = IMAGE_MIME.get(path.suffix.lower())
    if not mime:
        raise QwenImageError(
            f"不支持的图片格式 {path.suffix!r}：{path}（支持 JPG/JPEG/PNG/BMP/TIFF/WEBP/GIF）"
        )
    try:
        size = path.stat().st_size
        if size == 0:
            raise QwenImageError(f"图片文件为空：{path}")
        if size > MAX_IMAGE_BYTES:
            raise QwenImageError(f"图片超过 10 MB：{path}（{size} 字节）")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as exc:
        raise QwenImageError(f"读取图片失败：{path}（{exc}）")
    return f"data:{mime};base64,{encoded}"


def build_payload(model, args, defaults, warnings):
    images = args.image or []
    if len(images) > MAX_IMAGES:
        raise QwenImageError(f"参考图片最多 {MAX_IMAGES} 张，当前 {len(images)} 张")
    prompt = read_prompt(args, warnings)
    content = [{"image": image_to_data_uri(item)} for item in images]
    content.append({"text": prompt})
    parameters = build_parameters(args, defaults)
    return {
        "model": model,
        "input": {"messages": [{"role": "user", "content": content}]},
        "parameters": parameters,
    }


def mask_body_for_display(payload):
    shown = json.loads(json.dumps(payload))
    for message in shown.get("input", {}).get("messages", []):
        for item in message.get("content", []):
            url = item.get("image")
            if isinstance(url, str) and url.lower().startswith("data:"):
                header, payload_text = url.rsplit(",", 1)
                item["image"] = f"{header},<base64 {len(payload_text)} 字符已省略>"
    return shown


def create_headers(settings, mask_key=False):
    if mask_key:
        auth = "Bearer <API_KEY 已隐藏>" if settings["api_key"] else "Bearer <未配置 api_key>"
    else:
        auth = f"Bearer {settings['api_key']}"
    return {
        "Authorization": auth,
        "Content-Type": "application/json",
    }


def http_json(url, headers, payload, timeout):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=data, headers=headers, method="POST")
    try:
        with OPENER.open(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        detail = {"http_status": exc.code, "response_body": raw[:2000]}
        message = raw.strip() or f"HTTP {exc.code}"
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            code = parsed.get("code")
            msg = parsed.get("message")
            if code:
                detail["code"] = code
            if msg:
                detail["message"] = msg
            if parsed.get("request_id"):
                detail["request_id"] = parsed.get("request_id")
            if code and msg:
                message = f"{code}：{msg}"
            elif msg:
                message = str(msg)
        raise QwenImageError(f"HTTP {exc.code}：{message[:500]}", **detail)
    except (URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
        raise QwenImageError(f"请求失败：{exc}")
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        raise QwenImageError(f"响应不是合法 JSON：{raw[:500]}", response_body=raw[:2000])
    if not isinstance(result, dict):
        raise QwenImageError(f"响应不是 JSON 对象：{raw[:500]}", response_body=raw[:2000])
    return result


def extract_image_urls(result):
    output = result.get("output")
    if not isinstance(output, dict):
        return []
    choices = output.get("choices")
    if not isinstance(choices, list):
        return []
    urls = []
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if isinstance(item, dict) and item.get("image"):
                urls.append(str(item["image"]))
    return urls


def _tier_from_usage(usage):
    if not isinstance(usage, dict):
        return None, None
    image_type = str(usage.get("output_image_type") or "").lower()
    if "2k" in image_type:
        return "2K", "usage.output_image_type"
    if "1k" in image_type:
        return "1K", "usage.output_image_type"
    width = usage.get("output_width") or usage.get("width")
    height = usage.get("output_height") or usage.get("height")
    if (
        isinstance(width, (int, float))
        and isinstance(height, (int, float))
        and not isinstance(width, bool)
        and not isinstance(height, bool)
        and width > 0
        and height > 0
    ):
        tier = "1K" if width * height <= TIER_PIXEL_THRESHOLD else "2K"
        return tier, f"usage 输出 {int(width)}x{int(height)}"
    return None, None


def build_cost_estimate(model, parameters, input_image_count=0, usage=None, actual_output_count=None):
    prices = OUTPUT_PRICES_CNY.get(model)
    if not prices:
        return None
    requested_n = parameters.get("n", 1)
    if isinstance(actual_output_count, int) and not isinstance(actual_output_count, bool) and actual_output_count >= 0:
        output_count = actual_output_count
    else:
        output_count = requested_n if isinstance(requested_n, int) else 1
    input_count = input_image_count
    if isinstance(usage, dict):
        usage_input = usage.get("input_image_count")
        if isinstance(usage_input, int) and not isinstance(usage_input, bool) and usage_input >= 0:
            input_count = usage_input
    tier, source = _tier_from_usage(usage)
    is_upper_bound = False
    if tier is None:
        size = parameters.get("size")
        if isinstance(size, str) and "*" in size:
            try:
                width_s, height_s = size.split("*", 1)
                width, height = int(width_s), int(height_s)
            except ValueError:
                width = height = 0
            if width > 0 and height > 0:
                tier = "1K" if width * height <= TIER_PIXEL_THRESHOLD else "2K"
                source = f"请求 size={size}"
        if tier is None:
            tier = "2K"
            is_upper_bound = True
            source = "size=auto，按 2K 档上限估算，实际以 usage.output_image_type 或输出宽高为准"
    unit = prices[tier]
    cny = round(output_count * unit + input_count * INPUT_IMAGE_PRICE_CNY, 2)
    return {
        "currency": "CNY",
        "cny": cny,
        "tier": tier,
        "output_unit_price": unit,
        "output_count": output_count,
        "input_image_count": input_count,
        "input_unit_price": INPUT_IMAGE_PRICE_CNY,
        "is_upper_bound": is_upper_bound,
        "basis": f"{source}；输出 {output_count} 张，输入图 {input_count} 张",
    }


def parse_response(result):
    code = result.get("code")
    if code is not None and str(code).strip().lower() not in SUCCESS_CODES:
        message = result.get("message") or ""
        detail = {"code": code, "message": message, "response": result}
        if result.get("request_id"):
            detail["request_id"] = result.get("request_id")
        raise QwenImageError(f"接口返回错误 {code}：{message}", **detail)
    urls = extract_image_urls(result)
    request_id = result.get("request_id")
    if not urls:
        detail = {"response": result}
        if request_id:
            detail["request_id"] = request_id
        raise QwenImageError("接口响应里没有图片（output.choices[].message.content[].image）", **detail)
    return urls, str(request_id or ""), result.get("usage")


def cleanup_temp(path):
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def validate_png(path):
    with Path(path).open("rb") as handle:
        data = handle.read()
    if not data.startswith(PNG_SIGNATURE):
        raise QwenImageError("下载内容不是 PNG（文件头不匹配）")
    pos = 8
    seen_ihdr = False
    seen_iend = False
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if crc_end > len(data):
            raise QwenImageError("下载的 PNG 不完整")
        chunk = data[data_start:data_end]
        crc = int.from_bytes(data[data_end:crc_end], "big")
        if (zlib.crc32(ctype + chunk) & 0xFFFFFFFF) != crc:
            raise QwenImageError("下载的 PNG 校验失败（CRC 不匹配）")
        if ctype == b"IHDR":
            seen_ihdr = True
        if ctype == b"IEND":
            seen_iend = True
            break
        pos = crc_end
    if not seen_ihdr or not seen_iend:
        raise QwenImageError("下载内容不是完整的 PNG")


def download_file(url, destination):
    destination = Path(destination)
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise QwenImageError(f"下载链接必须是 http(s) URL：{url}")
    if destination.exists():
        log(f"将覆盖已存在的文件：{destination}")
    log(f"下载：{url} -> {destination}")
    temp_path = None
    content_length = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".part", dir=str(destination.parent))
        os.close(fd)
        temp_path = Path(temp_name)
        with DOWNLOAD_OPENER.open(Request(url, method="GET"), timeout=120) as response, temp_path.open("wb") as handle:
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if content_type and not (
                content_type.startswith("image/") or content_type in ALLOWED_DOWNLOAD_CONTENT_TYPES
            ):
                raise QwenImageError(f"下载链接返回的不是图片（Content-Type: {content_type}）")
            content_length = (response.headers.get("Content-Length") or "").strip()
            size = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise QwenImageError(f"下载文件超过上限 {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB")
                handle.write(chunk)
        if size == 0:
            raise QwenImageError("下载到的文件为空")
        if content_length and content_length.isdigit() and int(content_length) != size:
            raise QwenImageError(f"下载不完整：Content-Length 为 {content_length} 字节，实际收到 {size} 字节")
        validate_png(temp_path)
        temp_path.replace(destination)
        temp_path = None
    except QwenImageError:
        cleanup_temp(temp_path)
        raise
    except HTTPError as exc:
        cleanup_temp(temp_path)
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        message = raw.strip()[:300] or str(exc.reason)
        raise QwenImageError(f"下载失败：HTTP {exc.code}：{message}")
    except Exception as exc:
        cleanup_temp(temp_path)
        raise QwenImageError(f"下载失败：{exc}")
    return destination


def default_output_dir(settings):
    if settings["output_dir"]:
        return Path(settings["output_dir"]).expanduser().resolve()
    return Path.cwd().resolve()


def base_name(request_id):
    rid = safe_name(request_id).strip("_")[:64]
    if not rid:
        rid = time.strftime("%Y%m%d-%H%M%S")
    return f"qwen-image-{rid}"


def input_paths(args):
    items = [args.config]
    if args.prompt_file:
        items.append(args.prompt_file)
    for value in args.image or []:
        if value and not value.lower().startswith(("http://", "https://", "data:")):
            items.append(value)
    paths = {}
    for item in items:
        if not item:
            continue
        paths.setdefault(Path(item).expanduser().resolve(), item)
    return paths


def ensure_directory_possible(path, create=False):
    """提交前检查输出目录：父链不能是文件；create=True 时创建并探测可写性。"""
    path = Path(path).expanduser()
    if path.exists():
        if not path.is_dir():
            raise QwenImageError(f"输出目录不是目录（是文件）：{path}")
    else:
        ancestor = path.parent
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if ancestor.exists() and not ancestor.is_dir():
            raise QwenImageError(f"输出路径的父目录不是目录：{ancestor}")
    if not create:
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise QwenImageError(f"无法创建输出目录：{path}（{exc}）")
    probe = None
    try:
        fd, probe = tempfile.mkstemp(prefix=".qwen-image-write-test-", dir=str(path))
        os.close(fd)
    except OSError as exc:
        raise QwenImageError(f"输出目录不可写：{path}（{exc}）")
    finally:
        if probe:
            try:
                os.unlink(probe)
            except OSError:
                pass


def ensure_file_output_possible(path, create=False):
    path = Path(path).expanduser()
    if path.exists() and path.is_dir():
        raise QwenImageError(f"输出路径是目录：{path}")
    ensure_directory_possible(path.parent, create=create)


def check_output_conflict(output_paths, args):
    inputs = input_paths(args)
    for output in output_paths:
        out = Path(output).expanduser().resolve()
        if out in inputs:
            raise QwenImageError(f"输出路径不能指向输入文件：{inputs[out]}")


def prevalidate_output(args, parameters, settings, dry_run=False):
    create = not dry_run
    n = parameters["n"]
    output_arg = args.output
    if not output_arg:
        ensure_directory_possible(default_output_dir(settings), create=create)
        return
    p = Path(output_arg).expanduser()
    is_dir = p.exists() and p.is_dir()
    trailing = str(output_arg).endswith(("/", "\\"))
    if n == 1:
        if is_dir or trailing:
            ensure_directory_possible(p, create=create)
            inputs = input_paths(args)
            if p.resolve() in inputs:
                raise QwenImageError(f"输出路径不能指向输入文件：{inputs[p.resolve()]}")
            return
        if p.suffix.lower() not in ("", ".png"):
            raise QwenImageError(f"输出图片固定为 PNG，--output 请使用 .png 结尾或目录：{p}")
        file_path = p if p.suffix.lower() == ".png" else p.with_name(p.name + ".png")
        check_output_conflict([file_path], args)
        ensure_file_output_possible(file_path, create=create)
    else:
        if is_dir:
            ensure_directory_possible(p, create=create)
        elif trailing:
            ensure_directory_possible(p, create=create)
        elif p.suffix or "." in p.name:
            raise QwenImageError(
                f"生成多张图片（n={n}）时 --output 必须是目录，不能是文件：{p}（新目录若含点号请以 / 结尾）"
            )
        elif p.exists():
            raise QwenImageError(f"--output 不是目录：{p}")
        else:
            ensure_directory_possible(p, create=create)
        if p.resolve() in input_paths(args):
            raise QwenImageError(f"输出路径不能指向输入文件：{p}")


def resolve_output_paths(args, output_dir, request_id, actual_count, requested_n):
    base = base_name(request_id)
    multi = actual_count > 1 or requested_n > 1
    if not multi:
        if args.output:
            p = Path(args.output).expanduser()
            trailing = str(args.output).endswith(("/", "\\"))
            if (p.exists() and p.is_dir()) or trailing:
                return [(p / f"{base}.png").resolve()]
            if p.suffix == "":
                p = p.with_name(p.name + ".png")
            return [p.resolve()]
        return [(output_dir / f"{base}.png").resolve()]
    if args.output:
        p = Path(args.output).expanduser()
        if p.exists() and p.is_dir():
            out_dir = p
        elif p.suffix.lower() == ".png":
            # 仅当 n==1 但接口异常返回多张时可达；requested_n>1 已在预校验拒绝
            out_dir, stem = p.parent, p.stem
            return [(out_dir / f"{stem}-{i}.png").resolve() for i in range(1, actual_count + 1)]
        else:
            out_dir = p
    else:
        out_dir = output_dir
    return [(out_dir / f"{base}-{i}.png").resolve() for i in range(1, actual_count + 1)]


def finish_success(result, model, args, payload, settings, warnings):
    urls, request_id, usage = parse_response(result)
    requested_n = payload["parameters"]["n"]
    actual_n = len(urls)
    output_dir = default_output_dir(settings)
    output_paths = resolve_output_paths(args, output_dir, request_id, actual_n, requested_n)
    cost_estimate = build_cost_estimate(
        model,
        payload["parameters"],
        len(args.image or []),
        usage=usage,
        actual_output_count=actual_n,
    )
    status = "SUCCEEDED"
    if actual_n < requested_n:
        status = "PARTIAL"
        warning = f"接口实际返回 {actual_n} 张，少于请求的 n={requested_n} 张；已保存实际返回图片，费用/用量以 usage 和账单为准"
        warnings.append(warning)
        log(warning)
    elif actual_n > requested_n:
        warning = f"接口实际返回 {actual_n} 张，多于请求的 n={requested_n} 张；费用/用量以 usage 和账单为准"
        warnings.append(warning)
        log(warning)
    saved = []
    try:
        check_output_conflict(output_paths, args)
        for path in output_paths:
            ensure_file_output_possible(path)
        for url, path in zip(urls, output_paths):
            saved.append(str(download_file(url, path)))
    except QwenImageError as exc:
        detail = dict(exc.detail)
        detail.update({
            "request_id": request_id,
            "image_urls": urls,
            "output_paths": [str(path) for path in output_paths],
            "saved_paths": saved,
            "cost_estimate": cost_estimate,
            "warnings": list(warnings),
        })
        raise QwenImageError(exc.message, **detail)
    summary = {
        "ok": True,
        "status": status,
        "model": model,
        "request_id": request_id,
        "image_count": actual_n,
        "requested_count": requested_n,
        "actual_count": actual_n,
        "output_paths": saved,
        "image_urls": urls,
        "usage": usage,
        "cost_estimate": cost_estimate,
        "parameters": payload["parameters"],
        "input_images": len(args.image or []),
        "warnings": warnings,
    }
    emit(summary)
    for path in saved:
        log(f"图片已保存：{path}")
    return 0


def recover_downloads(args):
    path = Path(args.from_result).expanduser()
    if not path.is_file():
        raise QwenImageError(f"找不到结果文件：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise QwenImageError(f"结果文件不是 UTF-8 编码：{path}")
    except json.JSONDecodeError as exc:
        raise QwenImageError(f"结果文件不是合法 JSON：{path}（{exc}）")
    except OSError as exc:
        raise QwenImageError(f"读取结果文件失败：{path}（{exc}）")
    if not isinstance(data, dict):
        raise QwenImageError(f"结果文件顶层必须是 JSON 对象：{path}")
    urls = data.get("image_urls")
    if not isinstance(urls, list) or not urls or not all(isinstance(item, str) and item.strip() for item in urls):
        raise QwenImageError("结果文件缺少有效的 image_urls，无法重新下载")
    raw_paths = data.get("output_paths")
    if (
        not isinstance(raw_paths, list)
        or len(raw_paths) != len(urls)
        or not all(isinstance(item, str) and item.strip() for item in raw_paths)
    ):
        raise QwenImageError("结果文件缺少与 image_urls 数量一致的 output_paths，请使用本脚本新版输出的结果 JSON")
    destinations = [Path(item).expanduser().resolve() for item in raw_paths]
    for destination in destinations:
        if destination.suffix.lower() != ".png":
            raise QwenImageError(f"结果文件中的输出路径不是 .png：{destination}")
        if destination.exists() and destination.is_dir():
            raise QwenImageError(f"结果文件中的输出路径是目录：{destination}")
    saved = []
    try:
        for url, destination in zip(urls, destinations):
            ensure_file_output_possible(destination)
            saved.append(str(download_file(url, destination)))
    except QwenImageError as exc:
        detail = dict(exc.detail)
        detail.update({
            "request_id": str(data.get("request_id") or ""),
            "image_urls": urls,
            "output_paths": [str(item) for item in destinations],
            "saved_paths": saved,
        })
        if isinstance(data.get("cost_estimate"), dict):
            detail["cost_estimate"] = data["cost_estimate"]
        raise QwenImageError(exc.message, **detail)
    summary = {
        "ok": True,
        "status": "DOWNLOADED",
        "request_id": str(data.get("request_id") or ""),
        "image_count": len(urls),
        "output_paths": saved,
        "image_urls": urls,
        "saved_paths": saved,
    }
    if isinstance(data.get("cost_estimate"), dict):
        summary["cost_estimate"] = data["cost_estimate"]
    if isinstance(data.get("warnings"), list):
        summary["warnings"] = data["warnings"]
    emit(summary)
    for item in saved:
        log(f"图片已保存：{item}")
    return 0


def run(args):
    if args.from_result is not None:
        conflicts = []
        for flag, present in (
            ("--prompt", args.prompt is not None),
            ("--prompt-file", args.prompt_file is not None),
            ("--image", bool(args.image)),
            ("--dry-run", args.dry_run),
            ("--allow-insecure-http", args.allow_insecure_http),
            ("--output", args.output is not None),
            ("--model", args.model is not None),
            ("--size", args.size is not None),
            ("--n", args.n is not None),
            ("--negative-prompt", args.negative_prompt is not None),
            ("--prompt-extend / --no-prompt-extend", args.prompt_extend is not None),
            ("--watermark / --no-watermark", args.watermark is not None),
            ("--seed", args.seed is not None),
            ("--timeout", args.timeout is not None),
        ):
            if present:
                conflicts.append(flag)
        if conflicts:
            raise QwenImageError(
                "--from-result 只用于重新下载已有图片，不能与这些参数同时使用：" + "、".join(conflicts)
            )
        return recover_downloads(args)
    config = load_config(args.config, allow_missing=args.dry_run)
    missing_config = config is None
    settings = resolve_settings(config or {})
    model = validate_model(args.model if args.model is not None else settings["model"])
    timeout = resolve_timeout(settings, args.timeout)
    if not args.dry_run and settings.get("insecure_http") and not args.allow_insecure_http:
        raise QwenImageError(
            "config.json 的 base_url 使用了非本机 http://，API Key 会以明文传输；"
            "如确需调试请显式加 --allow-insecure-http（不推荐）"
        )
    if not args.dry_run:
        require_api_key(settings)
    warnings = list(settings.get("warnings", []))
    if missing_config:
        warning = (
            f"未找到配置文件：{Path(args.config).expanduser()}（--dry-run 使用内置默认参数预览；"
            "正式提交前请先复制 skill 目录下的 config.example.json 为 config.json 并填写 api_key）"
        )
        log(warning)
        warnings.insert(0, warning)
    payload = build_payload(model, args, settings["defaults"], warnings)
    prevalidate_output(args, payload["parameters"], settings, dry_run=args.dry_run)

    if args.dry_run:
        emit({
            "ok": True,
            "dry_run": True,
            "request": {
                "method": "POST",
                "url": settings["base_url"] + GENERATE_PATH,
                "headers": create_headers(settings, mask_key=True),
                "body": mask_body_for_display(payload),
            },
            "cost_estimate": build_cost_estimate(model, payload["parameters"], len(args.image or [])),
            "warnings": warnings,
        })
        return 0

    url = settings["base_url"] + GENERATE_PATH
    log(f"提交请求：{url} model={model} size={payload['parameters'].get('size', 'auto')} n={payload['parameters']['n']}")
    result = http_json(url, create_headers(settings), payload, timeout)
    request_id = result.get("request_id") or ""
    if request_id:
        log(f"request_id={request_id}")
    return finish_success(result, model, args, payload, settings, warnings)


def build_parser():
    parser = JsonArgumentParser(
        prog="qwen_image.py",
        description="Qwen-Image-3.0 / Qwen-Image-3.0-Pro（移动云 MoMA）图像生成与编辑工具",
    )
    parser.add_argument("--prompt", help="提示词（与 --prompt-file 二选一）")
    parser.add_argument("--prompt-file", help="提示词 Markdown 文件路径（UTF-8）")
    parser.add_argument("--image", action="append", default=[], help="参考/待编辑图片（可重复，最多 3 张）：本地路径、http(s) URL 或 base64 data URI（data:image/...;base64,...）")
    parser.add_argument("--size", help="输出尺寸 宽*高，例如 1024x1024（shell 中建议用 x 或给 * 加引号）；传 auto 由模型自动选择")
    parser.add_argument("--n", type=int, help="生成张数 1–6（默认 1）")
    parser.add_argument("--negative-prompt", help="反向提示词（≤500 字符）")
    parser.add_argument("--prompt-extend", dest="prompt_extend", action="store_true", default=None, help="开启提示词智能改写（默认开）")
    parser.add_argument("--no-prompt-extend", dest="prompt_extend", action="store_false", help="关闭提示词智能改写")
    parser.add_argument("--watermark", dest="watermark", action="store_true", default=None, help="添加可见水印（默认关，样式以平台为准）")
    parser.add_argument("--no-watermark", dest="watermark", action="store_false", help="不添加水印")
    parser.add_argument("--seed", type=int, help="随机数种子 0–2147483647")
    parser.add_argument("--model", help="qwen/qwen-image-3.0 或 qwen/qwen-image-3.0-pro（默认取 config.json）")
    parser.add_argument("--output", help="单张：.png 文件、无后缀文件名或目录；多张：必须是目录（已存在、以 / 或 \\ 结尾，或无后缀且不含点号的新路径自动创建），任何文件路径（包括 .png）都会报错；默认 <output_dir>/qwen-image-<request_id>.png")
    parser.add_argument("--timeout", type=float, help="生成请求超时秒数（默认取 config.json；图片下载固定 120 秒）")
    parser.add_argument("--dry-run", action="store_true", help="只打印将发送的请求体与费用估算，不提交")
    parser.add_argument("--allow-insecure-http", action="store_true", help="允许向非本机 http:// 地址提交（会明文传输 API Key，仅本地调试）")
    parser.add_argument("--from-result", dest="from_result", help="从先前生成成功/下载失败的结果 JSON 按 output_paths 重新下载 image_urls；不调用生成接口、不收费")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="配置文件路径（默认 skill 目录的 config.json；--from-result 不读取配置）")
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        return run(args)
    except QwenImageError as exc:
        payload = {"ok": False, "error": exc.message}
        payload.update(exc.detail)
        emit(payload)
        return 1
    except Exception as exc:  # 兜底：保证 stdout 始终是单个 JSON 对象
        print(redact_text(traceback.format_exc()), file=sys.stderr, flush=True)
        emit({"ok": False, "error": f"内部错误：{exc}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
