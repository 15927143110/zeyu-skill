#!/usr/bin/env python3
# coding=utf-8
"""HappyWan（移动云 MoMA）视频生成命令行工具，仅依赖 Python 3 标准库。"""

import argparse
import base64
import http.client
import json
import math
import re
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = SKILL_ROOT / "config.json"

CREATE_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
TASK_PATH = "/api/v1/tasks/"

MODELS = ("qwen/happywan", "qwen/happywan-prime")
RESOLUTIONS = ("480P", "720P", "1080P")
RATIOS = ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
OUTPUT_FORMATS = ("mp4", "mov")
IMAGE_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".gif": "image/gif",
}
MAX_PROMPT_CHARS = 25000
PRICES_CNY_PER_SECOND = {"480P": 0.3, "720P": 0.6, "1080P": 1.2}
MIN_DURATION_SECONDS = 2
MAX_DURATION_SECONDS = 45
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
MAX_IMAGE_BYTES = 30 * 1024 * 1024
AUDIO_MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
}
MAX_AUDIO_BYTES = 15 * 1024 * 1024
ALLOWED_CONTENT_TYPES = ("application/octet-stream", "binary/octet-stream", "application/mp4", "application/quicktime")
MAX_REFERENCE_IMAGES = 50
MAX_REFERENCE_VIDEOS = 10
MAX_REFERENCE_AUDIOS = 10
MAX_CONSECUTIVE_QUERY_ERRORS = 3
DEFAULT_SERVICE_VERSION = "2.8.1"
BUILTIN_DEFAULTS = {
    "resolution": "720P",
    "ratio": "adaptive",
    "duration": -1,
    "audio": True,
    "output_format": "mp4",
    "watermark": False,
    "return_last_frame": False,
}


class HappyWanError(Exception):
    def __init__(self, message, **detail):
        super().__init__(message)
        self.message = message
        self.detail = detail


class JsonArgumentParser(argparse.ArgumentParser):
    """参数解析错误也走 JSON 输出，而不是 argparse 默认的 stderr + 退出码 2。"""

    def error(self, message):
        raise HappyWanError(f"参数错误：{message}")


_SECRETS = []


def redact(text):
    for secret in _SECRETS:
        text = text.replace(secret, "***")
    return text


def log(message):
    print(f"[happywan] {redact(message)}", file=sys.stderr, flush=True)


def emit(obj):
    print(redact(json.dumps(obj, ensure_ascii=False, indent=2)), flush=True)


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


def safe_name(value):
    """把 task_id 等外部值清洗成安全的文件名片段。"""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(value))


def load_config(path):
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise HappyWanError(f"找不到配置文件：{config_path}（若尚无配置，请先复制 skill 目录下的 config.example.json 为 config.json 并填写 api_key）")
    try:
        text = config_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise HappyWanError(f"配置文件不是 UTF-8 编码：{config_path}（请另存为 UTF-8 后再试）")
    except OSError as exc:
        raise HappyWanError(f"读取配置文件失败：{config_path}（{exc}）")
    try:
        config = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HappyWanError(f"配置文件不是合法 JSON：{config_path}（{exc}）")
    if not isinstance(config, dict):
        raise HappyWanError(f"配置文件顶层必须是 JSON 对象：{config_path}")
    return config


def resolve_settings(config):
    configured = config.get("defaults")
    if configured is None:
        configured = {}
    if not isinstance(configured, dict):
        raise HappyWanError("config.json 的 defaults 必须是 JSON 对象")
    defaults = dict(BUILTIN_DEFAULTS)
    for key in BUILTIN_DEFAULTS:
        if key in configured:
            defaults[key] = configured[key]
    model = str(config.get("model") or "qwen/happywan").strip()
    if model not in MODELS:
        raise HappyWanError(f"config.json 的 model 必须是 {' / '.join(MODELS)} 之一，当前为 {model!r}")
    base_url = str(config.get("base_url") or "https://moma.cmecloud.cn").strip().rstrip("/")
    if not base_url.lower().startswith(("http://", "https://")):
        raise HappyWanError(f"config.json 的 base_url 必须以 http:// 或 https:// 开头，当前为 {base_url!r}")
    service_version = config.get("service_version", DEFAULT_SERVICE_VERSION)
    if service_version is None:
        service_version = DEFAULT_SERVICE_VERSION
    if not isinstance(service_version, str):
        raise HappyWanError(f"config.json 的 service_version 必须是字符串，当前为 {service_version!r}")
    settings = {
        "api_key": str(config.get("api_key") or "").strip(),
        "model": model,
        "base_url": base_url,
        "service_version": service_version.strip(),
        "output_dir": str(config.get("output_dir") or "").strip(),
        "defaults": defaults,
    }
    if settings["api_key"] and settings["api_key"] not in _SECRETS:
        _SECRETS.append(settings["api_key"])
    return settings


