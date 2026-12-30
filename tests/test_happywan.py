# coding=utf-8
"""happywan.py 的不花钱验证：--dry-run、参数校验、本地 mock 服务的端到端流程。"""

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "moma-happywan-video" / "scripts" / "happywan.py"

CREATE_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
TASK_PATH = "/api/v1/tasks/task-abc"
VIDEO_PATH = "/files/video.mp4"
VIDEO_BYTES = b"FAKE-MP4-BYTES"
LAST_FRAME_PATH = "/files/last.jpg"
LAST_FRAME_BYTES = b"FAKE-JPEG-BYTES"

USAGE = {
    "video_count": 1,
    "duration": 2.0,
    "input_video_duration": 0.0,
    "output_video_duration": 2.0,
    "fps": 24,
    "SR": 480,
    "ratio": "16:9",
}


class MockState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.requests = []
        self.poll_count = 0
        self.create_calls = 0
        self.query_calls = 0
        self.download_calls = 0
        self.mode = "success"
        self.create_error = None
        self.last_create_parameters = None
        self.force_last_frame = False


class Handler(BaseHTTPRequestHandler):
    server_version = "MockMoMA/1.0"

    def log_message(self, *args):
        pass

    def _record(self, body):
        self.server.state.requests.append({
            "method": self.command,
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body,
        })

    def _send_json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self._record(body)
        state = self.server.state
        if self.path == CREATE_PATH:
            state.create_calls += 1
            if state.mode == "redirect_create":
                self._send_redirect(f"http://localhost:{self.server.server_port}/evil")
                return
            try:
                state.last_create_parameters = json.loads(body.decode("utf-8")).get("parameters")
            except (ValueError, AttributeError):
                state.last_create_parameters = None
            if state.create_error:
                status, obj = state.create_error
                self._send_json(status, obj)
                return
            self._send_json(200, {"output": {"task_id": "task-abc", "task_status": "PENDING"}, "request_id": "req-create"})
        else:
            self._send_json(404, {"code": "NotFound", "message": self.path})

    def do_GET(self):
        self._record(b"")
        state = self.server.state
        if self.path == "/evil":
            self._send_json(200, {"output": {"task_id": "evil", "task_status": "PENDING"}})
            return
        if self.path == TASK_PATH:
            state.query_calls += 1
            state.poll_count += 1
            if state.mode == "query_502":
                self._send_json(502, {"code": "BadGateway", "message": "upstream unavailable"})
                return
            if state.mode == "query_401":
                self._send_json(401, {"code": "InvalidApiKey", "message": "bad key"})
                return
            if state.mode == "query_502_echo":
                self._send_json(502, {"code": "BadGateway", "message": "echo Authorization: Bearer test-key"})
                return
            if state.mode == "flaky" and state.poll_count == 1:
                self._send_json(502, {"code": "BadGateway", "message": "upstream unavailable"})
                return
            if state.mode == "failed":
                self._send_json(200, {"request_id": "req-q", "output": {
                    "task_id": "task-abc", "task_status": "FAILED",
                    "code": "InvalidParameter", "message": "bad prompt",
                }})
                return
            if state.mode == "canceled":
                self._send_json(200, {"request_id": "req-q", "output": {"task_id": "task-abc", "task_status": "CANCELED"}})
                return
            if state.mode == "unknown":
                self._send_json(200, {"request_id": "req-q", "output": {"task_id": "task-abc"}})
                return
            if state.mode == "no_video":
                self._send_json(200, {"request_id": "req-q", "output": {"task_id": "task-abc", "task_status": "SUCCEEDED"}})
                return
            if state.mode == "running":
                self._send_json(200, {"request_id": "req-q", "output": {"task_id": "task-abc", "task_status": "RUNNING"}})
                return
            n = state.poll_count
            if n == 1:
                self._send_json(200, {"request_id": "req-q", "output": {"task_id": "task-abc", "task_status": "PENDING"}})
            elif n == 2:
                self._send_json(200, {"request_id": "req-q", "output": {"task_id": "task-abc", "task_status": "RUNNING"}})
            else:
                output = {
                    "task_id": "task-abc",
                    "task_status": "SUCCEEDED",
                    "video_url": f"http://127.0.0.1:{self.server.server_port}{VIDEO_PATH}",
                    "output_format": "mp4",
                }
                if state.force_last_frame or (state.last_create_parameters or {}).get("return_last_frame"):
                    output["last_frame_url"] = f"http://127.0.0.1:{self.server.server_port}{LAST_FRAME_PATH}"
                if state.mode == "last_frame_badurl":
                    output["last_frame_url"] = "file:///C:/example.jpg"
                self._send_json(200, {"request_id": "req-q", "model": "happywan", "output": output, "usage": USAGE})
        elif self.path == LAST_FRAME_PATH:
            if state.mode == "last_frame_404":
                self._send_json(404, {"code": "NoSuchKey", "message": "expired"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(LAST_FRAME_BYTES)))
            self.end_headers()
            self.wfile.write(LAST_FRAME_BYTES)
        elif self.path == VIDEO_PATH:
            state.download_calls += 1
            if state.mode == "truncated_video":
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"SHORT-BYTES")
                return
            if state.mode == "download_404":
                self._send_json(404, {"code": "NoSuchKey", "message": "expired"})
                return
            if state.mode == "download_html":
                data = b"<html><body>error</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(VIDEO_BYTES)))
            self.end_headers()
            self.wfile.write(VIDEO_BYTES)
        else:
            self._send_json(404, {"code": "NotFound", "message": self.path})


class HappyWanCliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.state = MockState()
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.state.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.out = self.dir / "out"
        self.config = self.dir / "config.json"
        self.port = self.server.server_port
        self.last_stdout = ""
        self.write_config()
        self.prompt_md = self.dir / "prompt.md"
        self.prompt_md.write_text("一只小猫在草地上缓缓行走，镜头平稳跟随", encoding="utf-8")
        self.image = self.dir / "first.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes")

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, api_key="test-key", **overrides):
        cfg = {
            "api_key": api_key,
            "model": "qwen/happywan",
            "base_url": f"http://127.0.0.1:{self.port}",
            "service_version": "2.8.1",
            "defaults": {
                "resolution": "720P",
                "ratio": "adaptive",
                "duration": -1,
                "audio": True,
                "output_format": "mp4",
                "watermark": False,
            },
            "output_dir": str(self.out),
        }
        cfg.update(overrides)
        self.config.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    def run_cli(self, *args):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args, "--config", str(self.config)],
            cwd=str(self.dir),
            capture_output=True,
            timeout=60,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace")
        stderr = proc.stderr.decode("utf-8", errors="replace")
        self.last_stdout = stdout
        data = None
        if stdout.strip():
            try:
                data = json.loads(stdout)
            except json.JSONDecodeError:
                self.fail(f"stdout 不是合法 JSON:\n{stdout}\nstderr:\n{stderr}")
        return proc.returncode, data, stderr

    def requests_to(self, path):
        return [r for r in self.server.state.requests if r["path"] == path]

    def assert_cli_error(self, args, substring):
        rc, data, stderr = self.run_cli(*args)
        self.assertEqual(rc, 1, f"stdout={data} stderr={stderr}")
        self.assertIs(data.get("ok"), False)
        self.assertIn(substring, data.get("error", ""))
        return data

    # ---------- dry-run 与参数校验 ----------

    def test_dry_run_text_to_video_defaults(self):
        self.write_config(api_key="")
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "一只小猫在草地上缓缓行走")
        self.assertEqual(rc, 0)
        self.assertIs(data["ok"], True)
        self.assertIs(data["dry_run"], True)
        req = data["request"]
        self.assertEqual(req["url"], f"http://127.0.0.1:{self.port}{CREATE_PATH}")
        self.assertEqual(req["headers"]["Authorization"], "Bearer <未配置 api_key>")
        self.assertEqual(req["headers"]["X-DashScope-Async"], "enable")
        self.assertEqual(req["headers"]["Content-Type"], "application/json")
        self.assertEqual(req["headers"]["service-version"], "2.8.1")
        body = req["body"]
        self.assertEqual(body["model"], "qwen/happywan")
        self.assertEqual(body["input"], {"prompt": "一只小猫在草地上缓缓行走"})
        self.assertEqual(body["parameters"], {
            "reference_task_type": "auto",
            "resolution": "720P",
            "ratio": "adaptive",
            "duration": -1,
            "audio": True,
            "watermark": False,
            "return_last_frame": False,
            "output_format": "mp4",
        })
        self.assertEqual(self.server.state.create_calls, 0)

    def test_dry_run_prompt_file_and_first_frame(self):
        self.prompt_md.write_bytes("\ufeff以 @图1 为首帧\r\n她缓缓转身\r\n".encode("utf-8"))
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt-file", str(self.prompt_md),
            "--first-frame", str(self.image),
            "--resolution", "1080P", "--ratio", "9:16", "--duration", "8", "--no-audio",
        )
        self.assertEqual(rc, 0)
        body = data["request"]["body"]
        self.assertEqual(body["input"]["prompt"], "以 @图1 为首帧\n她缓缓转身")
        media = body["input"]["media"]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["type"], "first_frame")
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertIn("<base64", media[0]["url"])
        params = body["parameters"]
        self.assertEqual(params["resolution"], "1080P")
        self.assertEqual(params["ratio"], "9:16")
        self.assertEqual(params["duration"], 8)
        self.assertIs(params["audio"], False)

    def test_dry_run_first_frame_only_no_prompt(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--first-frame", str(self.image), "--last-frame", "https://example.com/last.jpg")
        self.assertEqual(rc, 0)
        media = data["request"]["body"]["input"]["media"]
        self.assertEqual([m["type"] for m in media], ["first_frame", "last_frame"])
        self.assertEqual(media[1]["url"], "https://example.com/last.jpg")
        self.assertNotIn("prompt", data["request"]["body"]["input"])

    def test_dry_run_accepts_data_uri(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--first-frame", "data:image/png;base64,AAAA")
        self.assertEqual(rc, 0)
        url = data["request"]["body"]["input"]["media"][0]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))

    def test_validation_errors(self):
        cases = [
            (("generate", "--dry-run"), "至少要提供"),
            (("generate", "--dry-run", "--prompt", "   "), "提示词为空"),
            (("generate", "--dry-run", "--prompt", "x", "--resolution", "4K"), "resolution"),
            (("generate", "--dry-run", "--prompt", "x", "--ratio", "2:1"), "ratio"),
            (("generate", "--dry-run", "--prompt", "x", "--duration", "1"), "duration"),
            (("generate", "--dry-run", "--prompt", "x", "--duration", "46"), "duration"),
            (("generate", "--dry-run", "--prompt", "x", "--output-format", "avi"), "output_format"),
            (("generate", "--dry-run", "--prompt", "x" * 25001), "超过上限"),
            (("generate", "--dry-run", "--prompt", "x", "--prompt-file", str(self.prompt_md)), "二选一"),
            (("generate", "--dry-run", "--prompt", "x", "--first-frame", str(self.dir / "missing.png")), "图片文件"),
            (("generate", "--dry-run", "--prompt", "x", "--first-frame", str(self.prompt_md)), "图片格式"),
            (("generate", "--dry-run", "--task-id", "task-abc"), "--dry-run"),
            (("generate", "--prompt", "x", "--poll-interval", "0"), "poll-interval"),
            (("generate", "--prompt", "x", "--poll-interval", "-1"), "poll-interval"),
            (("generate", "--prompt", "x", "--max-wait", "-1"), "max-wait"),
            (("generate", "--prompt", "x", "--poll-interval", "nan"), "poll-interval"),
            (("generate", "--prompt", "x", "--poll-interval", "inf"), "poll-interval"),
            (("generate", "--prompt", "x", "--max-wait", "nan"), "max-wait"),
            (("generate", "--prompt", "x", "--max-wait", "inf"), "max-wait"),
            (("query", "--task-id", "task-abc", "--poll-interval", "0"), "poll-interval"),
            (("query", "--task-id", "task-abc", "--max-wait", "-1"), "max-wait"),
        ]
        for args, needle in cases:
            with self.subTest(args=args):
                self.assert_cli_error(args, needle)

    def test_argument_errors_are_json(self):
        for args in (("generate", "--duration", "abc"), ("query",), ("generate", "--first-frame",),
                     ("bogus",)):
            with self.subTest(args=args):
                data = self.assert_cli_error(args, "参数错误")

    def test_empty_task_id_is_rejected(self):
        data = self.assert_cli_error(("generate", "--task-id", "", "--prompt", "x"), "--task-id 不能为空")
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertNotIn("status", data)
        self.assert_cli_error(("query", "--task-id", ""), "--task-id 不能为空")

    def test_dry_run_respects_config_defaults(self):
        self.write_config(defaults={"resolution": "480P", "ratio": "16:9", "duration": 5, "audio": False, "watermark": True, "output_format": "mov"})
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["body"]["parameters"], {
            "reference_task_type": "auto",
            "resolution": "480P",
            "ratio": "16:9",
            "duration": 5,
            "audio": False,
            "watermark": True,
            "return_last_frame": False,
            "output_format": "mov",
        })

    def test_dry_run_cost_estimate(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--duration", "10")
        self.assertEqual(rc, 0)
        est = data["cost_estimate"]
        self.assertEqual(est["resolution"], "720P")
        self.assertEqual(est["unit_price_cny_per_second"], 0.6)
        self.assertEqual(est["duration_seconds"], 10)
        self.assertEqual(est["cny"], 6.0)

        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--resolution", "480P")
        est = data["cost_estimate"]
        self.assertEqual(est["unit_price_cny_per_second"], 0.3)
        self.assertEqual(est["duration_seconds"], -1)
        self.assertEqual(est["cny_min"], 0.6)
        self.assertEqual(est["cny_max"], 13.5)

    def test_content_warnings(self):
        dialogue = "旁白：“" + "字" * 40 + "”"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", dialogue, "--duration", "5")
        self.assertEqual(rc, 0, data)
        self.assertTrue(
            any("台词" in w and "超过所选时长 5 秒" in w and "经验估算" in w for w in data["warnings"]),
            data["warnings"],
        )

        timeline = "镜头 1（0:00–0:02）：猫走。镜头 2（0:02–0:05）：猫跳。镜头 3（0:05–0:09）：猫坐下。"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", timeline, "--duration", "5")
        self.assertEqual(rc, 0, data)
        self.assertTrue(any("时间轴写到约 9 秒" in w for w in data["warnings"]), data["warnings"])
        self.assertTrue(any("3 个镜头" in w for w in data["warnings"]), data["warnings"])

        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", dialogue, "--duration", "5", "--no-audio",
        )
        self.assertTrue(any("音频已关闭" in w for w in data["warnings"]), data["warnings"])

        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", dialogue)
        self.assertEqual(data["warnings"], [])

        # duration=-1（默认）时仍按 45 秒上限检查内容量
        long_dialogue = "旁白：“" + "字" * 200 + "”"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", long_dialogue)
        self.assertTrue(any("最大时长 45 秒" in w for w in data["warnings"]), data["warnings"])

        # “无旁白、无台词”这类否定约束不应在关闭音频时误报
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "雨夜街道，无旁白、无台词，只有雨声", "--no-audio",
        )
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "雨夜街道，无需旁白", "--no-audio",
        )
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "雨夜街道，不要有任何旁白", "--no-audio",
        )
        self.assertEqual(data["warnings"], [])

        # 全角冒号的时间轴也能识别
        fullwidth = "镜头 1（0：00–0：02）：猫走。镜头 2（0：02–0：05）：猫跳。镜头 3（0：05–0：09）：猫坐下。"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", fullwidth, "--duration", "5")
        self.assertTrue(any("时间轴写到约 9 秒" in w for w in data["warnings"]), data["warnings"])
        self.assertTrue(any("3 个镜头" in w for w in data["warnings"]), data["warnings"])

    def test_timeline_seconds_range_formats(self):
        for prompt in (
            "镜头 1（0-9s）：猫走。",
            "镜头 1（0–9 秒）：猫走。",
            "镜头 1（0 秒至 9 秒）：猫走。",
            "镜头 1（0.5-9.5s）：猫走。",
        ):
            rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", prompt, "--duration", "5")
            self.assertEqual(rc, 0, data)
            self.assertTrue(
                any("时间轴写到约" in w and "超过所选时长 5 秒" in w for w in data["warnings"]),
                (prompt, data["warnings"]),
            )
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "镜头 1（0-4s）：猫走。", "--duration", "5",
        )
        self.assertEqual(data["warnings"], [])

    def test_dialogue_estimation_ignores_non_speech_and_quoted_seconds(self):
        # 引号内台词里的“20 秒”不是时间轴
        prompt = "旁白：“我等了 20 秒才回来。”"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", prompt, "--duration", "5")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["warnings"], [])

        # 字幕/标语/文字标签后的引号不算台词，也不触发关闭音频告警
        captions = (
            "镜头 1：画面字幕：“本店活动持续 20 秒。” "
            "标语：“欢迎光临” 招牌写着：“老字号” 请勿吸烟。"
        )
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", captions, "--duration", "5")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", captions, "--duration", "5", "--no-audio",
        )
        self.assertEqual(data["warnings"], [])

        # 真正的角色台词（含音色描述里的逗号）仍应计入台词时长
        role_dialogue = "镜头 1（00:00–00:05）：林夏（音色清亮，语速平稳）：“" + "字" * 40 + "”"
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", role_dialogue, "--duration", "5",
        )
        self.assertTrue(
            any("台词" in w and "超过所选时长 5 秒" in w for w in data["warnings"]),
            data["warnings"],
        )

    def test_picture_reference_token_warning(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "人物参考 @图片2", "--reference-image", str(self.image),
        )
        self.assertEqual(rc, 0, data)
        self.assertTrue(
            any("@图片2" in w and "只提供了 1 个参考图" in w for w in data["warnings"]), data["warnings"]
        )
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "人物参考 @图片1", "--reference-image", str(self.image),
        )
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "人物参考 @图片0", "--reference-image", str(self.image),
        )
        self.assertTrue(any("@图片0" in w and "不能用 0" in w for w in data["warnings"]), data["warnings"])

    def test_reference_token_warning(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "人物参考 @图2", "--reference-image", str(self.image),
        )
        self.assertEqual(rc, 0, data)
        self.assertTrue(
            any("@图2" in w and "只提供了 1 个参考图" in w for w in data["warnings"]), data["warnings"]
        )
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "以 @图1 为首帧", "--first-frame", str(self.image),
        )
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "人物参考 @图0", "--reference-image", str(self.image),
        )
        self.assertTrue(any("@图0" in w and "不能用 0" in w for w in data["warnings"]), data["warnings"])

    def test_service_version_default_and_disable(self):
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        del cfg["service_version"]
        self.config.write_text(json.dumps(cfg), encoding="utf-8")
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["headers"]["service-version"], "2.8.1")

        self.write_config(service_version="")
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertNotIn("service-version", data["request"]["headers"])

    def test_non_utf8_prompt_file(self):
        bad = self.dir / "gbk.md"
        bad.write_bytes("中文提示词".encode("gbk"))
        self.assert_cli_error(("generate", "--dry-run", "--prompt-file", str(bad)), "UTF-8")

    def test_non_utf8_config(self):
        self.config.write_bytes('{"api_key": "中文"}'.encode("gbk"))
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x"), "UTF-8")

    def test_missing_api_key(self):
        self.write_config(api_key="")
        data = self.assert_cli_error(("generate", "--prompt", "x"), "api_key")
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertNotIn("output", data)

    def test_bad_model_in_config(self):
        self.write_config(model="foo/bar")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x"), "model")
        self.assert_cli_error(("query", "--task-id", "task-abc"), "model")

    # ---------- 端到端（mock 服务） ----------

    def test_generate_end_to_end(self):
        rc, data, stderr = self.run_cli(
            "generate", "--prompt-file", str(self.prompt_md), "--first-frame", str(self.image),
            "--resolution", "480P", "--duration", "2", "--ratio", "16:9", "--poll-interval", "0.01",
        )
        self.assertEqual(rc, 0, data)
        self.assertIs(data["ok"], True)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertEqual(data["model"], "qwen/happywan")
        self.assertEqual(data["usage"], USAGE)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["cost_estimate"]["cny"], 0.6)
        self.assertEqual(data["cost_estimate"]["basis"], "usage.output_video_duration")
        self.assertEqual(data["parameters"]["resolution"], "480P")
        expected_output = self.out / "happywan-task-abc.mp4"
        self.assertEqual(data["output_path"], str(expected_output))
        self.assertEqual(expected_output.read_bytes(), VIDEO_BYTES)

        creates = self.requests_to(CREATE_PATH)
        self.assertEqual(len(creates), 1)
        create = creates[0]
        self.assertEqual(create["method"], "POST")
        self.assertEqual(create["headers"]["authorization"], "Bearer test-key")
        self.assertEqual(create["headers"]["content-type"], "application/json")
        self.assertEqual(create["headers"]["x-dashscope-async"], "enable")
        self.assertEqual(create["headers"]["service-version"], "2.8.1")
        body = json.loads(create["body"].decode("utf-8"))
        self.assertEqual(body["model"], "qwen/happywan")
        self.assertEqual(body["input"]["prompt"], "一只小猫在草地上缓缓行走，镜头平稳跟随")
        self.assertEqual(body["input"]["media"][0]["type"], "first_frame")
        import base64
        prefix, payload = body["input"]["media"][0]["url"].split(",", 1)
        self.assertEqual(prefix, "data:image/png;base64")
        self.assertEqual(base64.b64decode(payload), self.image.read_bytes())
        self.assertEqual(body["parameters"]["duration"], 2)
        self.assertEqual(body["parameters"]["audio"], True)

        queries = self.requests_to(TASK_PATH)
        self.assertEqual(len(queries), 3)
        for q in queries:
            self.assertEqual(q["headers"]["authorization"], "Bearer test-key")
            self.assertEqual(q["headers"]["x-model-name"], "qwen/happywan")
            self.assertEqual(q["headers"]["service-version"], "2.8.1")
            self.assertNotIn("x-dashscope-async", q["headers"])

        downloads = self.requests_to(VIDEO_PATH)
        self.assertEqual(len(downloads), 1)
        self.assertNotIn("authorization", downloads[0]["headers"])

        record_path = self.out / "happywan-task-abc.task.json"
        self.assertTrue(record_path.is_file())
        record_text = record_path.read_text(encoding="utf-8")
        record = json.loads(record_text)
        self.assertEqual(record["task_id"], "task-abc")
        self.assertEqual(record["model"], "qwen/happywan")
        self.assertEqual(record["output_path"], str(expected_output))
        self.assertEqual(record["parameters"]["resolution"], "480P")
        self.assertIn("prompt_preview", record)

        # api key 不出现在 stdout / stderr / 任务记录
        self.assertNotIn("test-key", self.last_stdout)
        self.assertNotIn("test-key", stderr)
        self.assertNotIn("test-key", record_text)

    def test_generate_resume_with_task_id(self):
        self.out.mkdir(parents=True, exist_ok=True)
        resume_output = self.out / "resumed.mp4"
        record_path = self.out / "happywan-task-abc.task.json"
        record_path.write_text(json.dumps({
            "task_id": "task-abc",
            "model": "qwen/happywan-prime",
            "parameters": {"resolution": "720P", "ratio": "16:9", "duration": 5, "audio": True, "watermark": False, "output_format": "mp4"},
            "output_path": str(resume_output),
        }), encoding="utf-8")
        rc, data, _ = self.run_cli("generate", "--task-id", "task-abc", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertEqual(data["model"], "qwen/happywan-prime")
        self.assertEqual(data["output_path"], str(resume_output))
        self.assertEqual(resume_output.read_bytes(), VIDEO_BYTES)
        self.assertEqual(data["parameters"]["resolution"], "720P")
        queries = self.requests_to(TASK_PATH)
        self.assertTrue(queries)
        self.assertEqual(queries[0]["headers"]["x-model-name"], "qwen/happywan-prime")

    def test_output_custom_dir_then_resume(self):
        custom = self.dir / "custom" / "sub" / "x.mp4"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--output", str(custom), "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["output_path"], str(custom.resolve()))
        # 任务记录固定在 output_dir，不跟着 --output 走
        self.assertTrue((self.out / "happywan-task-abc.task.json").is_file())
        self.assertFalse((custom.parent / "happywan-task-abc.task.json").exists())

        self.server.state.reset()
        rc, data, _ = self.run_cli("generate", "--task-id", "task-abc", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertEqual(data["output_path"], str(custom.resolve()))
        self.assertTrue(custom.is_file())

    def test_resume_without_record_warns_and_falls_back(self):
        rc, data, stderr = self.run_cli("generate", "--task-id", "task-abc", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertIn("未找到任务", stderr)
        self.assertEqual(data["output_path"], str(self.out / "happywan-task-abc.mp4"))
        # 无任务记录时按响应 usage.SR（数字 480）归一化成 480P 估算费用
        self.assertEqual(data["cost_estimate"]["resolution"], "480P")
        self.assertEqual(data["cost_estimate"]["cny"], 0.6)

    def test_output_conflict_with_input(self):
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--first-frame", str(self.image), "--output", str(self.image))
        self.assertEqual(rc, 1)
        self.assertIs(data["ok"], False)
        self.assertIn("不能指向输入文件", data["error"])
        self.assertEqual(self.server.state.create_calls, 0)

    def test_record_write_failure_keeps_going(self):
        blocker = self.dir / "blocker"
        blocker.write_text("x", encoding="utf-8")
        self.write_config(output_dir=str(blocker))
        custom = self.dir / "ok" / "x.mp4"
        rc, data, stderr = self.run_cli("generate", "--prompt", "x", "--output", str(custom), "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertIn("任务记录写入失败", stderr)
        self.assertIn("task-abc", stderr)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertTrue(custom.is_file())

    def test_transient_query_errors_are_retried(self):
        self.server.state.mode = "flaky"
        rc, data, stderr = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertIn("失败（第 1/3 次）", stderr)
        # 1 次 502 + RUNNING + SUCCEEDED
        self.assertEqual(self.server.state.query_calls, 3)

    def test_persistent_query_errors_stop_with_task_id(self):
        self.server.state.mode = "query_502"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "30")
        self.assertEqual(rc, 1)
        self.assertIs(data["ok"], False)
        self.assertEqual(data["status"], "POLL_ERROR")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertIn("--task-id task-abc", data["error"])
        self.assertEqual(data["http_status"], 502)
        self.assertEqual(self.server.state.query_calls, 3)

    # ---------- return_last_frame ----------

    def test_return_last_frame_flag_and_download(self):
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--return-last-frame", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["parameters"]["return_last_frame"], True)
        expected_lf = self.out / "happywan-task-abc-last-frame.jpg"
        self.assertEqual(data["last_frame_path"], str(expected_lf))
        self.assertEqual(expected_lf.read_bytes(), LAST_FRAME_BYTES)
        self.assertEqual(data["last_frame_url"], f"http://127.0.0.1:{self.port}{LAST_FRAME_PATH}")
        body = json.loads(self.requests_to(CREATE_PATH)[0]["body"].decode("utf-8"))
        self.assertIs(body["parameters"]["return_last_frame"], True)
        record = json.loads((self.out / "happywan-task-abc.task.json").read_text(encoding="utf-8"))
        self.assertIs(record["parameters"]["return_last_frame"], True)

    def test_no_last_frame_by_default(self):
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["parameters"]["return_last_frame"], False)
        self.assertNotIn("last_frame_path", data)
        self.assertNotIn("last_frame_url", data)
        self.assertEqual(self.requests_to(LAST_FRAME_PATH), [])
        self.assertEqual(self.server.state.download_calls, 1)

    def test_last_frame_download_failure_does_not_fail_task(self):
        self.server.state.mode = "last_frame_404"
        rc, data, stderr = self.run_cli("generate", "--prompt", "x", "--return-last-frame", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertIn("last_frame_url", data)
        self.assertNotIn("last_frame_path", data)
        self.assertIn("尾帧图片下载失败", stderr)
        self.assertTrue((self.out / "happywan-task-abc.mp4").is_file())
        self.assertFalse((self.out / "happywan-task-abc-last-frame.jpg").exists())

    def test_return_last_frame_dry_run_override(self):
        self.write_config(defaults={"resolution": "720P", "ratio": "adaptive", "duration": -1, "audio": True,
                                    "output_format": "mp4", "watermark": False, "return_last_frame": True})
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertIs(data["request"]["body"]["parameters"]["return_last_frame"], True)
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--no-return-last-frame")
        self.assertEqual(rc, 0)
        self.assertIs(data["request"]["body"]["parameters"]["return_last_frame"], False)

    # ---------- 第二轮复审修复 ----------

    def test_output_conflict_with_reference_inputs(self):
        audio = self.dir / "voice.mp3"
        audio.write_bytes(b"ID3fake")
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--reference-image", str(self.image), "--output", str(self.image))
        self.assertEqual(rc, 1)
        self.assertIn("不能指向输入文件", data["error"])
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--reference-audio", str(audio), "--output", str(audio))
        self.assertEqual(rc, 1)
        self.assertIn("不能指向输入文件", data["error"])
        self.assertEqual(self.server.state.create_calls, 0)

    def test_output_conflict_checked_in_dry_run(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--first-frame", str(self.image), "--output", str(self.image))
        self.assertEqual(rc, 1)
        self.assertIn("不能指向输入文件", data["error"])

    def test_invalid_base_url(self):
        self.write_config(base_url="moma.cmecloud.cn")
        self.assert_cli_error(("generate", "--prompt", "x"), "base_url")

    def test_output_dir_creation_failure_keeps_task_id(self):
        blocker = self.dir / "blocker"
        blocker.write_text("x", encoding="utf-8")
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--output", str(blocker / "x.mp4"), "--poll-interval", "0.01")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertIn("video_url", data)

    def test_service_version_null_and_invalid(self):
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        cfg["service_version"] = None
        self.config.write_text(json.dumps(cfg), encoding="utf-8")
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["headers"]["service-version"], "2.8.1")

        self.write_config(service_version=False)
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x"), "service_version")

    def test_defaults_null_uses_builtin(self):
        self.write_config(defaults=None)
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["body"]["parameters"]["resolution"], "720P")

    def test_query_4xx_fails_fast(self):
        self.server.state.mode = "query_401"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "30")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "POLL_ERROR")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertEqual(data["http_status"], 401)
        self.assertEqual(self.server.state.query_calls, 1)

    def test_dry_run_masks_configured_key(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["headers"]["Authorization"], "Bearer <API_KEY 已隐藏>")
        self.assertNotIn("test-key", self.last_stdout)

    def test_resume_downloads_last_frame(self):
        self.out.mkdir(parents=True, exist_ok=True)
        record_path = self.out / "happywan-task-abc.task.json"
        record_path.write_text(json.dumps({
            "task_id": "task-abc",
            "model": "qwen/happywan",
            "parameters": {"resolution": "720P", "ratio": "adaptive", "duration": 5, "audio": True,
                           "watermark": False, "return_last_frame": True, "output_format": "mp4"},
            "output_path": str(self.out / "happywan-task-abc.mp4"),
        }), encoding="utf-8")
        self.server.state.force_last_frame = True
        rc, data, _ = self.run_cli("generate", "--task-id", "task-abc", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["last_frame_path"], str(self.out / "happywan-task-abc-last-frame.jpg"))
        self.assertTrue((self.out / "happywan-task-abc-last-frame.jpg").is_file())

    def test_query_single_succeeded_downloads_last_frame(self):
        self.server.state.poll_count = 2
        self.server.state.force_last_frame = True
        rc, data, _ = self.run_cli("query", "--task-id", "task-abc")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["last_frame_path"], str(self.out / "happywan-task-abc-last-frame.jpg"))
        self.assertTrue((self.out / "happywan-task-abc-last-frame.jpg").is_file())

    def test_last_frame_bad_url_does_not_fail_task(self):
        self.server.state.mode = "last_frame_badurl"
        rc, data, stderr = self.run_cli("generate", "--prompt", "x", "--return-last-frame", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["last_frame_url"], "file:///C:/example.jpg")
        self.assertNotIn("last_frame_path", data)
        self.assertIn("尾帧图片下载失败", stderr)
        self.assertTrue((self.out / "happywan-task-abc.mp4").is_file())

    # ---------- Codex 第二轮复审修复 ----------

    def test_output_conflict_with_config(self):
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--output", str(self.config))
        self.assertEqual(rc, 1)
        self.assertIn("不能指向输入文件", data["error"])
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertTrue(json.loads(self.config.read_text(encoding="utf-8")))

    def test_output_conflict_with_derived_last_frame_path(self):
        last_frame_input = self.dir / "x-last-frame.jpg"
        last_frame_input.write_bytes(b"\xff\xd8\xffsource")
        rc, data, _ = self.run_cli(
            "generate", "--prompt", "x", "--first-frame", str(last_frame_input),
            "--output", str(self.dir / "x.mp4"), "--return-last-frame",
        )
        self.assertEqual(rc, 1)
        self.assertIn("不能指向输入文件", data["error"])
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertEqual(last_frame_input.read_bytes(), b"\xff\xd8\xffsource")

    def test_redirect_is_not_followed_and_key_not_forwarded(self):
        self.server.state.mode = "redirect_create"
        rc, data, _ = self.run_cli("generate", "--prompt", "x")
        self.assertEqual(rc, 1)
        self.assertIs(data["ok"], False)
        self.assertEqual(data["http_status"], 302)
        self.assertEqual(self.requests_to("/evil"), [])
        self.assertNotIn("test-key", self.last_stdout)

    def test_truncated_download_is_rejected(self):
        self.server.state.mode = "truncated_video"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01"), "下载不完整")
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertIn("video_url", data)
        self.assertFalse((self.out / "happywan-task-abc.mp4").exists())
        leftovers = list(self.out.glob("*.part")) if self.out.exists() else []
        self.assertEqual(leftovers, [])

    def test_api_key_echo_in_error_is_redacted(self):
        self.server.state.create_error = (401, {"code": "InvalidApiKey", "message": "echo Authorization: Bearer test-key"})
        rc, data, stderr = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01")
        self.assertEqual(rc, 1)
        self.assertNotIn("test-key", self.last_stdout)
        self.assertNotIn("test-key", stderr)
        self.assertIn("***", data["error"])
        self.assertIn("***", data["response_body"])

    def test_api_key_echo_in_poll_error_is_redacted(self):
        self.server.state.mode = "query_502_echo"
        rc, data, stderr = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "30")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "POLL_ERROR")
        self.assertNotIn("test-key", self.last_stdout)
        self.assertNotIn("test-key", stderr)
        self.assertIn("***", data["response_body"])

    def test_reference_limit_boundaries_accepted(self):
        args = ["generate", "--dry-run", "--prompt", "x"]
        for _ in range(10):
            args += ["--reference-audio", "https://example.com/a.mp3"]
        for _ in range(50):
            args += ["--reference-image", "https://example.com/a.png"]
        for _ in range(10):
            args += ["--reference-video", "https://example.com/a.mp4"]
        rc, data, _ = self.run_cli(*args)
        self.assertEqual(rc, 0, data)
        media = data["request"]["body"]["input"]["media"]
        self.assertEqual(len(media), 70)

    def test_safe_name_sanitizes_task_id(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("happywan_mod", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.safe_name("../../evil"), "______evil")
        self.assertEqual(mod.safe_name("a/b c"), "a_b_c")
        self.assertEqual(mod.safe_name("task-abc_1"), "task-abc_1")

    # ---------- reference 模式 ----------

    def test_dry_run_reference_mode_media(self):
        audio = self.dir / "voice.mp3"
        audio.write_bytes(b"ID3fake-mp3-bytes")
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt-file", str(self.prompt_md),
            "--reference-image", str(self.image),
            "--reference-audio", str(audio),
            "--reference-video", "https://example.com/ref.mp4",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["parameters"]["reference_task_type"], "reference")
        media = body["input"]["media"]
        self.assertEqual([m["type"] for m in media], ["reference_image", "reference_video", "reference_audio"])
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(media[1]["url"], "https://example.com/ref.mp4")
        self.assertTrue(media[2]["url"].startswith("data:audio/mpeg;base64,"))

    def test_reference_mode_end_to_end_sends_audio_bytes(self):
        audio = self.dir / "voice.wav"
        audio_bytes = b"RIFFfake-wav-data"
        audio.write_bytes(audio_bytes)
        rc, data, _ = self.run_cli(
            "generate", "--prompt", "旁白（音色参考 @音频1）：早安。",
            "--reference-image", str(self.image), "--reference-audio", str(audio),
            "--poll-interval", "0.01",
        )
        self.assertEqual(rc, 0, data)
        creates = self.requests_to(CREATE_PATH)
        body = json.loads(creates[0]["body"].decode("utf-8"))
        self.assertEqual(body["parameters"]["reference_task_type"], "reference")
        media = body["input"]["media"]
        self.assertEqual([m["type"] for m in media], ["reference_image", "reference_audio"])
        import base64
        prefix, payload = media[1]["url"].split(",", 1)
        self.assertEqual(prefix, "data:audio/wav;base64")
        self.assertEqual(base64.b64decode(payload), audio_bytes)
        record = json.loads((self.out / "happywan-task-abc.task.json").read_text(encoding="utf-8"))
        self.assertEqual(record["parameters"]["reference_task_type"], "reference")

    def test_reference_and_frame_mixing_is_rejected(self):
        self.assert_cli_error((
            "generate", "--dry-run", "--prompt", "x",
            "--first-frame", str(self.image), "--reference-audio", "https://example.com/a.mp3",
        ), "不能和参考素材")
        self.assert_cli_error((
            "generate", "--dry-run", "--prompt", "x",
            "--last-frame", str(self.image), "--reference-image", str(self.image),
        ), "不能和参考素材")
        self.assertEqual(self.server.state.create_calls, 0)

    def test_reference_video_must_be_url(self):
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--reference-video", str(self.image)), "http(s) URL")

    def test_reference_audio_validation(self):
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--reference-audio", str(self.prompt_md)), "音频格式")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--reference-audio", str(self.dir / "missing.mp3")), "音频文件")
        big = self.dir / "big.mp3"
        with open(big, "wb") as fh:
            fh.truncate(15 * 1024 * 1024 + 1)
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--reference-audio", str(big)), "超过 15 MB")

    def test_reference_limits(self):
        args = ["generate", "--dry-run", "--prompt", "x"]
        for _ in range(11):
            args += ["--reference-audio", "https://example.com/a.mp3"]
        self.assert_cli_error(tuple(args), "最多 10 段")
        args = ["generate", "--dry-run", "--prompt", "x"]
        for _ in range(51):
            args += ["--reference-image", "https://example.com/a.png"]
        self.assert_cli_error(tuple(args), "最多 50 张")
        args = ["generate", "--dry-run", "--prompt", "x"]
        for _ in range(11):
            args += ["--reference-video", "https://example.com/a.mp4"]
        self.assert_cli_error(tuple(args), "最多 10 段")

    def test_query_single_pending_then_wait(self):
        rc, data, _ = self.run_cli("query", "--task-id", "task-abc")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["ok"], True)
        self.assertEqual(data["status"], "PENDING")
        self.assertEqual(self.server.state.download_calls, 0)

        rc, data, _ = self.run_cli("query", "--task-id", "task-abc", "--wait", "--poll-interval", "0.01")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(self.server.state.download_calls, 1)
        self.assertEqual(data["output_path"], str(self.out / "happywan-task-abc.mp4"))
        self.assertTrue((self.out / "happywan-task-abc.mp4").is_file())

    def test_query_single_succeeded_downloads(self):
        self.server.state.poll_count = 2
        rc, data, _ = self.run_cli("query", "--task-id", "task-abc")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(self.server.state.download_calls, 1)
        self.assertTrue((self.out / "happywan-task-abc.mp4").is_file())

    def test_query_single_error_includes_task_id(self):
        self.server.state.mode = "query_502"
        data = self.assert_cli_error(("query", "--task-id", "task-abc"), "HTTP 502")
        self.assertEqual(data["task_id"], "task-abc")

    def test_query_single_failed(self):
        self.server.state.mode = "failed"
        data = self.assert_cli_error(("query", "--task-id", "task-abc"), "FAILED")
        self.assertEqual(data["status"], "FAILED")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertEqual(data["output"]["code"], "InvalidParameter")

    def test_failed_task(self):
        self.server.state.mode = "failed"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01"), "FAILED")
        self.assertEqual(data["status"], "FAILED")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertEqual(data["output"]["code"], "InvalidParameter")
        self.assertEqual(data["output"]["message"], "bad prompt")
        self.assertEqual(self.server.state.download_calls, 0)

    def test_canceled_task(self):
        self.server.state.mode = "canceled"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01"), "CANCELED")
        self.assertEqual(data["status"], "CANCELED")
        self.assertEqual(data["task_id"], "task-abc")

    def test_unknown_status(self):
        self.server.state.mode = "unknown"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01"), "UNKNOWN")
        self.assertEqual(data["status"], "UNKNOWN")
        self.assertEqual(data["task_id"], "task-abc")

    def test_succeeded_without_video_url(self):
        self.server.state.mode = "no_video"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01"), "video_url")
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["task_id"], "task-abc")

    def test_download_html_is_rejected(self):
        self.server.state.mode = "download_html"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01"), "不是媒体文件")
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertIn("video_url", data)
        self.assertFalse((self.out / "happywan-task-abc.mp4").exists())

    def test_download_404_keeps_task_id(self):
        self.server.state.mode = "download_404"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01"), "下载失败")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertIn("video_url", data)

    def test_http_error(self):
        self.server.state.create_error = (401, {"code": "InvalidApiKey", "message": "Incorrect API key"})
        data = self.assert_cli_error(("generate", "--prompt", "x"), "HTTP 401")
        self.assertEqual(data["http_status"], 401)
        self.assertIn("InvalidApiKey", data["response_body"])

    def test_poll_timeout(self):
        self.server.state.mode = "running"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.05", "--max-wait", "0.12")
        self.assertEqual(rc, 1)
        self.assertIs(data["ok"], False)
        self.assertEqual(data["status"], "TIMEOUT")
        self.assertEqual(data["task_id"], "task-abc")
        self.assertIn("--task-id", data["error"])


if __name__ == "__main__":
    unittest.main()
