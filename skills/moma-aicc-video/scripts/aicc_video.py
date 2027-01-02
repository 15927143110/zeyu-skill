#!/usr/bin/env python3
# coding=utf-8
"""AICC-Doubao-Seedance（移动云 MoMA）视频生成命令行工具。

非加密 REST 模式仅依赖 Python 3 标准库；加密调用模式（video_encrypt=true）使用官方 maas_seedance SDK。
"""

import argparse
import base64
import contextlib
import http.client
import json
import math
import os
import re
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = SKILL_ROOT / "config.json"

TASKS_PATH = "/api/v3/contents/generations/tasks"

MODELS = ("doubao-seedance-2.5", "doubao-seedance-2.5-flash", "doubao-seedance-2.0")
RESOLUTIONS = ("480p", "720p", "1080p", "4k")
RATIOS = ("adaptive", "16:9", "4:3", "1:1", "3:4", "9:16", "21:9")
OUTPUT_FORMATS = ("mp4", "mov")
TASK_TYPES = ("auto", "reference", "edit", "extend")

CAPS = {
    "doubao-seedance-2.5": {
        "resolutions": ("480p", "720p", "1080p", "4k"),
        "min_duration": 4,
        "max_duration": 30,
        "max_ref_images": 30,
        "max_ref_videos": 10,
        "max_ref_audios": 10,
        "audio_only": True,
        "task_types": TASK_TYPES,
        "output_formats": ("mp4", "mov"),
        "draft": True,
    },
    "doubao-seedance-2.5-flash": {
        "resolutions": ("480p", "720p"),
        "min_duration": 4,
        "max_duration": 30,
        "max_ref_images": 10,
        "max_ref_videos": 5,
        "max_ref_audios": 5,
        "audio_only": True,
        "task_types": TASK_TYPES,
        "output_formats": ("mp4", "mov"),
        "draft": False,
    },
    "doubao-seedance-2.0": {
        "resolutions": ("480p", "720p", "1080p"),
        "min_duration": 4,
        "max_duration": 15,
        "max_ref_images": 9,
        "max_ref_videos": 3,
        "max_ref_audios": 3,
        "audio_only": False,
        "task_types": (),
        "output_formats": ("mp4",),
        "draft": False,
    },
}

# 元 / 百万 tokens，取自模型广场（按分辨率、是否含视频输入分档）
PRICES = {
    "doubao-seedance-2.5": {
        "480p": (140, 84),
        "720p": (140, 84),
        "1080p": (154, 92),
        "4k": (62, 38),
    },
    "doubao-seedance-2.5-flash": {
        "480p": (92, 56),
        "720p": (92, 56),
    },
    "doubao-seedance-2.0": {
        "480p": (92, 56),
        "720p": (92, 56),
        "1080p": (102, 62),
    },
}
STANDARD_SIZE = {  # 16:9 基准像素
    "480p": (854, 480),
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "4k": (3840, 2160),
}
EST_FPS = 24

IMAGE_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".gif": "image/gif",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
AUDIO_MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
}
MAX_IMAGE_BYTES = 30 * 1024 * 1024
MAX_AUDIO_BYTES = 15 * 1024 * 1024
MAX_REQUEST_BYTES = 64 * 1024 * 1024
ALLOWED_DOWNLOAD_TYPES = ("application/octet-stream", "binary/octet-stream", "application/mp4", "application/quicktime")
MAX_CONSECUTIVE_QUERY_ERRORS = 3
PROMPT_CJK_HINT = 500
PROMPT_WORDS_HINT = 1000
SPEECH_CJK_CHARS_PER_SECOND = 4.0
SPEECH_ENG_WORDS_PER_SECOND = 2.5
DIALOGUE_QUOTE_RE = re.compile(r"[：:]\s*[“\"「『]([^”\"」』]+)[”\"」』]")
DIALOGUE_CUE_RE = re.compile(r"旁白|台词|对话|配音|人声|[说喊道][：:]")
NON_SPEECH_LABEL_RE = re.compile(
    r"字幕|标题|标语|招牌|标牌|横幅|文字|文案|写着|"
    r"(?<![A-Za-z])(?:text|title|subtitle|caption|slogan)(?![A-Za-z])|"
    r"风格|关键词|主题|构图|光线|色彩|音效|环境声|配乐|音乐|BGM|镜头|场景|主体|美学|"
    r"全局控制|提示词|参考素材|概要|分镜|时间轴|说明|备注|参数|标签",
    re.IGNORECASE,
)
TIME_SECONDS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*秒")
SECONDS_RANGE_RE = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:(秒|[sS](?![A-Za-z]))\s*)?"
    r"(?:–|-|—|~|～|至|到)\s*"
    r"(\d+(?:\.\d+)?)\s*(?:(秒|[sS](?![A-Za-z])))?(?![\d.])"
)
CLOCK_RANGE_RE = re.compile(r"(\d{1,2})[:：](\d{2})(?:\.(\d))?\s*(?:–|-|—|~|～|至|到)\s*(\d{1,2})[:：](\d{2})(?:\.(\d))?")
SHOT_RE = re.compile(r"镜头\s*[0-9一二三四五六七八九十]+")
REF_TOKEN_RE = re.compile(r"@(图像|图片|图|视频|音频)\s*(\d+)")
DEFAULT_TIMEOUT = 300.0
DOWNLOAD_TIMEOUT = 300

DEFAULT_PUBLIC_KEY_PATH = SKILL_ROOT / "keys" / "seedance_pub.pem"
DEFAULT_PRIVATE_KEY_PATH = SKILL_ROOT / "keys" / "seedance_priv.pem"
ENCRYPT_ALGORITHM = "RSA_OAEP_4096_AES_256"

KNOWN_TOP_LEVEL = (
    "api_key",
    "model",
    "base_url",
    "output_dir",
    "request_timeout",
    "video_encrypt",
    "public_key_path",
    "private_key_path",
    "defaults",
)
BUILTIN_DEFAULTS = {
    "resolution": "720p",
    "ratio": "adaptive",
    "duration": 5,
    "generate_audio": True,
    "watermark": False,
    "return_last_frame": False,
    "output_format": "mp4",
    "draft": False,
    "task_type": "auto",
    "priority": 0,
    "web_search": False,
    "input_video_seconds": 0,
}
DEFAULT_MODEL = "doubao-seedance-2.5-flash"
DEFAULT_BASE_URL = "https://zhenze-huhehaote.cmecloud.cn"


class AiccVideoError(Exception):
    def __init__(self, message, **detail):
        super().__init__(message)
        self.message = message
        self.detail = detail


class JsonArgumentParser(argparse.ArgumentParser):
    """参数解析错误也走 JSON 输出，而不是 argparse 默认的 stderr + 退出码 2。"""

    def error(self, message):
        raise AiccVideoError(f"参数错误：{message}")


_SECRETS = []


def redact_text(text):
    for secret in _SECRETS:
        if secret and len(secret) >= 8:
            text = text.replace(secret, "***")
    return text


def sanitize(obj):
    """只对字符串值脱敏，保持 JSON 结构不变。"""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {key: sanitize(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(item) for item in obj]
    return obj


def log(message):
    print(f"[aicc-video] {redact_text(message)}", file=sys.stderr, flush=True)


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
    """把 task_id 等外部值清洗成安全的文件名片段。"""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(value))


def load_config(path):
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise AiccVideoError(f"找不到配置文件：{config_path}（若尚无配置，请先复制 skill 目录下的 config.example.json 为 config.json 并填写 api_key）")
    try:
        text = config_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise AiccVideoError(f"配置文件不是 UTF-8 编码：{config_path}（请另存为 UTF-8 后再试）")
    except OSError as exc:
        raise AiccVideoError(f"读取配置文件失败：{config_path}（{exc}）")
    try:
        config = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AiccVideoError(f"配置文件不是合法 JSON：{config_path}（{exc}）")
    if not isinstance(config, dict):
        raise AiccVideoError(f"配置文件顶层必须是 JSON 对象：{config_path}")
    return config


def validate_model(model, label="model"):
    model = str(model).strip()
    if model not in MODELS:
        raise AiccVideoError(
            f"{label} 必须是 {' / '.join(MODELS)} 之一，当前为 {model!r}（模型广场对应 AICC-doubao-seedance-2.5、"
            "AICC-doubao-seedance-2.5-flash、AICC-doubao-seedance-2.0）"
        )
    return model