def pick(value, defaults, key):
    return defaults[key] if value is None else value


def require_api_key(settings):
    if not settings["api_key"]:
        raise HappyWanError(
            "config.json 里缺少 api_key：请在 skill 根目录的 config.json 中填写 MoMA API Key（MoMA 控制台 → API Key 管理）"
        )


def validate_poll_arguments(poll_interval, max_wait):
    if not math.isfinite(poll_interval) or poll_interval <= 0:
        raise HappyWanError(f"--poll-interval 必须是大于 0 的有限数，当前为 {poll_interval}")
    if not math.isfinite(max_wait) or max_wait < 0:
        raise HappyWanError(f"--max-wait 必须是 ≥ 0 的有限数，当前为 {max_wait}")


def read_prompt(args):
    if args.prompt is not None and args.prompt_file is not None:
        raise HappyWanError("--prompt 与 --prompt-file 只能二选一")
    if args.prompt_file is not None:
        path = Path(args.prompt_file).expanduser()
        if not path.is_file():
            raise HappyWanError(f"找不到提示词文件：{path}")
        try:
            raw = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raise HappyWanError(f"提示词文件不是 UTF-8 编码：{path}（请另存为 UTF-8 后再试）")
        except OSError as exc:
            raise HappyWanError(f"读取提示词文件失败：{path}（{exc}）")
        text = raw.replace("\r\n", "\n").strip()
    elif args.prompt is not None:
        text = args.prompt.strip()
    else:
        return None
    if not text:
        raise HappyWanError("提示词为空")
    if len(text) > MAX_PROMPT_CHARS:
        raise HappyWanError(f"提示词共 {len(text)} 个字符，超过上限 {MAX_PROMPT_CHARS}")
    return text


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


def add_content_warnings(prompt, duration, audio_enabled, image_count, ref_videos, ref_audios, warnings):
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
    limit = MAX_DURATION_SECONDS if duration == -1 else duration
    if speech_seconds > limit:
        if duration == -1:
            add(
                f"提示词里的台词/旁白约需 {speech_seconds:.1f} 秒（经验估算：中文 4 字/秒、英文 2.5 词/秒），"
                f"超过最大时长 {MAX_DURATION_SECONDS} 秒：需要删减台词或拆成多条视频"
            )
        else:
            add(
                f"提示词里的台词/旁白约需 {speech_seconds:.1f} 秒（经验估算：中文 4 字/秒、英文 2.5 词/秒），超过所选时长 {duration} 秒："
                "建议加大 --duration、删减台词，或拆成多条视频"
            )
    if not audio_enabled and (dialogue or has_audio_cue(prompt)):
        add("提示词包含台词/旁白等声音内容，但音频已关闭（--no-audio），成片不会有人声")
    timeline_max = extract_timeline_max_seconds(prompt)
    if duration != -1 and timeline_max > duration:
        add(
            f"提示词时间轴写到约 {timeline_max:g} 秒，超过所选时长 {duration} 秒：建议加大 --duration，或删减分镜、拆成多条视频"
        )
    if timeline_max > MAX_DURATION_SECONDS:
        add(f"提示词内容约需 {timeline_max:g} 秒，超过最大时长 {MAX_DURATION_SECONDS} 秒：需要拆成多条视频")
    shots = len(SHOT_RE.findall(prompt))
    if shots >= 2 and shots * 2 > limit:
        if duration == -1:
            add(
                f"提示词提到 {shots} 个镜头，至少约需 {shots * 2} 秒（经验估算：每个镜头约 2 秒），"
                f"超过最大时长 {MAX_DURATION_SECONDS} 秒：需要删减镜头或拆成多条视频"
            )
        else:
            add(
                f"提示词提到 {shots} 个镜头，至少约需 {shots * 2} 秒（经验估算：每个镜头约 2 秒），超过所选时长 {duration} 秒："
                "建议加大 --duration 或合并镜头"
            )
    add_reference_warnings(prompt, image_count, ref_videos, ref_audios, warnings)


def image_to_data_uri(value):
    value = value.strip()
    lower = value.lower()
    if lower.startswith(("http://", "https://", "data:")):
        return value
    path = Path(value).expanduser()
    if not path.is_file():
        raise HappyWanError(f"找不到图片文件：{path}")
    mime = IMAGE_MIME.get(path.suffix.lower())
    if not mime:
        raise HappyWanError(f"不支持的图片格式 {path.suffix!r}：{path}（支持 JPEG/PNG/BMP/WEBP/HEIC/HEIF/TIFF/GIF）")
    try:
        size = path.stat().st_size
        if size > MAX_IMAGE_BYTES:
            raise HappyWanError(f"图片超过 30 MB：{path}（{size} 字节）")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as exc:
        raise HappyWanError(f"读取图片失败：{path}（{exc}）")
    return f"data:{mime};base64,{encoded}"



def audio_to_data_uri(value):
    value = value.strip()
    lower = value.lower()
    if lower.startswith(("http://", "https://", "data:")):
        return value
    path = Path(value).expanduser()
    if not path.is_file():
        raise HappyWanError(f"找不到音频文件：{path}")
    mime = AUDIO_MIME.get(path.suffix.lower())
    if not mime:
        raise HappyWanError(f"不支持的音频格式 {path.suffix!r}：{path}（支持 MP3/WAV）")
    try:
        size = path.stat().st_size
        if size > MAX_AUDIO_BYTES:
            raise HappyWanError(f"音频超过 15 MB：{path}（{size} 字节）")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as exc:
        raise HappyWanError(f"读取音频失败：{path}（{exc}）")
    return f"data:{mime};base64,{encoded}"


def reference_video_url(value):
    value = value.strip()
    if not value.lower().startswith(("http://", "https://")):
        raise HappyWanError(f"参考视频只支持公网 http(s) URL（接口不接受本地视频或 Base64）：{value}")
    return value


def validate_parameters(parameters):
    if parameters["resolution"] not in RESOLUTIONS:
        raise HappyWanError(f"resolution 必须是 {' / '.join(RESOLUTIONS)} 之一，当前为 {parameters['resolution']!r}")
    if parameters["ratio"] not in RATIOS:
        raise HappyWanError(f"ratio 必须是 {' / '.join(RATIOS)} 之一，当前为 {parameters['ratio']!r}")
    duration = parameters["duration"]
    if isinstance(duration, bool) or not isinstance(duration, int) or (
        duration != -1 and not MIN_DURATION_SECONDS <= duration <= MAX_DURATION_SECONDS
    ):
        raise HappyWanError(
            f"duration 必须是 -1 或 {MIN_DURATION_SECONDS}–{MAX_DURATION_SECONDS} 的整数（秒），当前为 {duration!r}"
        )
    if not isinstance(parameters["audio"], bool):
        raise HappyWanError(f"audio 必须是 true / false，当前为 {parameters['audio']!r}")
    if not isinstance(parameters["watermark"], bool):
        raise HappyWanError(f"watermark 必须是 true / false，当前为 {parameters['watermark']!r}")
    if not isinstance(parameters["return_last_frame"], bool):
        raise HappyWanError(f"return_last_frame 必须是 true / false，当前为 {parameters['return_last_frame']!r}")
    if parameters["output_format"] not in OUTPUT_FORMATS:
        raise HappyWanError(f"output_format 必须是 {' / '.join(OUTPUT_FORMATS)} 之一，当前为 {parameters['output_format']!r}")