def resolve_settings(config):
    unknown_top = sorted(set(config) - set(KNOWN_TOP_LEVEL))
    if unknown_top:
        log(
            f"警告：config.json 中有未识别的键：{', '.join(map(str, unknown_top))}（已忽略）；"
            f"合法键：{', '.join(KNOWN_TOP_LEVEL)}"
        )
    configured = config.get("defaults")
    if configured is None:
        configured = {}
    if not isinstance(configured, dict):
        raise AiccVideoError("config.json 的 defaults 必须是 JSON 对象")
    unknown_defaults = sorted(set(configured) - set(BUILTIN_DEFAULTS))
    if unknown_defaults:
        log(
            f"警告：config.json 的 defaults 中有未识别的键：{', '.join(map(str, unknown_defaults))}（已忽略）；"
            f"合法键：{', '.join(BUILTIN_DEFAULTS)}"
        )
    defaults = dict(BUILTIN_DEFAULTS)
    for key in BUILTIN_DEFAULTS:
        if key in configured:
            defaults[key] = configured[key]

    base_url = config.get("base_url")
    if base_url is None or (isinstance(base_url, str) and not base_url.strip()):
        base_url = DEFAULT_BASE_URL
    if not isinstance(base_url, str):
        raise AiccVideoError(f"config.json 的 base_url 必须是字符串，当前为 {base_url!r}")
    base_url = base_url.strip().rstrip("/")
    if not base_url.lower().startswith(("http://", "https://")):
        raise AiccVideoError(f"config.json 的 base_url 必须以 http:// 或 https:// 开头，当前为 {base_url!r}")
    if base_url.lower().endswith("/api/v3"):
        base_url = base_url[: -len("/api/v3")].rstrip("/")
        log("提示：config.json 的 base_url 已包含 /api/v3，脚本会自动拼接 /api/v3/...，已去掉该后缀")
    parsed = urlparse(base_url)
    if parsed.scheme.lower() == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        log("警告：base_url 使用 http://，API Key 会明文传输；仅本机调试时使用")

    output_dir = config.get("output_dir", "")
    if output_dir is None:
        output_dir = ""
    if not isinstance(output_dir, str):
        raise AiccVideoError(f"config.json 的 output_dir 必须是字符串，当前为 {output_dir!r}")

    api_key = config.get("api_key", "")
    if api_key is None:
        api_key = ""
    if not isinstance(api_key, str):
        raise AiccVideoError(f"config.json 的 api_key 必须是字符串，当前为 {api_key!r}")

    timeout = config.get("request_timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise AiccVideoError(f"config.json 的 request_timeout 必须是大于 0 的有限数，当前为 {timeout!r}")

    video_encrypt = config.get("video_encrypt", False)
    if video_encrypt is None:
        video_encrypt = False
    if not isinstance(video_encrypt, bool):
        raise AiccVideoError(f"config.json 的 video_encrypt 必须是 true / false，当前为 {video_encrypt!r}")

    key_paths = {}
    for key in ("public_key_path", "private_key_path"):
        value = config.get(key, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise AiccVideoError(f"config.json 的 {key} 必须是字符串，当前为 {value!r}")
        key_paths[key] = value.strip()

    model = config.get("model")
    if model is None or (isinstance(model, str) and not model.strip()):
        model = DEFAULT_MODEL
    if not isinstance(model, str):
        raise AiccVideoError(f"config.json 的 model 必须是字符串，当前为 {model!r}")
    model = validate_model(model, "config.json 的 model")

    settings = {
        "api_key": api_key.strip(),
        "model": model,
        "base_url": base_url,
        "output_dir": output_dir.strip(),
        "request_timeout": float(timeout),
        "video_encrypt": video_encrypt,
        "public_key_path": key_paths["public_key_path"],
        "private_key_path": key_paths["private_key_path"],
        "defaults": defaults,
    }
    if settings["api_key"] and settings["api_key"] not in _SECRETS:
        _SECRETS.append(settings["api_key"])
    return settings


def pick(value, defaults, key):
    return defaults[key] if value is None else value


def require_api_key(settings):
    if not settings["api_key"]:
        raise AiccVideoError(
            "config.json 里缺少 api_key：请在 skill 根目录的 config.json 中填写 MoMA API Key（MoMA 控制台 → API Key 管理）"
        )


def validate_poll_arguments(poll_interval, max_wait):
    if isinstance(poll_interval, bool) or not math.isfinite(poll_interval) or poll_interval <= 0:
        raise AiccVideoError(f"--poll-interval 必须是大于 0 的有限数，当前为 {poll_interval}")
    if isinstance(max_wait, bool) or not math.isfinite(max_wait) or max_wait < 0:
        raise AiccVideoError(f"--max-wait 必须是 ≥ 0 的有限数，当前为 {max_wait}")


def resolve_timeout(settings, value):
    if value is None:
        return settings["request_timeout"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise AiccVideoError(f"--timeout 必须是大于 0 的有限数，当前为 {value!r}")
    return float(value)


def resolve_input_video_seconds(args, defaults):
    value = pick(getattr(args, "input_video_seconds", None), defaults, "input_video_seconds")
    if value is None:
        value = 0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise AiccVideoError(f"input_video_seconds 必须是 ≥ 0 的有限数（秒），当前为 {value!r}")
    return float(value)


def count_cjk(text):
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

    return sum(1 for ch in text if is_cjk(ch))


def read_prompt(args, warnings):
    if args.prompt is not None and args.prompt_file is not None:
        raise AiccVideoError("--prompt 与 --prompt-file 只能二选一")
    if args.prompt_file is not None:
        path = Path(args.prompt_file).expanduser()
        if not path.is_file():
            raise AiccVideoError(f"找不到提示词文件：{path}")
        try:
            raw = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raise AiccVideoError(f"提示词文件不是 UTF-8 编码：{path}（请另存为 UTF-8 后再试）")
        except OSError as exc:
            raise AiccVideoError(f"读取提示词文件失败：{path}（{exc}）")
        text = raw.replace("\r\n", "\n").strip()
    elif args.prompt is not None:
        text = args.prompt.strip()
    else:
        return None
    if not text:
        raise AiccVideoError("提示词为空")
    cjk = count_cjk(text)
    words = len(re.findall(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?", text))
    if cjk > PROMPT_CJK_HINT:
        warning = f"提示词含约 {cjk} 个中文字符，文档建议中文不超过 {PROMPT_CJK_HINT} 字，过长可能忽略部分细节"
        warnings.append(warning)
        log(warning)
    if words > PROMPT_WORDS_HINT:
        warning = f"提示词含约 {words} 个英文词，文档建议英文不超过 {PROMPT_WORDS_HINT} 词，过长可能忽略部分细节"
        warnings.append(warning)
        log(warning)
    return text


def strip_quoted_text(text):
    for pattern in (r'""[^"]*""', r'"[^"]*"', r"“[^”]*”", r"「[^」]*」", r"『[^』]*』"):
        text = re.sub(pattern, " ", text)
    return text


def extract_dialogue(prompt):
    parts = []
    for match in DIALOGUE_QUOTE_RE.finditer(prompt):
        prefix = prompt[max(0, match.start() - 40):match.start()]
        label = re.split(r"[。；;！!？?\n：:]", prefix)[-1]
        if NON_SPEECH_LABEL_RE.search(label):
            continue
        parts.append(match.group(1))
    return "".join(parts)


def extract_timeline_max_seconds(text):
    text = strip_quoted_text(text)
    maximum = 0.0
    for match in CLOCK_RANGE_RE.finditer(text):
        seconds = int(match.group(4)) * 60 + int(match.group(5))
        if match.group(6):
            seconds += int(match.group(6)) / 10
        if seconds > maximum:
            maximum = seconds
    for match in SECONDS_RANGE_RE.finditer(text):
        if not (match.group(2) or match.group(4)):
            continue
        value = float(match.group(3))
        if value > maximum:
            maximum = value
    for match in TIME_SECONDS_RE.finditer(text):
        value = float(match.group(1))
        if value > maximum:
            maximum = value
    return maximum


def add_reference_warnings(prompt, image_count, ref_videos, ref_audios, warnings):
    counts = {"参考图": image_count, "参考视频": len(ref_videos), "参考音频": len(ref_audios)}
    labels = {"图像": "参考图", "图片": "参考图", "图": "参考图", "视频": "参考视频", "音频": "参考音频"}
    highest = {}
    zero = set()
    for match in REF_TOKEN_RE.finditer(prompt):
        label = labels[match.group(1)]
        index = int(match.group(2))
        if index < 1:
            zero.add(match.group(0))
            continue
        current = highest.get(label)
        if current is None or index > current[0]:
            highest[label] = (index, match.group(0))
    for token in sorted(zero):
        warnings.append(f"提示词引用了 {token}，@ 编号从 1 开始（不能用 0）")
    for label, (index, token) in highest.items():
        if index > counts[label]:
            warnings.append(
                f"提示词引用了 {token}，但只提供了 {counts[label]} 个{label}（@ 编号从 1 开始，不能超过素材数量）"
            )


def has_audio_cue(prompt):
    for match in DIALOGUE_CUE_RE.finditer(prompt):
        prefix = prompt[max(0, match.start() - 16):match.start()]
        clause = re.split(r"[，。；;！!？?\n]", prefix)[-1]
        if re.search(r"无|不要|不需|不用|不必|无需|没有|关闭|关掉|去掉|去除|禁止|勿|别", clause):
            continue
        return True
    return False


def add_content_warnings(prompt, duration, audio_enabled, max_duration, image_count, ref_videos, ref_audios, warnings):
    # 内容与时长/参数的一致性检查：只追加 warnings，不阻断提交；台词只统计冒号后引号内的对白（字幕/标题/标语等非台词标签不计入），时间轴按“N 秒 / 0-4s / 0:05”写法估算（忽略引号内文字）
    if not prompt:
        return

    def add(message):
        warnings.append(message)
        log(message)

    dialogue = extract_dialogue(prompt)
    speech_seconds = 0.0
    if dialogue:
        cjk = count_cjk(dialogue)
        words = len(re.findall(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?", dialogue))
        speech_seconds = cjk / SPEECH_CJK_CHARS_PER_SECOND + words / SPEECH_ENG_WORDS_PER_SECOND
    limit = max_duration if duration == -1 else duration
    if speech_seconds > limit:
        if duration == -1:
            add(
                f"提示词里的台词/旁白约需 {speech_seconds:.1f} 秒（经验估算：中文 4 字/秒、英文 2.5 词/秒），"
                f"超过模型最大时长 {max_duration} 秒：需要删减台词或拆成多条视频"
            )
        else:
            add(
                f"提示词里的台词/旁白约需 {speech_seconds:.1f} 秒（经验估算：中文 4 字/秒、英文 2.5 词/秒），超过所选时长 {duration} 秒："
                "建议加大 --duration、删减台词，或拆成多条视频"
            )
    if not audio_enabled and (dialogue or has_audio_cue(prompt)):
        add("提示词包含台词/旁白等声音内容，但音频已关闭（--no-generate-audio），成片不会有人声")
    timeline_max = extract_timeline_max_seconds(prompt)
    if duration != -1 and timeline_max > duration:
        add(
            f"提示词时间轴写到约 {timeline_max:g} 秒，超过所选时长 {duration} 秒：建议加大 --duration，或删减分镜、拆成多条视频"
        )
    if timeline_max > max_duration:
        add(f"提示词内容约需 {timeline_max:g} 秒，超过模型最大时长 {max_duration} 秒：需要拆成多条视频")
    shots = len(SHOT_RE.findall(prompt))
    if shots >= 2 and shots * 2 > limit:
        if duration == -1:
            add(
                f"提示词提到 {shots} 个镜头，至少约需 {shots * 2} 秒（经验估算：每个镜头约 2 秒），"
                f"超过模型最大时长 {max_duration} 秒：需要删减镜头或拆成多条视频"
            )
        else:
            add(
                f"提示词提到 {shots} 个镜头，至少约需 {shots * 2} 秒（经验估算：每个镜头约 2 秒），超过所选时长 {duration} 秒："
                "建议加大 --duration 或合并镜头"
            )
    add_reference_warnings(prompt, image_count, ref_videos, ref_audios, warnings)


def check_scheme(value):
    match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", value)
    if not match:
        return None
    scheme = match.group(1).lower()
    if len(scheme) == 1:
        return None  # Windows 盘符，例如 C:\path
    return scheme


def file_to_data_uri(value, kind):
    value = value.strip()
    if kind == "image":
        if not value:
            raise AiccVideoError("图片路径为空")
        lower = value.lower()
        if lower.startswith(("http://", "https://", "data:", "asset://")):
            return value
        scheme = check_scheme(value)
        if scheme:
            raise AiccVideoError(f"图片只支持本地路径、http(s) URL、asset:// 素材 ID 或 data: URI：{value}")
        path = Path(value).expanduser()
        if not path.is_file():
            raise AiccVideoError(f"找不到图片文件：{path}")
        mime = IMAGE_MIME.get(path.suffix.lower())
        if not mime:
            raise AiccVideoError(
                f"不支持的图片格式 {path.suffix!r}：{path}（支持 JPEG/PNG/BMP/WEBP/TIFF/GIF/HEIC/HEIF）"
            )
        max_bytes, limit_label = MAX_IMAGE_BYTES, "30 MB"
    else:
        if not value:
            raise AiccVideoError("音频路径为空")
        lower = value.lower()
        if lower.startswith(("http://", "https://", "data:", "asset://")):
            return value
        scheme = check_scheme(value)
        if scheme:
            raise AiccVideoError(f"音频只支持本地路径、http(s) URL、asset:// 素材 ID 或 data: URI：{value}")
        path = Path(value).expanduser()
        if not path.is_file():
            raise AiccVideoError(f"找不到音频文件：{path}")
        mime = AUDIO_MIME.get(path.suffix.lower())
        if not mime:
            raise AiccVideoError(f"不支持的音频格式 {path.suffix!r}：{path}（支持 MP3/WAV）")
        max_bytes, limit_label = MAX_AUDIO_BYTES, "15 MB"
    try:
        size = path.stat().st_size
        if size == 0:
            raise AiccVideoError(f"{'图片' if kind == 'image' else '音频'}文件为空：{path}")
        if size > max_bytes:
            raise AiccVideoError(f"{'图片' if kind == 'image' else '音频'}超过 {limit_label}：{path}（{size} 字节）")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as exc:
        raise AiccVideoError(f"读取文件失败：{path}（{exc}）")
    return f"data:{mime};base64,{encoded}"


def reference_video_url(value):
    value = value.strip()
    lower = value.lower()
    if lower.startswith(("http://", "https://", "asset://")):
        return value
    raise AiccVideoError(
        f"参考视频只支持公网 http(s) URL 或 asset:// 素材 ID（接口不接受本地视频或 Base64）：{value}"
    )


def frame_size(resolution, ratio):
    """按分辨率短边和比例估算输出宽高（用于费用估算，非接口实际值）。"""
    if resolution not in STANDARD_SIZE:
        return None
    if ratio == "adaptive":
        ratio = "16:9"
    if ratio == "16:9":
        return STANDARD_SIZE[resolution]
    w16, h16 = STANDARD_SIZE[resolution]
    short = h16
    if ratio == "9:16":
        return (short, w16)
    if ratio == "1:1":
        return (short, short)
    if ratio == "4:3":
        return (round(short * 4 / 3), short)
    if ratio == "3:4":
        return (short, round(short * 4 / 3))
    if ratio == "21:9":
        return (round(short * 21 / 9), short)
    return (w16, h16)


def estimate_tokens(duration, resolution, ratio):
    size = frame_size(resolution, ratio)
    if not size:
        return None
    width, height = size
    return int(round(duration * width * height * EST_FPS / 1024))


def price_for(model, resolution, has_video_input):
    tiers = PRICES.get(model, {})
    pair = tiers.get(str(resolution or "").lower())
    if not pair:
        return None
    return pair[1] if has_video_input else pair[0]


def build_cost_estimate(model, resolution, ratio, duration, has_video_input, actual_tokens=None, input_video_seconds=0.0):
    price = price_for(model, resolution, has_video_input)
    if price is None:
        return None
    input_seconds = float(input_video_seconds or 0.0) if has_video_input else 0.0
    est = {
        "model": model,
        "resolution": resolution,
        "ratio": ratio,
        "has_video_input": bool(has_video_input),
        "unit_price_cny_per_million_tokens": price,
        "fps_assumed": EST_FPS,
        "input_video_seconds": input_seconds,
        "input_video_seconds_included": (not has_video_input) or input_seconds > 0,
    }
    if isinstance(actual_tokens, int) and not isinstance(actual_tokens, bool) and actual_tokens > 0:
        est["tokens"] = actual_tokens
        est["cny"] = round(actual_tokens * price / 1_000_000, 2)
        est["basis"] = "usage.completion_tokens"
        est["note"] = "按 usage.completion_tokens × 当前分辨率/视频输入档位单价计算，实际以账单为准"
        est["input_video_seconds_included"] = True
        return est
    note_extra = ""
    if has_video_input and input_seconds <= 0:
        est["incomplete"] = True
        note_extra = (
            "；含视频输入但未提供 --input-video-seconds（或 defaults.input_video_seconds），"
            "估算未包含输入视频时长、仅为下限，请补充后再判断"
        )
    caps = CAPS[model]
    if duration is None or duration == -1:
        low = estimate_tokens(caps["min_duration"] + input_seconds, resolution, ratio)
        high = estimate_tokens(caps["max_duration"] + input_seconds, resolution, ratio)
        if low is None or high is None:
            return None
        est["tokens_min"] = low
        est["tokens_max"] = high
        est["cny_min"] = round(low * price / 1_000_000, 2)
        est["cny_max"] = round(high * price / 1_000_000, 2)
        est["basis"] = "duration_range"
        est["note"] = (
            f"duration=-1 由模型决定时长，按 {caps['min_duration']}–{caps['max_duration']} 秒估算；"
            "实际以成功后的 usage.completion_tokens 为准" + note_extra
        )
        return est
    tokens = estimate_tokens(duration + input_seconds, resolution, ratio)
    if tokens is None:
        return None
    est["tokens"] = tokens
    est["cny"] = round(tokens * price / 1_000_000, 2)
    est["basis"] = "estimated_from_duration"
    est["note"] = (
        f"按 (输入视频时长 {input_seconds:g} 秒 + 输出时长 {duration} 秒) × 宽 × 高 × {EST_FPS}fps ÷ 1024 估算"
        f"（{resolution} {ratio}）；实际以成功后的 usage.completion_tokens 为准" + note_extra
    )
    return est


def validate_bool(value, label):
    if not isinstance(value, bool):
        raise AiccVideoError(f"{label} 必须是 true / false，当前为 {value!r}")
    return value


def build_payload(model, args, defaults, warnings, inherited=None):
    caps = CAPS[model]
    prompt = read_prompt(args, warnings)

    if args.last_frame is not None and args.first_frame is None:
        raise AiccVideoError("--last-frame 必须和 --first-frame 一起使用（首帧 / 首尾帧图生视频）")
    ref_images = list(args.reference_image or [])
    ref_videos = list(args.reference_video or [])
    ref_audios = list(args.reference_audio or [])
    has_frame = args.first_frame is not None or args.last_frame is not None
    has_reference = bool(ref_images or ref_videos or ref_audios)

    if has_frame and has_reference:
        raise AiccVideoError(
            "首帧/尾帧（--first-frame / --last-frame）不能和参考素材（--reference-image / --reference-video / "
            "--reference-audio）混用：首帧/首尾帧与全模态参考生视频是互斥场景"
        )
    if len(ref_images) > caps["max_ref_images"]:
        raise AiccVideoError(f"{model} 参考图片最多 {caps['max_ref_images']} 张，当前 {len(ref_images)} 张")
    if len(ref_videos) > caps["max_ref_videos"]:
        raise AiccVideoError(f"{model} 参考视频最多 {caps['max_ref_videos']} 个，当前 {len(ref_videos)} 个")
    if len(ref_audios) > caps["max_ref_audios"]:
        raise AiccVideoError(f"{model} 参考音频最多 {caps['max_ref_audios']} 段，当前 {len(ref_audios)} 段")

    draft_task = args.draft_task.strip() if args.draft_task is not None else None
    if args.draft_task is not None and not draft_task:
        raise AiccVideoError("--draft-task 不能为空")
    if draft_task is not None and not caps["draft"]:
        raise AiccVideoError("--draft-task 仅 doubao-seedance-2.5 支持（Seedance 2.5 Flash 和 2.0 不支持样片模式）")

    if prompt is None:
        if draft_task is not None:
            raise AiccVideoError("使用 --draft-task 生成正式视频时需要提供提示词（--prompt / --prompt-file）")
        if not has_frame and not has_reference:
            raise AiccVideoError(
                "至少要提供提示词（--prompt / --prompt-file）或素材（--first-frame / --last-frame / "
                "--reference-image / --reference-video / --reference-audio）之一"
            )
    if ref_audios and not ref_images and not ref_videos and not caps["audio_only"]:
        raise AiccVideoError(
            f"{model} 不支持仅传入音频：请至少再提供 1 张参考图片或 1 个参考视频（仅 Seedance 2.5 系列支持仅音频）"
        )

    resolution = str(pick(args.resolution, defaults, "resolution") or "").strip().lower()
    if resolution not in RESOLUTIONS:
        raise AiccVideoError(f"resolution 必须是 {' / '.join(RESOLUTIONS)} 之一，当前为 {resolution!r}")
    if resolution not in caps["resolutions"]:
        raise AiccVideoError(
            f"{model} 不支持分辨率 {resolution}：可选 {' / '.join(caps['resolutions'])}"
        )

    ratio = str(pick(args.ratio, defaults, "ratio") or "").strip().lower()
    if ratio not in RATIOS:
        raise AiccVideoError(f"ratio 必须是 {' / '.join(RATIOS)} 之一，当前为 {ratio!r}")

    duration = pick(args.duration, defaults, "duration")
    if isinstance(duration, bool) or not isinstance(duration, int):
        raise AiccVideoError(f"duration 必须是整数（秒）或 -1，当前为 {duration!r}")
    if duration != -1 and not (caps["min_duration"] <= duration <= caps["max_duration"]):
        raise AiccVideoError(
            f"{model} 的 duration 必须是 -1 或 {caps['min_duration']}–{caps['max_duration']} 的整数（秒），当前为 {duration!r}"
        )

    output_format = str(pick(args.output_format, defaults, "output_format") or "").strip().lower()
    if output_format not in OUTPUT_FORMATS:
        raise AiccVideoError(f"output_format 必须是 {' / '.join(OUTPUT_FORMATS)} 之一，当前为 {output_format!r}")
    if output_format not in caps["output_formats"]:
        raise AiccVideoError(f"{model} 不支持 output_format={output_format}：仅支持 {' / '.join(caps['output_formats'])}")

    task_type = str(pick(args.task_type, defaults, "task_type") or "").strip().lower()
    if task_type not in TASK_TYPES:
        raise AiccVideoError(f"task_type 必须是 {' / '.join(TASK_TYPES)} 之一，当前为 {task_type!r}")
    if task_type != "auto" and task_type not in caps["task_types"]:
        raise AiccVideoError(f"task_type={task_type} 仅 Seedance 2.5 系列支持（doubao-seedance-2.5 / doubao-seedance-2.5-flash）；{model} 只支持 auto")

    generate_audio = validate_bool(pick(args.generate_audio, defaults, "generate_audio"), "generate_audio")
    watermark = validate_bool(pick(args.watermark, defaults, "watermark"), "watermark")
    return_last_frame = validate_bool(pick(args.return_last_frame, defaults, "return_last_frame"), "return_last_frame")
    draft = validate_bool(pick(args.draft, defaults, "draft"), "draft")
    web_search = validate_bool(pick(args.web_search, defaults, "web_search"), "web_search")
    priority = pick(args.priority, defaults, "priority")
    if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 9:
        raise AiccVideoError(f"priority 必须是 0–9 的整数，当前为 {priority!r}")

    if draft and draft_task is not None:
        raise AiccVideoError(
            "--draft 和 --draft-task 不能同时使用：先 --draft 生成样片，再用 --draft-task 生成正式视频"
            "（config 的 defaults.draft 为 true 时请加 --no-draft）"
        )
    if draft:
        if not caps["draft"]:
            raise AiccVideoError("样片模式（--draft）仅 doubao-seedance-2.5 支持；2.5 Flash 和 2.0 不支持")
        if resolution != "480p":
            log(f"样片模式仅支持 480p，已将 resolution 从 {resolution} 改为 480p")
            resolution = "480p"

    if task_type in ("edit", "extend"):
        if not ref_videos:
            raise AiccVideoError(f"task_type={task_type} 需要至少 1 个参考视频（--reference-video）")
        if ratio != "adaptive":
            raise AiccVideoError(f"task_type={task_type} 的 ratio 仅支持 adaptive，当前为 {ratio!r}")
        if task_type == "edit" and duration != -1:
            raise AiccVideoError("视频编辑（task_type=edit）的 duration 仅支持 -1")
    if task_type == "reference" and not has_reference:
        raise AiccVideoError("task_type=reference 需要至少 1 个参考素材（--reference-image / --reference-video / --reference-audio）")
    if caps["task_types"] and ratio != "adaptive" and (has_frame or task_type in ("edit", "extend")):
        raise AiccVideoError(
            f"Seedance 2.5 系列在首帧/首尾帧、视频编辑、视频延长任务中 ratio 仅支持 adaptive，当前为 {ratio!r}"
        )

    content = []
    if prompt is not None:
        content.append({"type": "text", "text": prompt})
    if args.first_frame is not None:
        content.append({
            "type": "image_url",
            "image_url": {"url": file_to_data_uri(args.first_frame, "image")},
            "role": "first_frame",
        })
    if args.last_frame is not None:
        content.append({
            "type": "image_url",
            "image_url": {"url": file_to_data_uri(args.last_frame, "image")},
            "role": "last_frame",
        })
    for value in ref_images:
        content.append({
            "type": "image_url",
            "image_url": {"url": file_to_data_uri(value, "image")},
            "role": "reference_image",
        })
    for value in ref_videos:
        content.append({
            "type": "video_url",
            "video_url": {"url": reference_video_url(value)},
            "role": "reference_video",
        })
    for value in ref_audios:
        content.append({
            "type": "audio_url",
            "audio_url": {"url": file_to_data_uri(value, "audio")},
            "role": "reference_audio",
        })
    if draft_task is not None:
        content.append({"type": "draft_task", "draft_task": {"id": draft_task}})

    parameter_items = [
        ("resolution", resolution, args.resolution is not None),
        ("ratio", ratio, args.ratio is not None),
        ("duration", duration, args.duration is not None),
        ("generate_audio", generate_audio, args.generate_audio is not None),
        ("watermark", watermark, args.watermark is not None),
        ("return_last_frame", return_last_frame, args.return_last_frame is not None),
        ("priority", priority, args.priority is not None),
    ]
    if caps["task_types"]:
        # 服务端只在多模态参考场景（带参考素材）接受 omni_reference_task_type；文生/首帧/首尾帧不发
        if has_reference:
            parameter_items.append(("omni_reference_task_type", task_type, args.task_type is not None))
        parameter_items.append(("output_format", output_format, args.output_format is not None))
    if draft:
        parameter_items.append(("draft", True, args.draft is not None))
    if web_search:
        parameter_items.append(("tools", [{"type": "web_search"}], args.web_search is not None))
    if draft_task is not None:
        # 官方要求基于样片生成正式视频时不要传冲突参数：只发送命令行显式传入的参数，其余由模型复用样片参数
        parameters = {key: value for key, value, explicit in parameter_items if explicit}
    else:
        parameters = {key: value for key, value, _explicit in parameter_items}

    frame_count = int(args.first_frame is not None) + int(args.last_frame is not None)
    check_duration = duration
    check_audio = generate_audio
    if draft_task is not None:
        inherited = inherited if isinstance(inherited, dict) else {}
        inherited_duration = inherited.get("duration")
        inherited_audio = inherited.get("generate_audio")
        if args.duration is None:
            # 显式未传时用样片记录里的时长；记录也没有（-1）就只按模型最大时长做上限检查
            check_duration = (
                inherited_duration
                if isinstance(inherited_duration, int) and not isinstance(inherited_duration, bool)
                else -1
            )
        if args.generate_audio is None:
            # 音频继承样片；不知道样片设置时不做“音频关闭”告警
            check_audio = inherited_audio if isinstance(inherited_audio, bool) else True
    add_content_warnings(
        prompt, check_duration, check_audio, caps["max_duration"],
        len(ref_images) + frame_count, ref_videos, ref_audios, warnings,
    )

    payload = {"model": model, "content": content}
    payload.update(parameters)
    body_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if body_size > MAX_REQUEST_BYTES:
        raise AiccVideoError(
            f"请求体约 {body_size / 1024 / 1024:.1f} MB，超过 64 MB 上限：请把大图/音频改为公网 URL 或 asset:// 素材 ID"
        )
    return payload, parameters, bool(ref_videos)


def mask_body_for_display(payload):
    shown = json.loads(json.dumps(payload))
    for item in shown.get("content", []):
        for key in ("image_url", "video_url", "audio_url"):
            url = (item.get(key) or {}).get("url", "")
            if url.startswith("data:"):
                header = url.split(",", 1)[0]
                item[key]["url"] = f"{header},<base64 {len(url)} 字符已省略>"
    return shown


def auth_headers(settings, mask_key=False, has_video_input=False):
    if mask_key:
        auth = "Bearer <API_KEY 已隐藏>" if settings["api_key"] else "Bearer <未配置 api_key>"
    else:
        auth = f"Bearer {settings['api_key']}"
    headers = {
        "Authorization": auth,
        "Content-Type": "application/json",
    }
    if has_video_input:
        headers["Input-Has-Video"] = "true"
    return headers


def extract_error(obj):
    """从各种错误响应结构里取出 (code, message)。"""
    if not isinstance(obj, dict):
        return (None, None)
    nested = obj.get("error")
    if isinstance(nested, dict):
        code = nested.get("code") or nested.get("type")
        message = nested.get("message")
        if code or message:
            return (str(code) if code else None, str(message) if message else None)
    if "errorCode" in obj or "errorMessage" in obj:
        return (
            str(obj["errorCode"]) if obj.get("errorCode") is not None else None,
            str(obj["errorMessage"]) if obj.get("errorMessage") is not None else None,
        )
    if "code" in obj or "message" in obj:
        return (
            str(obj["code"]) if obj.get("code") is not None else None,
            str(obj["message"]) if obj.get("message") is not None else None,
        )
    return (None, None)


def error_detail(obj):
    code, message = extract_error(obj)
    detail = {}
    if code:
        detail["error_code"] = code
    if message:
        detail["error_message"] = message
    return detail


def http_json(method, url, headers, payload=None, timeout=60):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with OPENER.open(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        parsed = None
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            pass
        detail = {"http_status": exc.code, "response_body": raw[:2000]}
        detail.update(error_detail(parsed))
        code, message = detail.get("error_code"), detail.get("error_message")
        summary = ": ".join(part for part in (code, message) if part) or raw[:500]
        raise AiccVideoError(f"HTTP {exc.code}：{summary}", **detail)
    except (URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
        raise AiccVideoError(f"请求失败：{exc}")
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        raise AiccVideoError(f"响应不是合法 JSON：{raw[:500]}", response_body=raw[:2000])
    if not isinstance(result, dict):
        raise AiccVideoError(f"响应不是 JSON 对象：{raw[:500]}", response_body=raw[:2000])
    return result


def create_task(settings, payload, timeout):
    url = settings["base_url"] + TASKS_PATH
    log(f"提交任务：{url} model={payload['model']}")
    has_video_input = any(item.get("type") == "video_url" for item in payload.get("content", []))
    try:
        result = http_json("POST", url, auth_headers(settings, has_video_input=has_video_input), payload, timeout=timeout)
    except AiccVideoError as exc:
        if "http_status" not in exc.detail:
            detail = dict(exc.detail)
            detail["submitted_uncertain"] = True
            raise AiccVideoError(
                f"{exc.message}。创建请求可能已到达服务端：任务可能已创建并计费，请先查任务列表/用量确认，不要直接重复提交",
                **detail,
            )
        raise
    task_id = result.get("id")
    if not task_id:
        detail = error_detail(result)
        detail["response"] = result
        raise AiccVideoError("创建响应里没有 id", **detail)
    return str(task_id), result


def query_task(settings, task_id, timeout=60):
    url = settings["base_url"] + TASKS_PATH + "/" + quote(task_id, safe="")
    return http_json("GET", url, auth_headers(settings), timeout=timeout)


def task_error_detail(result):
    detail = {}
    err = result.get("error") if isinstance(result, dict) else None
    if isinstance(err, dict):
        if err.get("code"):
            detail["error_code"] = str(err["code"])
        if err.get("message"):
            detail["error_message"] = str(err["message"])
    else:
        detail.update(error_detail(result))
    return detail


def poll_task(query_fn, task_id, poll_interval, max_wait, timeout):
    deadline = time.monotonic() + max_wait
    attempt = 0
    consecutive_errors = 0
    while True:
        if attempt > 0 and time.monotonic() >= deadline:
            raise AiccVideoError(
                f"等待超过 {int(max_wait)} 秒任务仍未完成，任务可能还在跑：用 --task-id {task_id} 续查",
                status="timeout",
                task_id=task_id,
            )
        attempt += 1
        remaining = deadline - time.monotonic()
        query_timeout = max(1.0, min(timeout, remaining))
        try:
            result = query_fn(task_id, query_timeout)
        except Exception as exc:
            if isinstance(exc, AiccVideoError):
                err_message, err_detail = exc.message, dict(exc.detail)
            else:
                err_message, err_detail = str(exc), {}
            http_status = err_detail.get("http_status")
            if err_detail.get("non_retryable") or (http_status is not None and http_status != 429 and http_status < 500):
                detail = dict(err_detail)
                detail.update(status="poll_error", task_id=task_id)
                reason = f"HTTP {http_status}" if http_status is not None else (detail.get("error_code") or "不可重试错误")
                raise AiccVideoError(f"查询任务 {task_id} 失败（{reason}）：{err_message}", **detail)
            consecutive_errors += 1
            log(f"查询任务 {task_id} 失败（第 {consecutive_errors}/{MAX_CONSECUTIVE_QUERY_ERRORS} 次）：{err_message}")
            if consecutive_errors >= MAX_CONSECUTIVE_QUERY_ERRORS:
                detail = dict(err_detail)
                detail.update(status="poll_error", task_id=task_id)
                raise AiccVideoError(
                    f"连续 {consecutive_errors} 次查询失败：{err_message}。任务可能还在跑：用 --task-id {task_id} 续查",
                    **detail,
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AiccVideoError(
                    f"等待超过 {int(max_wait)} 秒任务仍未完成，任务可能还在跑：用 --task-id {task_id} 续查",
                    status="timeout",
                    task_id=task_id,
                )
            time.sleep(min(poll_interval, remaining))
            continue
        consecutive_errors = 0
        status = str(result.get("status") or "unknown").lower()
        log(f"任务 {task_id} 状态：{status}（第 {attempt} 次查询）")
        if status == "succeeded":
            return result
        if status in ("queued", "running"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AiccVideoError(
                    f"等待超过 {int(max_wait)} 秒任务仍未完成，任务可能还在跑：用 --task-id {task_id} 续查",
                    status="timeout",
                    task_id=task_id,
                )
            time.sleep(min(poll_interval, remaining))
            continue
        detail = task_error_detail(result)
        detail.update(status=status, task_id=task_id, output=result)
        raise AiccVideoError(f"任务 {task_id} 未成功，状态 {status}", **detail)


def download_file(url, destination, kind="video"):
    destination = Path(destination)
    temp = destination.with_name(destination.name + ".part")
    if destination.exists():
        log(f"将覆盖已存在的文件：{destination}")
    log(f"下载：{url} -> {destination}")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise AiccVideoError(f"下载链接必须是 http(s) URL：{url}")
    content_length = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with DOWNLOAD_OPENER.open(Request(url, method="GET"), timeout=DOWNLOAD_TIMEOUT) as response, temp.open("wb") as handle:
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            prefixes = ("video/",) if kind == "video" else ("image/",)
            if content_type and not (content_type.startswith(prefixes) or content_type in ALLOWED_DOWNLOAD_TYPES):
                raise AiccVideoError(f"下载链接返回的不是媒体文件（Content-Type: {content_type}）")
            if (response.headers.get("x-tos-meta-enc-dek") or "").strip():
                raise AiccVideoError(
                    "下载对象是加密的（响应头 x-tos-meta-enc-dek），不能用非加密模式保存密文："
                    "请加 --video-encrypt（或 config.json 设 video_encrypt=true）并提供创建任务时的同一份 RSA 私钥，"
                    "再用 query --task-id 重试下载",
                    encrypted_object=True,
                )
            content_length = (response.headers.get("Content-Length") or "").strip()
            size = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                size += len(chunk)
        if size == 0:
            raise AiccVideoError("下载到的文件为空")
        if content_length and content_length.isdigit() and int(content_length) != size:
            raise AiccVideoError(f"下载不完整：Content-Length 为 {content_length} 字节，实际收到 {size} 字节")
        temp.replace(destination)
    except AiccVideoError:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    except Exception as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        raise AiccVideoError(f"下载失败：{exc}")
    return destination


def validate_task_id(value, label="--task-id"):
    text = str(value).strip()
    if not text:
        raise AiccVideoError(f"{label} 不能为空")
    return text


def resolve_encryption(args, settings, record_encrypted=None, record_public_key_path="", record_private_key_path=""):
    if getattr(args, "video_encrypt", None) is not None:
        enabled = bool(args.video_encrypt)
    elif record_encrypted is not None:
        enabled = bool(record_encrypted)
    else:
        enabled = bool(settings["video_encrypt"])
    public_key_path = (
        getattr(args, "public_key_path", None)
        or record_public_key_path
        or settings["public_key_path"]
        or str(DEFAULT_PUBLIC_KEY_PATH)
    )
    private_key_path = (
        getattr(args, "private_key_path", None)
        or record_private_key_path
        or settings["private_key_path"]
        or str(DEFAULT_PRIVATE_KEY_PATH)
    )
    return enabled, Path(public_key_path).expanduser(), Path(private_key_path).expanduser()


def encryption_model_warning(model):
    if model == "doubao-seedance-2.5-flash":
        return (
            "doubao-seedance-2.5-flash 不是加密模型，不支持加密调用（移动云《加密调用》文档只支持 doubao-seedance-2.0 与 doubao-seedance-2.5）："
            "请改用 --model doubao-seedance-2.5 或 doubao-seedance-2.0，或关闭 video_encrypt 走非加密 REST"
        )
    return None


def warn_if_encrypted_flash(encrypted, model, warnings=None):
    if not encrypted:
        return
    warning = encryption_model_warning(model)
    if warning:
        if warnings is not None:
            warnings.append(warning)
        log(warning)


def sdk_base_url(base_url):
    base = base_url.rstrip("/")
    if base.endswith("/api/v3"):
        return base
    return base + "/api/v3"


def load_sdk_client_class():
    try:
        from maas_seedance import MaasSeedanceClient
    except ImportError as exc:
        raise AiccVideoError(
            "已启用加密调用（video_encrypt=true），但当前 Python 环境没有安装官方 AICC SDK（maas_seedance）。"
            "安装方法：从 https://ecloud.10086.cn/api/query/maas/public/backend/model/link/aicc-sdk/python/download "
            "下载 zip 解压到工作目录下的 .aicc-video/sdk/；先执行 `python -m pip install --no-deps "
            ".aicc-video/sdk/<解压目录>/maas_seedance_sdk-<版本>-py3-none-any.whl`（用实际文件名；不要直接 pip install，"
            "会拉 155 个 volcenginesdk-* 服务包），再执行 `python -m pip install requests cryptography typing-extensions "
            "PyJWT wget httpx loguru openai pymerkle jwcrypto tos msgpack huggingface-hub volcengine-ark-runtime "
            "volcenginesdk-sts websocket-client`（缺什么按 ImportError 补装）；"
            "或把 config.json 的 video_encrypt 改为 false，改用非加密 REST 调用。"
            f"（导入失败：{exc}）"
        )
    return MaasSeedanceClient


def sdk_error_detail(exc):
    text = str(exc)
    detail = {}
    brace = text.find("{")
    if brace != -1:
        try:
            parsed = json.loads(text[brace:])
        except (json.JSONDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            detail.update(error_detail(parsed))
    if not detail:
        detail["sdk_error"] = text[:500]
    return detail


def validate_key_pair(public_key_path, private_key_path):
    """创建任务前校验 RSA 密钥对：类型、4096 位、公私钥匹配，并做一次 OAEP-SHA256 加解密探针。"""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError as exc:
        raise AiccVideoError(f"校验 RSA 密钥对需要 Python 包 cryptography（安装官方 SDK 时会一并安装）：{exc}")
    try:
        private_key = serialization.load_pem_private_key(private_key_path.read_bytes(), password=None)
        public_key = serialization.load_pem_public_key(public_key_path.read_bytes())
    except Exception as exc:
        raise AiccVideoError(f"读取 RSA 密钥失败：{exc}")
    if not isinstance(private_key, rsa.RSAPrivateKey) or not isinstance(public_key, rsa.RSAPublicKey):
        raise AiccVideoError("密钥文件必须是 RSA 公私钥（PEM）")
    if private_key.key_size != 4096 or public_key.key_size != 4096:
        raise AiccVideoError(
            "加密调用要求 RSA 4096 位密钥（X-Encryption-Algorithm: RSA_OAEP_4096_AES_256），"
            f"当前私钥 {private_key.key_size} 位、公钥 {public_key.key_size} 位；请删除旧密钥对后重新生成或换成 4096 位密钥"
        )
    if private_key.public_key().public_numbers() != public_key.public_numbers():
        raise AiccVideoError(
            "public_key_path 与 private_key_path 不是同一对 RSA 密钥：不同密钥对会出现任务成功但无法解密，已禁止提交"
        )
    probe = b"aicc-video-key-check"
    oaep = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    try:
        encrypted = public_key.encrypt(probe, oaep)
        if private_key.decrypt(encrypted, oaep) != probe:
            raise ValueError("round trip mismatch")
    except Exception as exc:
        raise AiccVideoError(f"RSA 密钥对自检失败（OAEP-SHA256 加解密探针）：{exc}")


def create_encrypted_client(settings, model, public_key_path, private_key_path, allow_generate_keys, timeout=None):
    pub_exists = public_key_path.is_file()
    priv_exists = private_key_path.is_file()
    if pub_exists != priv_exists:
        missing = private_key_path if not priv_exists else public_key_path
        raise AiccVideoError(
            f"RSA 密钥对不完整，缺少：{missing}。为避免覆盖已有密钥，请补齐缺失文件，"
            "或在 config.json 中修改 public_key_path / private_key_path"
        )
    if not pub_exists and not priv_exists:
        if not allow_generate_keys:
            raise AiccVideoError(
                f"加密调用的 RSA 密钥对不存在：{public_key_path}、{private_key_path}。续查/查询不会生成新密钥"
                "（新密钥无法解密已有任务的视频），请恢复原密钥对或修改 config.json 的 public_key_path / private_key_path"
            )
        for path in (public_key_path, private_key_path):
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise AiccVideoError(f"无法创建密钥目录：{path.parent}（{exc}）")
        log(f"未找到 RSA 密钥对，将通过官方 SDK 生成 4096 位密钥对：{public_key_path}、{private_key_path}")
    client_cls = load_sdk_client_class()
    try:
        # SDK（loguru）默认把日志写到 sys.stdout；在 SDK 调用期间把 stdout 重定向到 stderr，保证脚本 stdout 只有 JSON
        with contextlib.redirect_stdout(sys.stderr):
            client = client_cls(
                maas_base_url=sdk_base_url(settings["base_url"]),
                maas_api_key=settings["api_key"],
                maas_model=model,
                enable_video_encrypt=True,
            )
    except Exception as exc:
        raise AiccVideoError(f"初始化官方加密调用 SDK 失败：{exc}", **sdk_error_detail(exc))
    volc = getattr(client, "volc_client", None)
    if timeout is not None and volc is not None and hasattr(volc, "timeout"):
        try:
            volc.timeout = float(timeout)
        except Exception:
            pass
    try:
        with contextlib.redirect_stdout(sys.stderr):
            client.set_video_file_encrypt_key(public_key_path=str(public_key_path), private_key_path=str(private_key_path))
    except Exception as exc:
        raise AiccVideoError(f"加载/生成 RSA 密钥对失败：{exc}", **sdk_error_detail(exc))
    validate_key_pair(public_key_path, private_key_path)
    if os.name != "nt":
        try:
            os.chmod(private_key_path, 0o600)
        except OSError:
            pass
    return client


def encrypted_create(client, payload):
    data = json.loads(json.dumps(payload, ensure_ascii=False))
    try:
        with contextlib.redirect_stdout(sys.stderr):
            task_id = client.create_video_generation_task(data)
    except Exception as exc:
        detail = sdk_error_detail(exc)
        if not detail.get("error_code"):
            detail["submitted_uncertain"] = True
            raise AiccVideoError(
                f"创建任务失败（加密调用 SDK）：{exc}。创建请求可能已到达服务端：任务可能已创建并计费，"
                "请先查任务列表/用量确认，不要直接重复提交",
                **detail,
            )
        raise AiccVideoError(f"创建任务失败（加密调用 SDK）：{exc}", **detail)
    if not task_id:
        raise AiccVideoError("创建响应里没有 task_id（加密调用 SDK）")
    return str(task_id)


def is_non_retryable_error_code(code):
    text = str(code or "").lower()
    return any(part in text for part in (
        "invalidparameter", "invalidaction", "unauthorized", "notfound", "conflict", "authentication",
    ))


def encrypted_query(client, task_id, timeout=None):
    volc = getattr(client, "volc_client", None)
    if timeout is not None and volc is not None and hasattr(volc, "timeout"):
        try:
            volc.timeout = max(1.0, float(timeout))
        except Exception:
            pass
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = client.query_video_generation_task(task_id)
    except Exception as exc:
        detail = sdk_error_detail(exc)
        if detail.get("error_code") and is_non_retryable_error_code(detail["error_code"]):
            detail["non_retryable"] = True
        detail["task_id"] = task_id
        raise AiccVideoError(f"查询任务 {task_id} 失败（加密调用 SDK）：{exc}", **detail)
    if not isinstance(result, dict):
        raise AiccVideoError(f"查询任务 {task_id} 失败：SDK 返回的不是 JSON 对象", task_id=task_id)
    if "status" not in result:
        detail = error_detail(result)
        if not detail:
            detail["response"] = result
        if detail.get("error_code") and is_non_retryable_error_code(detail["error_code"]):
            detail["non_retryable"] = True
        detail["task_id"] = task_id
        raise AiccVideoError(f"查询任务 {task_id} 失败：响应里没有 status", **detail)
    return result


def load_rsa_private_key(path):
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:
        raise AiccVideoError(f"加密下载需要 Python 包 cryptography（安装官方 SDK 时会一并安装）：{exc}")
    try:
        data = Path(path).expanduser().read_bytes()
        return serialization.load_pem_private_key(data, password=None)
    except Exception as exc:
        raise AiccVideoError(f"读取 RSA 私钥失败：{path}（{exc}）")


def decrypt_tos_payload(ciphertext, encrypted_dek, private_key):
    from urllib.parse import unquote
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key_cipher = base64.b64decode(unquote(encrypted_dek))
    dek = private_key.decrypt(
        key_cipher,
        padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    if len(ciphertext) < 12 + 16:
        raise ValueError("密文太短，不是有效的 AES-GCM 数据")
    iv, body, tag = ciphertext[:12], ciphertext[12:-16], ciphertext[-16:]
    decryptor = Cipher(algorithms.AES(dek), modes.GCM(iv, tag)).decryptor()
    return decryptor.update(body) + decryptor.finalize()


def download_encrypted_file(url, destination, kind, private_key_path):
    destination = Path(destination)
    temp = destination.with_name(destination.name + ".part")
    if destination.exists():
        log(f"将覆盖已存在的文件：{destination}")
    log(f"加密下载：{url} -> {destination}")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise AiccVideoError(f"下载链接必须是 http(s) URL：{url}")
    content_length = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with DOWNLOAD_OPENER.open(Request(url, method="GET"), timeout=DOWNLOAD_TIMEOUT) as response, temp.open("wb") as handle:
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            prefixes = ("video/",) if kind == "video" else ("image/",)
            if content_type and not (content_type.startswith(prefixes) or content_type in ALLOWED_DOWNLOAD_TYPES):
                raise AiccVideoError(f"下载链接返回的不是媒体文件（Content-Type: {content_type}）")
            encrypted_dek = (response.headers.get("x-tos-meta-enc-dek") or "").strip()
            content_length = (response.headers.get("Content-Length") or "").strip()
            size = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                size += len(chunk)
        if size == 0:
            raise AiccVideoError("下载到的文件为空")
        if content_length and content_length.isdigit() and int(content_length) != size:
            raise AiccVideoError(f"下载不完整：Content-Length 为 {content_length} 字节，实际收到 {size} 字节")
        if encrypted_dek:
            private_key = load_rsa_private_key(private_key_path)
            try:
                plaintext = decrypt_tos_payload(temp.read_bytes(), encrypted_dek, private_key)
            except Exception as exc:
                raise AiccVideoError(
                    f"解密失败（RSA-OAEP / AES-256-GCM）：{exc}；请确认使用的是创建任务时的同一份 RSA 私钥：{private_key_path}"
                )
            temp.write_bytes(plaintext)
        else:
            log("警告：响应没有 x-tos-meta-enc-dek 头，按未加密文件保存（如样片 Draft 视频）")
        temp.replace(destination)
    except AiccVideoError:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    except Exception as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        raise AiccVideoError(f"下载失败：{exc}")
    return destination


def encrypted_downloader(private_key_path):
    def _download(url, destination, kind="video"):
        return download_encrypted_file(url, destination, kind, private_key_path)
    return _download


def default_output_dir(settings):
    if settings["output_dir"]:
        return Path(settings["output_dir"]).expanduser().resolve()
    return Path.cwd().resolve()


def default_output_path(settings, task_id, output_format, output_arg):
    fmt = output_format if output_format in OUTPUT_FORMATS else "mp4"
    if output_arg:
        p = Path(output_arg).expanduser()
        if p.suffix == "":
            p = p.with_name(p.name + "." + fmt)
        return p.resolve()
    return default_output_dir(settings) / f"aicc-video-{safe_name(task_id)}.{fmt}"


def record_file(directory, task_id):
    return Path(directory) / f"aicc-video-{safe_name(task_id)}.task.json"


def write_record(directory, task_id, model, payload, parameters, output_path, has_video_input, video_encrypt,
                 input_video_seconds=0.0, public_key_path="", private_key_path="", inputs=()):
    record = {
        "task_id": task_id,
        "model": model,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "parameters": parameters,
        "has_video_input": bool(has_video_input),
        "video_encrypt": bool(video_encrypt),
        "input_video_seconds": float(input_video_seconds or 0.0),
        "output_path": str(output_path),
        "input_paths": [str(item) for item in inputs],
    }
    if public_key_path:
        record["public_key_path"] = str(public_key_path)
    if private_key_path:
        record["private_key_path"] = str(private_key_path)
    prompt = next((item.get("text") for item in payload.get("content", []) if item.get("type") == "text"), None)
    if prompt:
        record["prompt_preview"] = prompt[:80]
    path = record_file(directory, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return path


def find_record(task_id, settings, extra_dirs=()):
    directories = [default_output_dir(settings), Path.cwd()] + list(extra_dirs)
    seen = set()
    for directory in directories:
        directory = Path(directory).expanduser().resolve()
        if directory in seen:
            continue
        seen.add(directory)
        path = record_file(directory, task_id)
        if path.is_file():
            try:
                record = json.loads(path.read_text(encoding="utf-8-sig"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                continue
            if isinstance(record, dict) and record.get("task_id") == task_id:
                return record
    return None


def resume_context(args, settings):
    """返回任务上下文 dict（优先使用任务记录里的信息：model、输出路径、参数、加密开关与密钥路径、输入视频时长等）。"""
    extra_dirs = [Path(args.output).expanduser().resolve().parent] if args.output else []
    record = find_record(args.task_id, settings, extra_dirs)
    if record:
        model = record.get("model") or settings["model"]
        if model not in MODELS:
            raise AiccVideoError(f"任务记录里的 model 无效：{model!r}")
        params = record.get("parameters")
        if not isinstance(params, dict):
            params = {}
        has_video_input = bool(record.get("has_video_input"))
        record_video_encrypt = record.get("video_encrypt")
        if not isinstance(record_video_encrypt, bool):
            record_video_encrypt = None
        record_inputs = record.get("input_paths") if isinstance(record.get("input_paths"), list) else []
        record_inputs = [item for item in record_inputs if isinstance(item, str) and item]
        record_input_seconds = record.get("input_video_seconds")
        if isinstance(record_input_seconds, bool) or not isinstance(record_input_seconds, (int, float)) or record_input_seconds < 0:
            record_input_seconds = 0.0
        if args.output:
            output_format = params.get("output_format") or settings["defaults"]["output_format"]
            if model == "doubao-seedance-2.0":
                output_format = "mp4"
            output_path = default_output_path(settings, args.task_id, output_format, args.output)
        elif isinstance(record.get("output_path"), str) and record["output_path"]:
            output_path = Path(record["output_path"])
        else:
            output_format = params.get("output_format") or settings["defaults"]["output_format"]
            if model == "doubao-seedance-2.0":
                output_format = "mp4"
            output_path = default_output_path(settings, args.task_id, output_format, None)
        return {
            "model": model,
            "output_path": output_path,
            "parameters": params,
            "has_video_input": has_video_input,
            "record_encrypted": record_video_encrypt,
            "record_found": True,
            "public_key_path": record.get("public_key_path") if isinstance(record.get("public_key_path"), str) else "",
            "private_key_path": record.get("private_key_path") if isinstance(record.get("private_key_path"), str) else "",
            "input_video_seconds": float(record_input_seconds),
            "input_paths": record_inputs,
        }
    log(f"未找到任务 {args.task_id} 的任务记录，使用 config.json 的 model 和默认输出路径（费用档位可能不准确）")
    model = settings["model"]
    output_format = settings["defaults"]["output_format"]
    if model == "doubao-seedance-2.0":
        output_format = "mp4"
    if args.output:
        output_path = default_output_path(settings, args.task_id, output_format, args.output)
    else:
        output_path = default_output_path(settings, args.task_id, output_format, None)
    return {
        "model": model,
        "output_path": output_path,
        "parameters": {},
        "has_video_input": False,
        "record_encrypted": None,
        "record_found": False,
        "public_key_path": "",
        "private_key_path": "",
        "input_video_seconds": 0.0,
        "input_paths": [],
    }


def resolve_resume_input_seconds(args, record_seconds):
    value = getattr(args, "input_video_seconds", None)
    if value is None:
        return float(record_seconds or 0.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise AiccVideoError(f"input_video_seconds 必须是 ≥ 0 的有限数（秒），当前为 {value!r}")
    return float(value)


def adjust_output_for_result(args, settings, record_found, task_id, result, output_path):
    if not isinstance(result, dict):
        return output_path
    output_format = result.get("output_format")
    if output_format not in OUTPUT_FORMATS:
        return output_path
    if args.output:
        raw = Path(args.output).expanduser()
        if raw.suffix == "":
            return default_output_path(settings, task_id, output_format, args.output)
        if raw.suffix.lower() != "." + output_format:
            raise AiccVideoError(
                f"--output 后缀 {raw.suffix!r} 与任务的实际 output_format={output_format} 不一致",
                status="succeeded",
                task_id=task_id,
            )
        return output_path
    if not record_found:
        return default_output_path(settings, task_id, output_format, None)
    return output_path


def downloader_for_result(result, encrypted, args, settings, download_fn, task_id,
                          record_public_key_path="", record_private_key_path=""):
    """任务响应带 encrypted_key 时说明视频是加密存储的：非加密模式也要改用私钥解密下载，避免把密文当视频保存。"""
    if encrypted or not isinstance(result, dict) or not result.get("encrypted_key"):
        return download_fn
    _enabled, _public, private_key_path = resolve_encryption(
        args, settings, True, record_public_key_path, record_private_key_path
    )
    if not private_key_path.is_file():
        detail = {"status": "succeeded", "task_id": task_id, "output": result}
        detail.update(task_error_detail(result))
        raise AiccVideoError(
            f"该任务是加密任务（响应带 encrypted_key），但当前找不到 RSA 私钥：{private_key_path}；请用 --video-encrypt "
            "并设置 public_key_path / private_key_path 为创建任务时的密钥对，再用 --task-id 重试下载",
            **detail,
        )
    log("检测到加密任务（响应带 encrypted_key），改用 RSA 私钥解密下载")
    return encrypted_downloader(private_key_path)


def input_paths(args):
    items = [args.config, getattr(args, "prompt_file", None), getattr(args, "first_frame", None), getattr(args, "last_frame", None)]
    items += list(getattr(args, "reference_image", None) or [])
    items += list(getattr(args, "reference_video", None) or [])
    items += list(getattr(args, "reference_audio", None) or [])
    paths = {}
    for item in items:
        if not item:
            continue
        lower = str(item).lower()
        if lower.startswith(("http://", "https://", "data:", "asset://")):
            continue
        paths.setdefault(Path(item).expanduser().resolve(), item)
    return paths


def last_frame_path_for(output_path):
    output_path = Path(output_path)
    return output_path.with_name(output_path.stem + "-last-frame.jpg")


def ensure_directory_possible(path, create=False):
    """提交前检查输出目录：父链不能是文件；create=True 时创建并探测可写性。"""
    path = Path(path).expanduser()
    if path.exists():
        if not path.is_dir():
            raise AiccVideoError(f"输出目录不是目录（是文件）：{path}")
    else:
        ancestor = path.parent
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if ancestor.exists() and not ancestor.is_dir():
            raise AiccVideoError(f"输出路径的父目录不是目录：{ancestor}")
    if not create:
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AiccVideoError(f"无法创建输出目录：{path}（{exc}）")
    probe = None
    try:
        fd, probe = tempfile.mkstemp(prefix=".aicc-video-write-test-", dir=str(path))
        os.close(fd)
    except OSError as exc:
        raise AiccVideoError(f"输出目录不可写：{path}（{exc}）")
    finally:
        if probe:
            try:
                os.unlink(probe)
            except OSError:
                pass


def prevalidate_output(args, parameters, settings, dry_run=False, output_format=None, extra_inputs=()):
    create = not dry_run
    inputs = input_paths(args)
    for item in extra_inputs or ():
        try:
            resolved = Path(item).expanduser().resolve()
        except (OSError, ValueError):
            continue
        inputs.setdefault(resolved, str(item))
    if output_format is None:
        output_format = parameters.get("output_format")
    if output_format not in OUTPUT_FORMATS:
        output_format = None
    if args.output:
        p = Path(args.output).expanduser()
        if str(args.output).endswith(("/", "\\")):
            raise AiccVideoError(f"--output 必须是视频文件路径，不能是目录：{args.output}")
        if p.exists() and p.is_dir():
            raise AiccVideoError(f"--output 是目录，请给出视频文件路径：{p}")
        if p.suffix == "" and output_format:
            p = p.with_name(p.name + "." + output_format)
        outputs = [p]
        if parameters.get("return_last_frame"):
            outputs.append(last_frame_path_for(p))
        for out in outputs:
            if out.resolve() in inputs:
                raise AiccVideoError(f"--output（或派生尾帧路径）不能指向输入文件：{inputs[out.resolve()]}")
        if p.suffix.lower() not in ("", ".mp4", ".mov"):
            raise AiccVideoError(f"--output 应以 .mp4 / .mov 结尾或省略后缀，当前为：{p}")
        if output_format and p.suffix and p.suffix.lower() != "." + output_format:
            raise AiccVideoError(
                f"--output 后缀 {p.suffix!r} 与 output_format={output_format} 不一致（doubao-seedance-2.0 固定 mp4；mov 仅 2.5 系列支持）"
            )
        ensure_directory_possible(p.parent, create=create)
    else:
        ensure_directory_possible(default_output_dir(settings), create=create)


def check_output_conflict(output_path, args, settings, parameters):
    inputs = input_paths(args)
    outputs = [Path(output_path).expanduser().resolve()]
    if parameters.get("return_last_frame"):
        outputs.append(last_frame_path_for(output_path).resolve())
    for out in outputs:
        if out in inputs:
            raise AiccVideoError(f"--output（或派生尾帧路径）不能指向输入文件：{inputs[out]}")


def finish_success(task_id, model, result, output_path, parameters, has_video_input, download_fn=None, warnings=None, input_video_seconds=0.0):
    download_fn = download_fn or download_file
    server_model = result.get("model")
    if isinstance(server_model, str) and server_model in MODELS:
        model = server_model
    content = result.get("content") or {}
    video_url = content.get("video_url")
    if not video_url:
        detail = {"status": "succeeded", "task_id": task_id, "output": result}
        detail.update(task_error_detail(result))
        raise AiccVideoError("任务已成功但响应里没有 content.video_url", **detail)
    try:
        saved = download_fn(video_url, output_path)
    except AiccVideoError as exc:
        detail = {"status": "succeeded", "task_id": task_id, "output": result, "video_url": video_url}
        detail.update(task_error_detail(result))
        raise AiccVideoError(exc.message, **detail)
    usage = result.get("usage")
    resolution = str(result.get("resolution") or parameters.get("resolution") or "").lower() or None
    ratio = str(result.get("ratio") or parameters.get("ratio") or "adaptive").lower()
    actual_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    summary = {
        "ok": True,
        "status": "succeeded",
        "task_id": task_id,
        "model": model,
        "output_path": str(saved),
        "video_url": video_url,
        "usage": usage,
        "parameters": parameters,
        "warnings": list(warnings or []),
    }
    actual = {key: result[key] for key in ("resolution", "ratio", "duration", "framespersecond", "seed") if key in result}
    if actual:
        summary["actual"] = actual
    cost_estimate = build_cost_estimate(
        model,
        resolution,
        ratio,
        result.get("duration"),
        has_video_input,
        actual_tokens=actual_tokens,
        input_video_seconds=input_video_seconds,
    )
    if cost_estimate:
        summary["cost_estimate"] = cost_estimate
    last_frame_url = content.get("last_frame_url")
    if last_frame_url:
        summary["last_frame_url"] = last_frame_url
        try:
            summary["last_frame_path"] = str(download_fn(last_frame_url, last_frame_path_for(saved), kind="image"))
        except Exception as exc:
            message = exc.message if isinstance(exc, AiccVideoError) else str(exc)
            log(f"尾帧图片下载失败（不影响视频）：{message}")
    emit(summary)
    log(f"视频已保存：{saved}")
    return 0


def run_generate(args):
    validate_poll_arguments(args.poll_interval, args.max_wait)
    settings = resolve_settings(load_config(args.config))
    timeout = resolve_timeout(settings, args.timeout)

    if args.task_id is not None:
        args.task_id = validate_task_id(args.task_id)
        if args.dry_run:
            raise AiccVideoError("--dry-run 不能和 --task-id 一起用")
        require_api_key(settings)
        ctx = resume_context(args, settings)
        model = ctx["model"]
        prevalidate_output(args, ctx["parameters"], settings, dry_run=False, extra_inputs=ctx["input_paths"])
        encrypted, public_key_path, private_key_path = resolve_encryption(
            args, settings, ctx["record_encrypted"], ctx["public_key_path"], ctx["private_key_path"]
        )
        warn_if_encrypted_flash(encrypted, model)
        if encrypted:
            client = create_encrypted_client(
                settings, model, public_key_path, private_key_path, allow_generate_keys=False, timeout=timeout
            )
            query_fn = lambda tid, t: encrypted_query(client, tid, t)
            download_fn = encrypted_downloader(private_key_path)
        else:
            query_fn = lambda tid, t: query_task(settings, tid, timeout=t)
            download_fn = None
        log(f"续查任务 {args.task_id}（不重新提交{'，加密调用' if encrypted else ''}）")
        result = poll_task(query_fn, args.task_id, args.poll_interval, args.max_wait, timeout)
        output_path = adjust_output_for_result(args, settings, ctx["record_found"], args.task_id, result, ctx["output_path"])
        download_fn = downloader_for_result(
            result, encrypted, args, settings, download_fn, args.task_id,
            ctx["public_key_path"], ctx["private_key_path"],
        )
        input_seconds = resolve_resume_input_seconds(args, ctx["input_video_seconds"])
        return finish_success(
            args.task_id, model, result, output_path, ctx["parameters"], ctx["has_video_input"], download_fn,
            input_video_seconds=input_seconds,
        )

    model = validate_model(args.model if args.model is not None else settings["model"])
    if not args.dry_run:
        require_api_key(settings)
    draft_record = None
    if args.draft_task is not None and args.draft_task.strip():
        draft_record = find_record(args.draft_task.strip(), settings)
        if not (isinstance(draft_record, dict) and isinstance(draft_record.get("parameters"), dict)):
            draft_record = None
    warnings = []
    payload, parameters, has_video_input = build_payload(
        model, args, settings["defaults"], warnings,
        inherited=draft_record["parameters"] if draft_record else None,
    )
    input_video_seconds = resolve_input_video_seconds(args, settings["defaults"])
    effective_parameters = dict(parameters)
    cost_has_video_input = has_video_input
    if draft_record is not None:
        inherited_parameters = {
            key: value for key, value in draft_record["parameters"].items()
            if key not in ("draft", "draft_task")
        }
        effective_parameters = dict(inherited_parameters)
        effective_parameters.update(parameters)
        cost_has_video_input = bool(draft_record.get("has_video_input")) or has_video_input
        inherited_input_seconds = draft_record.get("input_video_seconds")
        if (
            getattr(args, "input_video_seconds", None) is None
            and isinstance(inherited_input_seconds, (int, float))
            and not isinstance(inherited_input_seconds, bool)
            and inherited_input_seconds > 0
        ):
            input_video_seconds = float(inherited_input_seconds)
    output_format_hint = effective_parameters.get("output_format") or (
        "mp4" if model == "doubao-seedance-2.0" else None
    )
    prevalidate_output(args, effective_parameters, settings, dry_run=args.dry_run, output_format=output_format_hint)
    encrypted, public_key_path, private_key_path = resolve_encryption(args, settings)
    warn_if_encrypted_flash(encrypted, model, warnings)

    if args.dry_run:
        url = settings["base_url"] + TASKS_PATH
        headers = auth_headers(settings, mask_key=True, has_video_input=has_video_input)
        if encrypted:
            url = sdk_base_url(settings["base_url"]) + "/contents/generations/tasks"
            headers.update({
                "Enable-TOS-Content-Result-Encryption": "true",
                "X-Encryption-Algorithm": ENCRYPT_ALGORITHM,
                "PK": "<RSA 公钥 PEM 的 base64，请求时由 SDK 填入>",
            })
        dry = {
            "ok": True,
            "dry_run": True,
            "video_encrypt": encrypted,
            "request": {
                "method": "POST",
                "url": url,
                "headers": headers,
                "body": mask_body_for_display(payload),
            },
            "warnings": warnings,
        }
        if encrypted:
            dry["request"]["transport"] = "official maas_seedance SDK（含机密通道；加密头由 SDK 在请求时加入）"
            dry["encryption"] = {
                "public_key_path": str(public_key_path),
                "private_key_path": str(private_key_path),
            }
        if args.draft_task is not None and draft_record is None:
            cost_estimate = {
                "incomplete": True,
                "basis": "draft_task_record_missing",
                "note": (
                    "参数继承自样片任务，但本地找不到该样片的任务记录：无法准确估算费用和继承参数；"
                    "请显式传 --resolution / --ratio / --duration，或在样片任务所在目录重试"
                ),
            }
        else:
            if draft_record is not None:
                dry["draft_task_inherited"] = {
                    key: value for key, value in draft_record["parameters"].items()
                    if key not in ("draft", "draft_task")
                }
                dry["draft_task_note"] = (
                    "未在请求体中显式传入的参数继承自样片任务记录（draft_task_inherited）；"
                    "显式传入的参数以 request.body 为准"
                )
            cost_estimate = build_cost_estimate(
                model,
                effective_parameters.get("resolution") or settings["defaults"]["resolution"],
                effective_parameters.get("ratio") or settings["defaults"]["ratio"],
                effective_parameters.get("duration", settings["defaults"]["duration"]),
                cost_has_video_input,
                input_video_seconds=input_video_seconds,
            )
        if cost_estimate:
            dry["cost_estimate"] = cost_estimate
        emit(dry)
        return 0

    if encrypted:
        client = create_encrypted_client(
            settings, model, public_key_path, private_key_path, allow_generate_keys=True, timeout=timeout
        )
        task_id = encrypted_create(client, payload)
        query_fn = lambda tid, t: encrypted_query(client, tid, t)
        download_fn = encrypted_downloader(private_key_path)
    else:
        task_id, _created = create_task(settings, payload, timeout)
        query_fn = lambda tid, t: query_task(settings, tid, timeout=t)
        download_fn = None
    log(f"已提交，task_id={task_id}")
    output_format = effective_parameters.get("output_format", "mp4")
    output_path = default_output_path(settings, task_id, output_format, args.output)
    try:
        check_output_conflict(output_path, args, settings, effective_parameters)
    except AiccVideoError as exc:
        detail = dict(exc.detail)
        detail["task_id"] = task_id
        raise AiccVideoError(exc.message, **detail)
    try:
        record = write_record(
            default_output_dir(settings), task_id, model, payload, effective_parameters, output_path,
            cost_has_video_input, encrypted,
            input_video_seconds=input_video_seconds,
            public_key_path=str(public_key_path) if encrypted else "",
            private_key_path=str(private_key_path) if encrypted else "",
            inputs=list(input_paths(args).keys()),
        )
        log(f"任务记录：{record}")
    except OSError as exc:
        log(f"警告：任务记录写入失败（{exc}）。请记下 task_id={task_id}，之后可用 --task-id {task_id} 续查")
    result = poll_task(query_fn, task_id, args.poll_interval, args.max_wait, timeout)
    return finish_success(
        task_id, model, result, output_path, effective_parameters, cost_has_video_input, download_fn,
        warnings=warnings, input_video_seconds=input_video_seconds,
    )


def run_query(args):
    validate_poll_arguments(args.poll_interval, args.max_wait)
    settings = resolve_settings(load_config(args.config))
    timeout = resolve_timeout(settings, args.timeout)
    require_api_key(settings)
    args.task_id = validate_task_id(args.task_id)
    ctx = resume_context(args, settings)
    model = ctx["model"]
    prevalidate_output(args, ctx["parameters"], settings, dry_run=False, extra_inputs=ctx["input_paths"])
    encrypted, public_key_path, private_key_path = resolve_encryption(
        args, settings, ctx["record_encrypted"], ctx["public_key_path"], ctx["private_key_path"]
    )
    warn_if_encrypted_flash(encrypted, model)
    if encrypted:
        client = create_encrypted_client(
            settings, model, public_key_path, private_key_path, allow_generate_keys=False, timeout=timeout
        )
        query_fn = lambda tid, t: encrypted_query(client, tid, t)
        download_fn = encrypted_downloader(private_key_path)
    else:
        query_fn = lambda tid, t: query_task(settings, tid, timeout=t)
        download_fn = None
    input_seconds = resolve_resume_input_seconds(args, ctx["input_video_seconds"])
    if args.wait:
        result = poll_task(query_fn, args.task_id, args.poll_interval, args.max_wait, timeout)
        output_path = adjust_output_for_result(args, settings, ctx["record_found"], args.task_id, result, ctx["output_path"])
        download_fn = downloader_for_result(
            result, encrypted, args, settings, download_fn, args.task_id,
            ctx["public_key_path"], ctx["private_key_path"],
        )
        return finish_success(
            args.task_id, model, result, output_path, ctx["parameters"], ctx["has_video_input"], download_fn,
            input_video_seconds=input_seconds,
        )
    try:
        result = query_fn(args.task_id, timeout)
    except Exception as exc:
        if isinstance(exc, AiccVideoError):
            message, detail = exc.message, dict(exc.detail)
        else:
            message, detail = str(exc), {}
        detail.update(task_id=args.task_id)
        raise AiccVideoError(f"{message}（任务 {args.task_id}：用 --task-id 续查）", **detail)
    status = str(result.get("status") or "unknown").lower()
    log(f"任务 {args.task_id} 状态：{status}")
    if status == "succeeded":
        output_path = adjust_output_for_result(args, settings, ctx["record_found"], args.task_id, result, ctx["output_path"])
        download_fn = downloader_for_result(
            result, encrypted, args, settings, download_fn, args.task_id,
            ctx["public_key_path"], ctx["private_key_path"],
        )
        return finish_success(
            args.task_id, model, result, output_path, ctx["parameters"], ctx["has_video_input"], download_fn,
            input_video_seconds=input_seconds,
        )
    if status in ("queued", "running"):
        emit({
            "ok": True,
            "status": status,
            "task_id": args.task_id,
            "model": result.get("model") or model,
            "output": result,
        })
        return 0
    detail = task_error_detail(result)
    detail.update(status=status, task_id=args.task_id, output=result)
    raise AiccVideoError(f"任务 {args.task_id} 未成功，状态 {status}", **detail)


def build_parser():
    parser = JsonArgumentParser(
        prog="aicc_video.py",
        description="AICC-Doubao-Seedance（移动云 MoMA）视频生成工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="提交视频生成任务，轮询到完成后下载（--task-id 可续查已有任务）")
    gen.add_argument("--prompt", help="提示词文本（与 --prompt-file 二选一）")
    gen.add_argument("--prompt-file", help="提示词 Markdown 文件路径（UTF-8）")
    gen.add_argument("--first-frame", help="首帧图片：本地路径、http(s) URL、asset:// 或 data: URI")
    gen.add_argument("--last-frame", help="尾帧图片（需同时给 --first-frame）：本地路径、http(s) URL、asset:// 或 data: URI")
    gen.add_argument("--reference-image", action="append", default=[], help="参考图（可重复）：本地路径、http(s) URL、asset:// 或 data: URI；与首帧/尾帧互斥")
    gen.add_argument("--reference-video", action="append", default=[], help="参考视频（可重复）：仅 http(s) URL 或 asset://；与首帧/尾帧互斥")
    gen.add_argument("--reference-audio", action="append", default=[], help="参考音频（可重复）：本地路径、http(s) URL、asset:// 或 data: URI；与首帧/尾帧互斥")
    gen.add_argument("--draft-task", help="Draft 样片任务 ID（仅 doubao-seedance-2.5）：基于样片生成正式视频")
    gen.add_argument("--model", help="doubao-seedance-2.5 / doubao-seedance-2.5-flash / doubao-seedance-2.0（默认取 config.json）")
    gen.add_argument("--resolution", help="480p / 720p / 1080p / 4k（受模型支持范围限制）")
    gen.add_argument("--ratio", help="adaptive / 16:9 / 4:3 / 1:1 / 3:4 / 9:16 / 21:9")
    gen.add_argument("--duration", type=int, help="整数秒，或 -1（智能时长）；2.0 为 4–15，2.5 系列为 4–30")
    gen.add_argument("--generate-audio", dest="generate_audio", action="store_true", default=None, help="生成有声视频（默认开）")
    gen.add_argument("--no-generate-audio", dest="generate_audio", action="store_false", help="生成无声视频")
    gen.add_argument("--watermark", dest="watermark", action="store_true", default=None, help="添加“AI 生成”水印（默认关）")
    gen.add_argument("--no-watermark", dest="watermark", action="store_false", help="不添加水印")
    gen.add_argument("--return-last-frame", dest="return_last_frame", action="store_true", default=None, help="同时返回尾帧图（JPEG）")
    gen.add_argument("--no-return-last-frame", dest="return_last_frame", action="store_false", help="不返回尾帧图（默认）")
    gen.add_argument("--output-format", help="mp4 / mov（mov 仅 2.5 系列支持）")
    gen.add_argument("--draft", dest="draft", action="store_true", default=None, help="样片模式：生成 480p 预览视频（仅 doubao-seedance-2.5）")
    gen.add_argument("--no-draft", dest="draft", action="store_false", help="不开启样片模式（默认）")
    gen.add_argument("--task-type", help="auto / reference / edit / extend（omni_reference_task_type，仅 2.5 系列且带参考素材时发送）")
    gen.add_argument("--priority", type=int, help="执行优先级 0–9（默认 0，仅影响排队顺序）")
    gen.add_argument("--input-video-seconds", type=float,
                     help="输入视频总时长（秒），仅用于估算含视频输入任务的 token 费用（默认取 defaults.input_video_seconds；0=未提供）")
    gen.add_argument("--web-search", dest="web_search", action="store_true", default=None, help="开启联网搜索工具（增加时延与用量）")
    gen.add_argument("--no-web-search", dest="web_search", action="store_false", help="关闭联网搜索（默认）")
    gen.add_argument("--output", help="视频保存路径（默认 <output_dir 或当前目录>/aicc-video-<task_id>.<扩展名>）")
    gen.add_argument("--task-id", help="续查已有任务：不重新提交，只轮询并下载")
    gen.add_argument("--poll-interval", type=float, default=15.0, help="轮询间隔秒数（默认 15）")
    gen.add_argument("--max-wait", type=float, default=1800.0, help="最长等待秒数（默认 1800）")
    gen.add_argument("--timeout", type=float, help="创建/查询请求超时秒数（默认取 config.json 的 request_timeout）")
    gen.add_argument("--dry-run", action="store_true", help="只打印将发送的请求体，不提交")
    gen.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="配置文件路径（默认 skill 目录的 config.json）")

    qry = sub.add_parser("query", help="查询已有任务（成功即下载；--wait 轮询到完成再下载）")
    qry.add_argument("--task-id", required=True, help="创建任务时返回的 task_id")
    qry.add_argument("--wait", action="store_true", help="持续轮询直到完成并下载")
    qry.add_argument("--output", help="视频保存路径")
    qry.add_argument("--poll-interval", type=float, default=15.0)
    qry.add_argument("--max-wait", type=float, default=1800.0)
    qry.add_argument("--timeout", type=float)
    qry.add_argument("--input-video-seconds", type=float,
                     help="覆盖费用估算用的输入视频总时长（秒；默认取任务记录或 defaults.input_video_seconds）")
    qry.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))

    for subparser in (gen, qry):
        subparser.add_argument("--video-encrypt", dest="video_encrypt", action="store_true", default=None,
                               help="加密调用：用官方 maas_seedance SDK（视频加密存储；需安装 SDK 和 RSA 密钥对）")
        subparser.add_argument("--no-video-encrypt", dest="video_encrypt", action="store_false",
                               help="非加密 REST 调用（默认取 config.json 的 video_encrypt）")
        subparser.add_argument("--public-key-path", help="RSA 公钥 PEM 路径（默认取 config 的 public_key_path；空则 skill 目录 keys/seedance_pub.pem）")
        subparser.add_argument("--private-key-path", help="RSA 私钥 PEM 路径（默认取 config 的 private_key_path；空则 skill 目录 keys/seedance_priv.pem）")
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
        if args.command == "generate":
            return run_generate(args)
        return run_query(args)
    except AiccVideoError as exc:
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