def build_payload(model, args, defaults, warnings):
    ref_images = args.reference_image or []
    ref_videos = args.reference_video or []
    ref_audios = args.reference_audio or []
    has_reference = bool(ref_images or ref_videos or ref_audios)
    has_frame = args.first_frame is not None or args.last_frame is not None
    if has_reference and has_frame:
        raise HappyWanError(
            "首帧/尾帧（--first-frame / --last-frame）不能和参考素材（--reference-image / --reference-video / --reference-audio）混用："
            "要参考图/声纹请只用 reference_* 素材，要锁定首帧请只用首帧/尾帧"
        )
    if len(ref_images) > MAX_REFERENCE_IMAGES:
        raise HappyWanError(f"reference_image 最多 {MAX_REFERENCE_IMAGES} 张，当前 {len(ref_images)}")
    if len(ref_videos) > MAX_REFERENCE_VIDEOS:
        raise HappyWanError(f"reference_video 最多 {MAX_REFERENCE_VIDEOS} 段，当前 {len(ref_videos)}")
    if len(ref_audios) > MAX_REFERENCE_AUDIOS:
        raise HappyWanError(f"reference_audio 最多 {MAX_REFERENCE_AUDIOS} 段，当前 {len(ref_audios)}")

    parameters = {
        "reference_task_type": "reference" if has_reference else "auto",
        "resolution": pick(args.resolution, defaults, "resolution"),
        "ratio": pick(args.ratio, defaults, "ratio"),
        "duration": pick(args.duration, defaults, "duration"),
        "audio": pick(args.audio, defaults, "audio"),
        "watermark": pick(args.watermark, defaults, "watermark"),
        "return_last_frame": pick(args.return_last_frame, defaults, "return_last_frame"),
        "output_format": pick(args.output_format, defaults, "output_format"),
    }
    validate_parameters(parameters)
    prompt = read_prompt(args)
    frame_count = int(args.first_frame is not None) + int(args.last_frame is not None)
    add_content_warnings(
        prompt, parameters["duration"], parameters["audio"], len(ref_images) + frame_count,
        ref_videos, ref_audios, warnings,
    )
    media = []
    if args.first_frame is not None:
        media.append({"type": "first_frame", "url": image_to_data_uri(args.first_frame)})
    if args.last_frame is not None:
        media.append({"type": "last_frame", "url": image_to_data_uri(args.last_frame)})
    for value in ref_images:
        media.append({"type": "reference_image", "url": image_to_data_uri(value)})
    for value in ref_videos:
        media.append({"type": "reference_video", "url": reference_video_url(value)})
    for value in ref_audios:
        media.append({"type": "reference_audio", "url": audio_to_data_uri(value)})
    if prompt is None and not media:
        raise HappyWanError("至少要提供提示词（--prompt / --prompt-file）或素材（--first-frame / --last-frame / --reference-image / --reference-video / --reference-audio）之一")
    input_obj = {}
    if prompt is not None:
        input_obj["prompt"] = prompt
    if media:
        input_obj["media"] = media
    return {"model": model, "input": input_obj, "parameters": parameters}


def build_cost_estimate(resolution, duration, actual_seconds=None):
    unit = PRICES_CNY_PER_SECOND.get(str(resolution).upper()) if resolution else None
    if unit is None:
        return None
    if actual_seconds is not None:
        try:
            seconds = float(actual_seconds)
        except (TypeError, ValueError):
            seconds = None
        if seconds is not None and math.isfinite(seconds) and seconds >= 0:
            return {
                "resolution": str(resolution).upper(),
                "unit_price_cny_per_second": unit,
                "duration_seconds": seconds,
                "cny": round(unit * seconds, 2),
                "basis": "usage.output_video_duration",
            }
    if duration == -1:
        return {
            "resolution": str(resolution).upper(),
            "unit_price_cny_per_second": unit,
            "duration_seconds": -1,
            "cny_min": round(unit * MIN_DURATION_SECONDS, 2),
            "cny_max": round(unit * MAX_DURATION_SECONDS, 2),
            "note": f"duration=-1 为智能时长（{MIN_DURATION_SECONDS}–{MAX_DURATION_SECONDS} 秒），按实际输出秒数计费",
        }
    if isinstance(duration, bool) or not isinstance(duration, int) or duration < 0:
        return None
    return {
        "resolution": str(resolution).upper(),
        "unit_price_cny_per_second": unit,
        "duration_seconds": duration,
        "cny": round(unit * duration, 2),
    }


def mask_body_for_display(payload):
    shown = json.loads(json.dumps(payload))
    for item in shown.get("input", {}).get("media", []):
        url = item.get("url", "")
        if url.startswith("data:"):
            header = url.split(",", 1)[0]
            item["url"] = f"{header},<base64 {len(url)} 字符已省略>"
    return shown


def create_headers(settings, mask_key=False):
    if mask_key:
        auth = "Bearer <API_KEY 已隐藏>" if settings["api_key"] else "Bearer <未配置 api_key>"
    else:
        auth = f"Bearer {settings['api_key']}"
    headers = {
        "Authorization": auth,
        "Content-Type": "application/json",
        "X-DashScope-Async": "enable",
    }
    if settings["service_version"]:
        headers["service-version"] = settings["service_version"]
    return headers


def query_headers(settings, model):
    headers = {
        "Authorization": f"Bearer {settings['api_key']}",
        "X-Model-Name": model,
    }
    if settings["service_version"]:
        headers["service-version"] = settings["service_version"]
    return headers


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
        raise HappyWanError(f"HTTP {exc.code}：{raw[:500]}", http_status=exc.code, response_body=raw[:2000])
    except (URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
        raise HappyWanError(f"请求失败：{exc}")
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        raise HappyWanError(f"响应不是合法 JSON：{raw[:500]}", response_body=raw[:2000])
    if not isinstance(result, dict):
        raise HappyWanError(f"响应不是 JSON 对象：{raw[:500]}", response_body=raw[:2000])
    return result


def create_task(settings, payload):
    url = settings["base_url"] + CREATE_PATH
    log(f"提交任务：{url} model={payload['model']}")
    result = http_json("POST", url, create_headers(settings), payload)
    output = result.get("output") or {}
    task_id = output.get("task_id")
    if not task_id:
        raise HappyWanError("创建响应里没有 output.task_id", response=result)
    return task_id, result


def query_task(settings, task_id, model, timeout=60):
    url = settings["base_url"] + TASK_PATH + quote(task_id, safe="")
    return http_json("GET", url, query_headers(settings, model), timeout=timeout)


def poll_task(settings, task_id, model, poll_interval, max_wait):
    deadline = time.monotonic() + max_wait
    attempt = 0
    consecutive_errors = 0
    while True:
        if attempt > 0 and time.monotonic() >= deadline:
            raise HappyWanError(
                f"等待超过 {int(max_wait)} 秒任务仍未完成，任务可能还在跑：用 --task-id {task_id} 续查",
                status="TIMEOUT",
                task_id=task_id,
            )
        attempt += 1
        remaining = deadline - time.monotonic()
        query_timeout = max(1.0, min(60.0, remaining))
        try:
            result = query_task(settings, task_id, model, timeout=query_timeout)
        except Exception as exc:
            if isinstance(exc, HappyWanError):
                err_message, err_detail = exc.message, dict(exc.detail)
            else:
                err_message, err_detail = str(exc), {}
            http_status = err_detail.get("http_status")
            if http_status is not None and http_status != 429 and http_status < 500:
                detail = dict(err_detail)
                detail.update(status="POLL_ERROR", task_id=task_id)
                raise HappyWanError(f"查询任务 {task_id} 失败（HTTP {http_status}）：{err_message}", **detail)
            consecutive_errors += 1
            log(f"查询任务 {task_id} 失败（第 {consecutive_errors}/{MAX_CONSECUTIVE_QUERY_ERRORS} 次）：{err_message}")
            if consecutive_errors >= MAX_CONSECUTIVE_QUERY_ERRORS:
                detail = dict(err_detail)
                detail.update(status="POLL_ERROR", task_id=task_id)
                raise HappyWanError(
                    f"连续 {consecutive_errors} 次查询失败：{err_message}。任务可能还在跑：用 --task-id {task_id} 续查",
                    **detail,
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HappyWanError(
                    f"等待超过 {int(max_wait)} 秒任务仍未完成，任务可能还在跑：用 --task-id {task_id} 续查",
                    status="TIMEOUT",
                    task_id=task_id,
                )
            time.sleep(min(poll_interval, remaining))
            continue
        consecutive_errors = 0
        output = result.get("output") or {}
        status = output.get("task_status") or "UNKNOWN"
        log(f"任务 {task_id} 状态：{status}（第 {attempt} 次查询）")
        if status == "SUCCEEDED":
            return result
        if status not in ("PENDING", "RUNNING"):
            raise HappyWanError(
                f"任务 {task_id} 未成功，状态 {status}",
                status=status,
                task_id=task_id,
                output=output,
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HappyWanError(
                f"等待超过 {int(max_wait)} 秒任务仍未完成，任务可能还在跑：用 --task-id {task_id} 续查",
                status="TIMEOUT",
                task_id=task_id,
            )
        time.sleep(min(poll_interval, remaining))


def download_file(url, destination, kind="video"):
    destination = Path(destination)
    temp = destination.with_name(destination.name + ".part")
    if destination.exists():
        log(f"将覆盖已存在的文件：{destination}")
    log(f"下载：{url} -> {destination}")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise HappyWanError(f"下载链接必须是 http(s) URL：{url}")
    content_length = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(Request(url, method="GET"), timeout=120) as response, temp.open("wb") as handle:
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            prefixes = ("video/",) if kind == "video" else ("image/",)
            if content_type and not (content_type.startswith(prefixes) or content_type in ALLOWED_CONTENT_TYPES):
                raise HappyWanError(f"下载链接返回的不是媒体文件（Content-Type: {content_type}）")
            content_length = (response.headers.get("Content-Length") or "").strip()
            size = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                size += len(chunk)
        if size == 0:
            raise HappyWanError("下载到的文件为空")
        if content_length and content_length.isdigit() and int(content_length) != size:
            raise HappyWanError(f"下载不完整：Content-Length 为 {content_length} 字节，实际收到 {size} 字节")
        temp.replace(destination)
    except HappyWanError:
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
        raise HappyWanError(f"下载失败：{exc}")
    return destination


def default_output_dir(settings):
    if settings["output_dir"]:
        return Path(settings["output_dir"]).expanduser().resolve()
    return Path.cwd().resolve()


def default_output_path(settings, task_id, output_format, output_arg):
    if output_arg:
        return Path(output_arg).expanduser().resolve()
    return default_output_dir(settings) / f"happywan-{safe_name(task_id)}.{output_format}"


def record_file(directory, task_id):
    return Path(directory) / f"happywan-{safe_name(task_id)}.task.json"


def write_record(directory, task_id, model, payload, output_path):
    record = {
        "task_id": task_id,
        "model": model,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "parameters": payload["parameters"],
        "output_path": str(output_path),
    }
    prompt = payload.get("input", {}).get("prompt")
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
    """返回 (model, output_path, parameters)，优先使用任务记录里的信息。"""
    extra_dirs = [Path(args.output).expanduser().resolve().parent] if args.output else []
    record = find_record(args.task_id, settings, extra_dirs)
    if record:
        model = record.get("model") or settings["model"]
        if model not in MODELS:
            raise HappyWanError(f"任务记录里的 model 无效：{model!r}")
        params = record.get("parameters")
        if not isinstance(params, dict):
            params = {}
        if args.output:
            output_path = Path(args.output).expanduser().resolve()
        elif isinstance(record.get("output_path"), str) and record["output_path"]:
            output_path = Path(record["output_path"])
        else:
            output_format = params.get("output_format") or settings["defaults"]["output_format"]
            output_path = default_output_path(settings, args.task_id, output_format, None)
        return model, output_path, params
    log(f"未找到任务 {args.task_id} 的任务记录，使用 config.json 的 model 和默认输出路径")
    model = settings["model"]
    if args.output:
        return model, Path(args.output).expanduser().resolve(), {}
    output_format = settings["defaults"]["output_format"]
    return model, default_output_path(settings, args.task_id, output_format, None), {}


def check_output_conflict(output_path, args, settings):
    inputs = []
    if args.config:
        inputs.append(args.config)
    if args.prompt_file:
        inputs.append(args.prompt_file)
    candidates = [args.first_frame, args.last_frame]
    candidates += list(args.reference_image or [])
    candidates += list(args.reference_video or [])
    candidates += list(args.reference_audio or [])
    for value in candidates:
        if value and not value.lower().startswith(("http://", "https://", "data:")):
            inputs.append(value)
    input_paths = {Path(item).expanduser().resolve(): item for item in inputs}
    outputs = [Path(output_path).expanduser().resolve()]
    if pick(args.return_last_frame, settings["defaults"], "return_last_frame"):
        outputs.append(last_frame_path_for(output_path).expanduser().resolve())
    for out in outputs:
        if out in input_paths:
            raise HappyWanError(f"--output（或派生尾帧路径）不能指向输入文件：{input_paths[out]}")


def last_frame_path_for(output_path):
    output_path = Path(output_path)
    return output_path.with_name(output_path.stem + "-last-frame.jpg")


def finish_success(task_id, model, result, output_path, parameters, warnings=None):
    output = result.get("output") or {}
    video_url = output.get("video_url")
    if not video_url:
        raise HappyWanError("任务已成功但响应里没有 output.video_url", status="SUCCEEDED", task_id=task_id, output=output)
    try:
        saved = download_file(video_url, output_path)
    except HappyWanError as exc:
        raise HappyWanError(exc.message, status="SUCCEEDED", task_id=task_id, output=output, video_url=video_url)
    usage = result.get("usage")
    summary = {
        "ok": True,
        "status": "SUCCEEDED",
        "task_id": task_id,
        "model": model,
        "output_path": str(saved),
        "video_url": video_url,
        "usage": usage,
        "parameters": parameters,
        "warnings": list(warnings or []),
    }
    resolution = parameters.get("resolution") or (usage.get("SR") if isinstance(usage, dict) else None)
    if isinstance(resolution, bool):
        resolution = None
    if isinstance(resolution, (int, float)):
        resolution = f"{int(resolution)}P"
    elif isinstance(resolution, str) and resolution.strip().isdigit():
        resolution = f"{resolution.strip()}P"
    actual_seconds = usage.get("output_video_duration") if isinstance(usage, dict) else None
    cost_estimate = build_cost_estimate(resolution, parameters.get("duration"), actual_seconds=actual_seconds)
    if cost_estimate:
        summary["cost_estimate"] = cost_estimate
    last_frame_url = output.get("last_frame_url")
    if last_frame_url:
        summary["last_frame_url"] = last_frame_url
        try:
            summary["last_frame_path"] = str(download_file(last_frame_url, last_frame_path_for(saved), kind="image"))
        except Exception as exc:
            message = exc.message if isinstance(exc, HappyWanError) else str(exc)
            log(f"尾帧图片下载失败（不影响视频）：{message}")
    emit(summary)
    log(f"视频已保存：{saved}")
    return 0


def run_generate(args):
    validate_poll_arguments(args.poll_interval, args.max_wait)
    settings = resolve_settings(load_config(args.config))

    if args.task_id is not None:
        if not args.task_id.strip():
            raise HappyWanError("--task-id 不能为空")
        if args.dry_run:
            raise HappyWanError("--dry-run 不能和 --task-id 一起用")
        require_api_key(settings)
        model, output_path, parameters = resume_context(args, settings)
        log(f"续查任务 {args.task_id}（不重新提交）")
        result = poll_task(settings, args.task_id, model, args.poll_interval, args.max_wait)
        return finish_success(args.task_id, model, result, output_path, parameters)

    model = settings["model"]
    if not args.dry_run:
        require_api_key(settings)
    if args.output:
        check_output_conflict(args.output, args, settings)
    warnings = []
    payload = build_payload(model, args, settings["defaults"], warnings)

    if args.dry_run:
        dry = {
            "ok": True,
            "dry_run": True,
            "request": {
                "method": "POST",
                "url": settings["base_url"] + CREATE_PATH,
                "headers": create_headers(settings, mask_key=True),
                "body": mask_body_for_display(payload),
            },
            "warnings": warnings,
        }
        cost_estimate = build_cost_estimate(
            payload["parameters"]["resolution"], payload["parameters"]["duration"]
        )
        if cost_estimate:
            dry["cost_estimate"] = cost_estimate
        emit(dry)
        return 0

    task_id, _created = create_task(settings, payload)
    log(f"已提交，task_id={task_id}")
    output_path = default_output_path(settings, task_id, payload["parameters"]["output_format"], args.output)
    check_output_conflict(output_path, args, settings)
    try:
        record = write_record(default_output_dir(settings), task_id, model, payload, output_path)
        log(f"任务记录：{record}")
    except OSError as exc:
        log(f"警告：任务记录写入失败（{exc}）。请记下 task_id={task_id}，之后可用 --task-id {task_id} 续查")
    result = poll_task(settings, task_id, model, args.poll_interval, args.max_wait)
    return finish_success(task_id, model, result, output_path, payload["parameters"], warnings=warnings)


def run_query(args):
    validate_poll_arguments(args.poll_interval, args.max_wait)
    if not args.task_id.strip():
        raise HappyWanError("--task-id 不能为空")
    settings = resolve_settings(load_config(args.config))
    require_api_key(settings)
    model, output_path, parameters = resume_context(args, settings)
    if args.wait:
        result = poll_task(settings, args.task_id, model, args.poll_interval, args.max_wait)
        return finish_success(args.task_id, model, result, output_path, parameters)
    try:
        result = query_task(settings, args.task_id, model)
    except Exception as exc:
        if isinstance(exc, HappyWanError):
            message, detail = exc.message, dict(exc.detail)
        else:
            message, detail = str(exc), {}
        detail.update(task_id=args.task_id)
        raise HappyWanError(f"{message}（任务 {args.task_id}：用 --task-id 续查）", **detail)
    output = result.get("output") or {}
    status = output.get("task_status") or "UNKNOWN"
    log(f"任务 {args.task_id} 状态：{status}")
    if status == "SUCCEEDED":
        return finish_success(args.task_id, model, result, output_path, parameters)
    if status not in ("PENDING", "RUNNING"):
        raise HappyWanError(f"任务 {args.task_id} 未成功，状态 {status}", status=status, task_id=args.task_id, output=output)
    emit({
        "ok": True,
        "status": status,
        "task_id": args.task_id,
        "model": model,
        "usage": result.get("usage"),
        "output": output,
    })
    return 0


def build_parser():
    parser = JsonArgumentParser(prog="happywan.py", description="HappyWan（移动云 MoMA）视频生成工具")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="提交视频生成任务，轮询到完成后下载（--task-id 可续查已有任务）")
    gen.add_argument("--prompt", help="提示词文本（与 --prompt-file 二选一）")
    gen.add_argument("--prompt-file", help="提示词 Markdown 文件路径（UTF-8）")
    gen.add_argument("--first-frame", help="首帧图片：本地路径、http(s) URL 或 data: URI")
    gen.add_argument("--last-frame", help="尾帧图片：本地路径、http(s) URL 或 data: URI")
    gen.add_argument("--reference-image", action="append", default=[], help="参考图（可重复，最多 50 张）：本地路径、http(s) URL 或 data: URI；与首帧/尾帧互斥")
    gen.add_argument("--reference-video", action="append", default=[], help="参考视频（可重复，最多 10 段）：仅 http(s) URL；与首帧/尾帧互斥")
    gen.add_argument("--reference-audio", action="append", default=[], help="参考音频/声纹（可重复，最多 10 段）：本地路径、http(s) URL 或 data: URI；与首帧/尾帧互斥")
    gen.add_argument("--resolution", help="480P / 720P / 1080P")
    gen.add_argument("--ratio", help="adaptive / 21:9 / 16:9 / 4:3 / 1:1 / 3:4 / 9:16")
    gen.add_argument("--duration", type=int, help="2–45 的整数秒，或 -1（智能时长）")
    gen.add_argument("--audio", dest="audio", action="store_true", default=None, help="生成音轨（默认开）")
    gen.add_argument("--no-audio", dest="audio", action="store_false", help="不生成音轨")
    gen.add_argument("--watermark", dest="watermark", action="store_true", default=None, help="添加水印（默认关）")
    gen.add_argument("--no-watermark", dest="watermark", action="store_false", help="不添加水印")
    gen.add_argument("--return-last-frame", dest="return_last_frame", action="store_true", default=None, help="同时返回生成视频的尾帧图（JPEG）")
    gen.add_argument("--no-return-last-frame", dest="return_last_frame", action="store_false", help="不返回尾帧图（默认）")
    gen.add_argument("--output-format", help="mp4 / mov")
    gen.add_argument("--output", help="视频保存路径（默认 <output_dir 或当前目录>/happywan-<task_id>.<ext>）")
    gen.add_argument("--task-id", help="续查已有任务：不重新提交，只轮询并下载")
    gen.add_argument("--poll-interval", type=float, default=15.0, help="轮询间隔秒数（默认 15）")
    gen.add_argument("--max-wait", type=float, default=1800.0, help="最长等待秒数（默认 1800）")
    gen.add_argument("--dry-run", action="store_true", help="只打印将发送的请求体，不提交")
    gen.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="配置文件路径（默认 skill 目录的 config.json）")

    qry = sub.add_parser("query", help="查询已有任务（成功即下载；--wait 轮询到完成再下载）")
    qry.add_argument("--task-id", required=True, help="创建任务时返回的 task_id")
    qry.add_argument("--wait", action="store_true", help="持续轮询直到完成并下载")
    qry.add_argument("--output", help="视频保存路径")
    qry.add_argument("--poll-interval", type=float, default=15.0)
    qry.add_argument("--max-wait", type=float, default=1800.0)
    qry.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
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
    except HappyWanError as exc:
        payload = {"ok": False, "error": exc.message}
        payload.update(exc.detail)
        emit(payload)
        return 1
    except Exception as exc:  # 兜底：保证 stdout 始终是单个 JSON 对象
        print(redact(traceback.format_exc()), file=sys.stderr, flush=True)
        emit({"ok": False, "error": f"内部错误：{exc}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
