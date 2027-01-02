# coding=utf-8
"""qwen_image.py 的不花钱验证：--dry-run、参数校验、本地 mock 服务的端到端流程。"""

import importlib.util
import json
import re
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "moma-qwen-image" / "scripts" / "qwen_image.py"

GENERATE_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
USAGE = {"image_count": 1, "width": 1024, "height": 1024}


def _png_chunk(ctype, data):
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)


def make_png(width=1, height=1):
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = (b"\x00" + b"\xff\x00\x00" * width) * height
    return signature + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", zlib.compress(raw)) + _png_chunk(b"IEND", b"")


PNG_BYTES = make_png()


class MockState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.requests = []
        self.generate_calls = 0
        self.download_calls = 0
        self.mode = "success"
        self.create_error = None
        self.request_id = "req-123"
        self.evil_hits = 0
        self.last_body = None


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
        if self.path == GENERATE_PATH:
            state.generate_calls += 1
            try:
                state.last_body = json.loads(body.decode("utf-8"))
            except (ValueError, AttributeError):
                state.last_body = None
            if state.mode == "redirect_create":
                self._send_redirect(f"http://localhost:{self.server.server_port}/evil")
                return
            if state.create_error:
                status, obj = state.create_error
                self._send_json(status, obj)
                return
            if state.mode == "api_code":
                self._send_json(200, {"code": "InvalidParameter", "message": "bad size", "request_id": "req-err"})
                return
            if state.mode == "no_images":
                self._send_json(200, {
                    "request_id": state.request_id,
                    "output": {"choices": [{"message": {"role": "assistant", "content": [{"text": "no image"}]}}]},
                    "usage": USAGE,
                })
                return
            n = 1
            if isinstance(state.last_body, dict):
                n = state.last_body.get("parameters", {}).get("n", 1)
                if not isinstance(n, int):
                    n = 1
            if state.mode == "single_image":
                n = 1
            if state.mode == "more_images":
                n = n + 1
            urls = [
                {"image": f"http://127.0.0.1:{self.server.server_port}/files/{i}.png"}
                for i in range(1, n + 1)
            ]
            payload = {
                "output": {
                    "choices": [{
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": urls},
                    }]
                },
                "usage": dict(USAGE, image_count=n),
            }
            if state.mode == "success_code_200":
                payload["code"] = "200"
            if state.request_id is not None:
                payload["request_id"] = state.request_id
            self._send_json(200, payload)
        else:
            self._send_json(404, {"code": "NotFound", "message": self.path})

    def do_GET(self):
        self._record(b"")
        state = self.server.state
        if self.path == "/evil":
            state.evil_hits += 1
            self._send_json(200, {"ok": True})
            return
        if self.path.startswith("/files/"):
            state.download_calls += 1
            index = self.path.rsplit("/", 1)[-1]
            if state.mode == "download_redirect_file":
                self._send_redirect("file:///C:/evil.png")
                return
            if state.mode == "download_404":
                self._send_json(404, {"code": "NoSuchKey", "message": "expired"})
                return
            if state.mode == "download_fail_second" and index == "2.png":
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
            if state.mode == "fake_png":
                data = b"<html>not a png</html>"
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if state.mode == "truncated":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"SHORT")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG_BYTES)))
            self.end_headers()
            self.wfile.write(PNG_BYTES)
        else:
            self._send_json(404, {"code": "NotFound", "message": self.path})


class QwenImageCliTest(unittest.TestCase):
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
        self.prompt_md.write_text("画一只橘猫，像素风格", encoding="utf-8")
        self.image = self.dir / "ref.png"
        self.image.write_bytes(PNG_BYTES)

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, api_key="test-key", **overrides):
        cfg = {
            "api_key": api_key,
            "model": "qwen/qwen-image-3.0",
            "base_url": f"http://127.0.0.1:{self.port}",
            "output_dir": str(self.out),
            "request_timeout": 30,
            "defaults": {
                "size": "auto",
                "n": 1,
                "negative_prompt": "",
                "prompt_extend": True,
                "watermark": False,
                "seed": None,
            },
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

    # ---------- dry-run 与参数 ----------

    def test_dry_run_defaults(self):
        self.write_config(api_key="")
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "画一只橘猫，像素风格")
        self.assertEqual(rc, 0)
        self.assertIs(data["ok"], True)
        self.assertIs(data["dry_run"], True)
        req = data["request"]
        self.assertEqual(req["url"], f"http://127.0.0.1:{self.port}{GENERATE_PATH}")
        self.assertEqual(req["headers"]["Authorization"], "Bearer <未配置 api_key>")
        self.assertEqual(req["headers"]["Content-Type"], "application/json")
        body = req["body"]
        self.assertEqual(body["model"], "qwen/qwen-image-3.0")
        self.assertEqual(body["input"], {
            "messages": [{"role": "user", "content": [{"text": "画一只橘猫，像素风格"}]}]
        })
        self.assertEqual(body["parameters"], {
            "n": 1,
            "prompt_extend": True,
            "watermark": False,
        })
        self.assertEqual(self.server.state.generate_calls, 0)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["cost_estimate"]["tier"], "2K")
        self.assertEqual(data["cost_estimate"]["cny"], 0.18)
        self.assertIs(data["cost_estimate"]["is_upper_bound"], True)

    def test_dry_run_without_config_uses_defaults(self):
        self.config.unlink()
        rc, data, stderr = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["dry_run"], True)
        self.assertEqual(data["request"]["url"], "https://moma.cmecloud.cn" + GENERATE_PATH)
        self.assertEqual(data["request"]["headers"]["Authorization"], "Bearer <未配置 api_key>")
        self.assertEqual(data["request"]["body"]["model"], "qwen/qwen-image-3.0")
        self.assertEqual(data["request"]["body"]["parameters"], {
            "n": 1,
            "prompt_extend": True,
            "watermark": False,
        })
        self.assertEqual(data["cost_estimate"]["output_count"], 1)
        self.assertEqual(data["cost_estimate"]["cny"], 0.18)
        self.assertTrue(any("未找到配置文件" in item for item in data["warnings"]))
        self.assertIn("未找到配置文件", stderr)
        self.assertEqual(self.server.state.generate_calls, 0)
        self.assert_cli_error(("--prompt", "x"), "找不到配置文件")

        self.config.write_text("{bad", encoding="utf-8")
        self.assert_cli_error(("--dry-run", "--prompt", "x"), "不是合法 JSON")
        self.config.unlink()
        self.config.mkdir()
        self.assert_cli_error(("--dry-run", "--prompt", "x"), "配置路径不是文件")

    def test_data_uri_validation(self):
        spec = importlib.util.spec_from_file_location("qwen_image", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        valid = [
            ("data:image/png;base64,AAAA", "data:image/png;base64,AAAA"),
            ("data:image/png;base64,AAA=", "data:image/png;base64,AAA="),
            ("data:image/png;base64,AA==", "data:image/png;base64,AA=="),
            ("data:IMAGE/PNG;BASE64,AAAA", "data:image/png;base64,AAAA"),
            ("data:image/jpeg;charset=utf-8;base64,AAAA", "data:image/jpeg;charset=utf-8;base64,AAAA"),
            ("data:image/png;base64, A A A A ", "data:image/png;base64,AAAA"),
            ('data:image/png;name="a;b";base64,AAAA', 'data:image/png;name="a;b";base64,AAAA'),
            ('data:image/png;name="a,b";base64,AAAA', 'data:image/png;name="a,b";base64,AAAA'),
            ('data:image/png;name="a b";base64,AAAA', 'data:image/png;name="a b";base64,AAAA'),
            ("data:image/png;name=foo'bar;base64,AAAA", "data:image/png;name=foo'bar;base64,AAAA"),
            ("data:image/png;name=foo*bar;base64,AAAA", "data:image/png;name=foo*bar;base64,AAAA"),
            ("data:image/png;name=foo~bar;base64,AAAA", "data:image/png;name=foo~bar;base64,AAAA"),
            ("data:image/png;name=foo%bar;base64,AAAA", "data:image/png;name=foo%bar;base64,AAAA"),
            ("data:image/png;name=foo{bar};base64,AAAA", "data:image/png;name=foo{bar};base64,AAAA"),
            ("data:image/vnd.test{1};base64,AAAA", "data:image/vnd.test{1};base64,AAAA"),
        ]
        for uri, expected in valid:
            with self.subTest(uri=uri):
                self.assertEqual(module.validate_data_uri(uri), expected)

        invalid = [
            ("data:image/png;base64", "缺少逗号"),
            ("data:image/png;base64,", "数据为空"),
            ("data:image/png;base64,not base64!", "base64"),
            ("data:image/png;base64,====", "base64"),
            ("data:image/png;base64,AAA", "base64"),
            ("data:image//png;base64,AAAA", "image/*"),
            ("data:image/png extra;base64,AAAA", "image/*"),
            ("data:image/;base64,AAAA", "image/*"),
            ("data:text/plain,abc", "image/*"),
            ("data:text/plain;base64,AAAA", "image/*"),
            ("data:image/png;base64x,AAAA", "base64"),
            ("data:image/png;base64=false,AAAA", "base64"),
            ("data:image/png;foo=base64,hello", "base64"),
            ("data:image/png,%ZZ", "base64"),
            ("data:image/png;base64;foo=bar,AAAA", "base64"),
            ("data:image/png;base64,AAAA extra!", "base64"),
            ("data:image/png;charset;base64,AAAA", "参数"),
            ("data:image/png;=utf-8;base64,AAAA", "参数"),
            ("data:image/png\n;base64,AAAA", "控制字符"),
            ("data:image/png;charset=utf-8\n;base64,AAAA", "控制字符"),
            ('data:image/png;name="x\ny";base64,AAAA', "控制字符"),
            ('data:image/png;name="x\ry";base64,AAAA', "控制字符"),
            ('data:image/png;name="unterminated;base64,AAAA', "引号未闭合"),
        ]
        for uri, needle in invalid:
            with self.subTest(uri=uri):
                with self.assertRaises(module.QwenImageError) as raised:
                    module.validate_data_uri(uri)
                self.assertIn(needle, str(raised.exception))

        self.server.state.reset()
        rc, data, _ = self.run_cli("--prompt", "x", "--image", "data:image/png;base64, A A A A ")
        self.assertEqual(rc, 0, data)
        content = self.server.state.last_body["input"]["messages"][0]["content"]
        self.assertEqual(content[0]["image"], "data:image/png;base64,AAAA")

    def test_cost_estimate_fixed_pro_and_auto(self):
        rc, data, _ = self.run_cli(
            "--dry-run", "--prompt", "x", "--size", "1024x1024", "--n", "2", "--image", str(self.image)
        )
        self.assertEqual(rc, 0, data)
        cost = data["cost_estimate"]
        self.assertEqual(cost["currency"], "CNY")
        self.assertEqual(cost["tier"], "1K")
        self.assertEqual(cost["output_unit_price"], 0.18)
        self.assertEqual(cost["output_count"], 2)
        self.assertEqual(cost["input_image_count"], 1)
        self.assertEqual(cost["input_unit_price"], 0.02)
        self.assertEqual(cost["cny"], 0.38)
        self.assertIs(cost["is_upper_bound"], False)

        rc, data, _ = self.run_cli(
            "--dry-run", "--prompt", "x", "--model", "qwen/qwen-image-3.0-pro", "--size", "1536x1536"
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["cost_estimate"]["tier"], "2K")
        self.assertEqual(data["cost_estimate"]["output_unit_price"], 0.5)
        self.assertEqual(data["cost_estimate"]["cny"], 0.5)
        self.assertIs(data["cost_estimate"]["is_upper_bound"], False)

        rc, data, _ = self.run_cli(
            "--dry-run", "--prompt", "x", "--model", "qwen/qwen-image-3.0-pro"
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["cost_estimate"]["tier"], "2K")
        self.assertEqual(data["cost_estimate"]["cny"], 0.5)
        self.assertIs(data["cost_estimate"]["is_upper_bound"], True)

    def test_dry_run_prompt_file_image_and_overrides(self):
        self.prompt_md.write_bytes("\ufeff画一只橘猫\r\n像素风格\r\n".encode("utf-8"))
        rc, data, _ = self.run_cli(
            "--dry-run", "--prompt-file", str(self.prompt_md),
            "--image", str(self.image), "--image", "https://example.com/ref.jpg",
            "--size", "2048x1152", "--n", "2", "--negative-prompt", "  blur  ",
            "--no-prompt-extend", "--watermark", "--seed", "0",
            "--model", "qwen/qwen-image-3.0-pro", "--timeout", "120",
        )
        self.assertEqual(rc, 0)
        body = data["request"]["body"]
        self.assertEqual(body["model"], "qwen/qwen-image-3.0-pro")
        content = body["input"]["messages"][0]["content"]
        self.assertEqual([list(item.keys())[0] for item in content], ["image", "image", "text"])
        self.assertTrue(content[0]["image"].startswith("data:image/png;base64,"))
        self.assertIn("<base64", content[0]["image"])
        self.assertEqual(content[1]["image"], "https://example.com/ref.jpg")
        self.assertEqual(content[2]["text"], "画一只橘猫\n像素风格")
        self.assertEqual(body["parameters"], {
            "size": "2048*1152",
            "n": 2,
            "negative_prompt": "blur",
            "prompt_extend": False,
            "watermark": True,
            "seed": 0,
        })

    def test_dry_run_data_uri_passthrough_masked(self):
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x", "--image", "data:image/png;base64,AAAA")
        self.assertEqual(rc, 0)
        url = data["request"]["body"]["input"]["messages"][0]["content"][0]["image"]
        self.assertTrue(url.startswith("data:image/png;base64,"))
        self.assertIn("<base64", url)

    def test_size_auto_when_empty_or_null(self):
        for value in ("", None):
            with self.subTest(size=value):
                self.write_config(defaults={"size": value})
                rc, data, _ = self.run_cli("--dry-run", "--prompt", "x")
                self.assertEqual(rc, 0)
                self.assertNotIn("size", data["request"]["body"]["parameters"])

    def test_size_auto_keyword_and_x_separator(self):
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x", "--size", "auto")
        self.assertEqual(rc, 0)
        self.assertNotIn("size", data["request"]["body"]["parameters"])
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x", "--size", "1024x1024")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["body"]["parameters"]["size"], "1024*1024")

    def test_config_defaults_applied(self):
        self.write_config(defaults={
            "size": "512*512", "n": 3, "negative_prompt": "lowres",
            "prompt_extend": False, "watermark": True, "seed": 42,
        })
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["body"]["parameters"], {
            "size": "512*512",
            "n": 3,
            "negative_prompt": "lowres",
            "prompt_extend": False,
            "watermark": True,
            "seed": 42,
        })

    def test_config_defaults_null(self):
        self.write_config(defaults=None)
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertNotIn("size", data["request"]["body"]["parameters"])

    def test_config_null_values_use_builtin_defaults(self):
        self.write_config(defaults={
            "size": None, "n": None, "negative_prompt": None,
            "prompt_extend": None, "watermark": None, "seed": None,
        })
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        params = data["request"]["body"]["parameters"]
        self.assertEqual(params, {"n": 1, "prompt_extend": True, "watermark": False})

    def test_validation_errors(self):
        cases = [
            (("--dry-run",), "必须提供提示词"),
            (("--dry-run", "--prompt", "   "), "提示词为空"),
            (("--dry-run", "--prompt", "x" * 25001), "超过上限"),
            (("--dry-run", "--prompt", "x", "--prompt-file", str(self.prompt_md)), "二选一"),
            (("--dry-run", "--prompt", "x", "--size", "1024"), "size 格式"),
            (("--dry-run", "--prompt", "x", "--size", "512*511"), "总像素"),
            (("--dry-run", "--prompt", "x", "--size", "2048*2049"), "总像素"),
            (("--dry-run", "--prompt", "x", "--size", "2304*256"), "宽高比"),
            (("--dry-run", "--prompt", "x", "--n", "0"), "n 必须"),
            (("--dry-run", "--prompt", "x", "--n", "7"), "n 必须"),
            (("--dry-run", "--prompt", "x", "--seed", "-1"), "seed"),
            (("--dry-run", "--prompt", "x", "--seed", "2147483648"), "seed"),
            (("--dry-run", "--prompt", "x", "--image", str(self.image), "--image", str(self.image),
              "--image", str(self.image), "--image", str(self.image)), "最多 3 张"),
            (("--dry-run", "--prompt", "x", "--image", str(self.dir / "missing.png")), "找不到图片文件"),
            (("--dry-run", "--prompt", "x", "--image", str(self.prompt_md)), "不支持的图片格式"),
            (("--dry-run", "--prompt", "x", "--image", "ftp://example.com/a.png"), "只支持本地路径"),
            (("--dry-run", "--prompt", "x", "--image", "file:///C:/a.png"), "只支持本地路径"),
            (("--dry-run", "--prompt", "x", "--image", "data:image/png;base64"), "data URI"),
            (("--dry-run", "--prompt", "x", "--image", "data:image/png;base64,not base64!"), "base64"),
            (("--dry-run", "--prompt", "x", "--image", "data:image/png;base64,===="), "base64"),
            (("--dry-run", "--prompt", "x", "--image", "data:image/;base64,AAAA"), "image/*"),
            (("--dry-run", "--prompt", "x", "--image", "data:text/plain,abc"), "image/*"),
            (("--dry-run", "--prompt", "x", "--timeout", "0"), "timeout"),
            (("--dry-run", "--prompt", "x", "--timeout", "nan"), "timeout"),
            (("--dry-run", "--prompt", "x", "--output", "out.jpg"), "PNG"),
            (("--dry-run", "--prompt", "x", "--n", "2", "--output", "out.png"), "必须是目录"),
            (("--dry-run", "--prompt", "x", "--n", "2", "--output", "out.jpg"), "必须是目录"),
            (("--dry-run", "--prompt", "x", "--n", "2", "--output", "out.txt"), "必须是目录"),
            (("--dry-run", "--prompt", "x", "--negative-prompt", "y" * 501), "negative_prompt"),
            (("--dry-run", "--prompt", "x", "--image", ""), "图片路径为空"),
            (("--dry-run", "--prompt-file", str(self.dir / "missing.md")), "找不到提示词文件"),
        ]
        for args, needle in cases:
            with self.subTest(args=args):
                self.assert_cli_error(args, needle)

    def test_config_validation_errors(self):
        cases = [
            ({"model": "foo/bar"}, "model"),
            ({"model": 0}, "model"),
            ({"base_url": "ftp://example.com"}, "base_url"),
            ({"base_url": False}, "base_url"),
            ({"base_url": 0}, "base_url"),
            ({"request_timeout": 0}, "request_timeout"),
            ({"request_timeout": "300"}, "request_timeout"),
            ({"request_timeout": True}, "request_timeout"),
            ({"defaults": []}, "defaults"),
            ({"output_dir": 123}, "output_dir"),
            ({"api_key": 123}, "api_key"),
            ({"defaults": {"n": True}}, "n 必须"),
            ({"defaults": {"n": "2"}}, "n 必须"),
            ({"defaults": {"size": 1024}}, "size"),
            ({"defaults": {"negative_prompt": 123}}, "negative_prompt"),
            ({"defaults": {"prompt_extend": "yes"}}, "prompt_extend"),
            ({"defaults": {"watermark": 1}}, "watermark"),
            ({"defaults": {"seed": True}}, "seed"),
        ]
        for overrides, needle in cases:
            with self.subTest(overrides=overrides):
                self.write_config(**overrides)
                self.assert_cli_error(("--dry-run", "--prompt", "x"), needle)

    def test_model_cli_overrides_bad_config_model(self):
        self.write_config(model="foo/bar")
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x", "--model", "qwen/qwen-image-3.0-pro")
        self.assertEqual(rc, 0)
        self.assertEqual(data["request"]["body"]["model"], "qwen/qwen-image-3.0-pro")

    def test_argument_errors_are_json(self):
        for args in (("--n", "abc"), ("--unknown",), ("--seed",), ("bogus",)):
            with self.subTest(args=args):
                self.assert_cli_error(args, "参数错误")

    def test_non_utf8_prompt_and_config(self):
        bad = self.dir / "gbk.md"
        bad.write_bytes("中文提示词".encode("gbk"))
        self.assert_cli_error(("--dry-run", "--prompt-file", str(bad)), "UTF-8")
        self.config.write_bytes('{"api_key": "中文"}'.encode("gbk"))
        self.assert_cli_error(("--dry-run", "--prompt", "x"), "UTF-8")

    def test_missing_api_key(self):
        self.write_config(api_key="")
        self.assert_cli_error(("--prompt", "x"), "api_key")
        self.assertEqual(self.server.state.generate_calls, 0)

    def test_prompt_token_estimate_warning(self):
        rc, data, stderr = self.run_cli("--dry-run", "--prompt", "猫" * 801)
        self.assertEqual(rc, 0, data)
        self.assertIn("800 Token", stderr)
        self.assertTrue(any("800 Token" in item for item in data["warnings"]))

        rc, data, stderr = self.run_cli("--dry-run", "--prompt", "x" * 2000)
        self.assertEqual(rc, 0, data)
        self.assertNotIn("800 Token", stderr)
        self.assertEqual(data["warnings"], [])

    def test_prompt_token_estimate_boundaries_and_punctuation(self):
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "猫" * 800)
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["warnings"], [])

        for text_value in ("猫" * 801, "，" * 801):
            with self.subTest(kind=text_value[0]):
                rc, data, _ = self.run_cli("--dry-run", "--prompt", text_value)
                self.assertEqual(rc, 0, data)
                self.assertTrue(any("800 Token" in item for item in data["warnings"]))

        rc, data, _ = self.run_cli("--dry-run", "--prompt", "猫" * 4501)
        self.assertEqual(rc, 0, data)
        self.assertTrue(any("4500" in item for item in data["warnings"]))

    def test_negative_prompt_limit(self):
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x", "--negative-prompt", "y" * 500)
        self.assertEqual(rc, 0, data)
        self.assertEqual(len(data["request"]["body"]["parameters"]["negative_prompt"]), 500)
        self.assert_cli_error(("--dry-run", "--prompt", "x", "--negative-prompt", "y" * 501), "negative_prompt")

    def test_boundary_values_accepted(self):
        for size, n, seed in (("512*512", 6, 2147483647), ("2048*2048", 6, 2147483647), ("2048*256", 1, 0)):
            with self.subTest(size=size):
                rc, data, _ = self.run_cli(
                    "--dry-run", "--prompt", "x" * 25000, "--size", size, "--n", str(n), "--seed", str(seed),
                    "--negative-prompt", "y" * 500,
                )
                self.assertEqual(rc, 0, data)
                params = data["request"]["body"]["parameters"]
                self.assertEqual(params["size"], size.replace("x", "*"))
                self.assertEqual(params["n"], n)
                self.assertEqual(params["seed"], seed)

    def test_config_bom_and_base_url_trailing_slash(self):
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        cfg["base_url"] = f"http://127.0.0.1:{self.port}/"
        self.config.write_bytes(b"\xef\xbb\xbf" + json.dumps(cfg, ensure_ascii=False).encode("utf-8"))
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["request"]["url"], f"http://127.0.0.1:{self.port}{GENERATE_PATH}")

    def test_config_unknown_keys_warn(self):
        self.write_config(defalts={"n": 2})
        rc, data, stderr = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertIn("未识别的键", stderr)
        self.assertIn("defalts", stderr)
        self.assertIn("合法键", stderr)
        self.assertTrue(any("defalts" in item for item in data["warnings"]))

        self.write_config(defaults={"n": 1, "sizee": "1024*1024"})
        rc, data, stderr = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertIn("未识别的键", stderr)
        self.assertIn("sizee", stderr)
        self.assertTrue(any("sizee" in item for item in data["warnings"]))

    def test_non_loopback_http_warns_in_json(self):
        self.write_config(base_url="http://example.com")
        rc, data, stderr = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertIn("明文", stderr)
        self.assertTrue(any("明文" in item for item in data["warnings"]))
        self.assertTrue(data["request"]["url"].startswith("http://example.com/"))

    def test_non_loopback_http_submit_requires_explicit_flag(self):
        self.write_config(base_url="http://example.com")
        data = self.assert_cli_error(("--prompt", "x"), "allow-insecure-http")
        self.assertIn("明文", data["error"])
        self.assertEqual(self.server.state.generate_calls, 0)

    def test_short_api_key_rejected_for_submit(self):
        self.write_config(api_key="k")
        self.assert_cli_error(("--prompt", "x"), "api_key 过短")
        self.assertEqual(self.server.state.generate_calls, 0)

    def test_zero_byte_image(self):
        empty = self.dir / "empty.png"
        empty.write_bytes(b"")
        self.assert_cli_error(("--dry-run", "--prompt", "x", "--image", str(empty)), "图片文件为空")

    def test_input_image_too_large(self):
        big = self.dir / "big.png"
        with big.open("wb") as handle:
            handle.truncate(10 * 1024 * 1024 + 1)
        self.assert_cli_error(("--dry-run", "--prompt", "x", "--image", str(big)), "超过 10 MB")

    def test_output_conflict_with_input(self):
        data = self.assert_cli_error(
            ("--dry-run", "--prompt", "x", "--image", str(self.image), "--output", str(self.image)),
            "不能指向输入文件",
        )
        self.assertIn("ref.png", data["error"])
        self.assert_cli_error(
            ("--dry-run", "--prompt", "x", "--image", str(self.image), "--output", str(self.dir / "ref")),
            "不能指向输入文件",
        )

    def test_multiple_output_path_must_be_directory(self):
        blocked = self.dir / "blocked"
        blocked.write_text("x", encoding="utf-8")
        self.assert_cli_error(("--dry-run", "--prompt", "x", "--n", "2", "--output", str(blocked)), "不是目录")

    def test_output_preflight_blocks_bad_parent_before_post(self):
        blocked = self.dir / "blocked"
        blocked.write_text("x", encoding="utf-8")
        for output in (str(blocked) + "/", str(blocked / "child.png")):
            with self.subTest(output=output):
                self.assert_cli_error(("--prompt", "x", "--output", output), "不是目录")
                self.assertEqual(self.server.state.generate_calls, 0)

    def test_bad_output_dir_blocks_before_post(self):
        blocked = self.dir / "blocked"
        blocked.write_text("x", encoding="utf-8")
        self.write_config(output_dir=str(blocked))
        self.assert_cli_error(("--prompt", "x"), "不是目录")
        self.assertEqual(self.server.state.generate_calls, 0)

    def test_output_dir_created_before_post(self):
        newdir = self.dir / "newdir"
        rc, data, _ = self.run_cli("--prompt", "x", "--output", str(newdir) + "/")
        self.assertEqual(rc, 0, data)
        self.assertTrue(newdir.is_dir())
        self.assertEqual(data["output_paths"], [str((newdir / "qwen-image-req-123.png").resolve())])

        self.server.state.reset()
        drydir = self.dir / "drydir"
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x", "--output", str(drydir) + "/")
        self.assertEqual(rc, 0, data)
        self.assertFalse(drydir.exists())

    def test_short_api_key_does_not_break_json(self):
        self.write_config(api_key="k")
        rc, data, _ = self.run_cli("--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0)
        self.assertIs(data["ok"], True)
        self.assertIs(data["dry_run"], True)
        self.assertEqual(data["request"]["headers"]["Authorization"], "Bearer <API_KEY 已隐藏>")

    def test_quoted_api_key_redacted_in_error(self):
        self.write_config(api_key='abcd"efgh')
        self.server.state.create_error = (401, {
            "code": "InvalidApiKey",
            "message": 'echo Authorization: Bearer abcd"efgh',
        })
        data = self.assert_cli_error(("--prompt", "x"), "HTTP 401")
        self.assertNotIn('abcd"efgh', self.last_stdout)
        self.assertIn("***", data["message"])

    def test_short_secret_does_not_pollute_structured_values(self):
        spec = importlib.util.spec_from_file_location("qwen_image", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module._SECRETS[:] = ["q"]
        data = module.sanitize({"model": "qwen/qwen-image-3.0-pro", "request_id": "req-q-1"})
        self.assertEqual(data["model"], "qwen/qwen-image-3.0-pro")
        self.assertEqual(data["request_id"], "req-q-1")
        module._SECRETS[:] = ["secret-key-1234"]
        data = module.sanitize({"message": "echo secret-key-1234"})
        self.assertEqual(data["message"], "echo ***")

    # ---------- 端到端（mock 服务） ----------

    def test_generate_end_to_end_text_to_image(self):
        rc, data, stderr = self.run_cli("--prompt-file", str(self.prompt_md))
        self.assertEqual(rc, 0, data)
        self.assertIs(data["ok"], True)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["model"], "qwen/qwen-image-3.0")
        self.assertEqual(data["request_id"], "req-123")
        self.assertEqual(data["image_count"], 1)
        expected = (self.out / "qwen-image-req-123.png").resolve()
        self.assertEqual(data["output_paths"], [str(expected)])
        self.assertEqual(expected.read_bytes(), PNG_BYTES)
        self.assertEqual(data["usage"], USAGE)
        self.assertEqual(data["input_images"], 0)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["cost_estimate"]["tier"], "1K")
        self.assertEqual(data["cost_estimate"]["cny"], 0.18)
        self.assertEqual(data["cost_estimate"]["output_count"], 1)

        calls = self.requests_to(GENERATE_PATH)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call["headers"]["authorization"], "Bearer test-key")
        self.assertEqual(call["headers"]["content-type"], "application/json")
        self.assertNotIn("x-dashscope-async", call["headers"])
        body = json.loads(call["body"].decode("utf-8"))
        self.assertEqual(body["model"], "qwen/qwen-image-3.0")
        self.assertEqual(body["input"]["messages"][0]["content"], [{"text": "画一只橘猫，像素风格"}])
        self.assertEqual(body["parameters"], {
            "n": 1, "prompt_extend": True, "watermark": False,
        })

        downloads = self.requests_to("/files/1.png")
        self.assertEqual(len(downloads), 1)
        self.assertNotIn("authorization", downloads[0]["headers"])
        self.assertNotIn("test-key", self.last_stdout)
        self.assertNotIn("test-key", stderr)

    def test_generate_end_to_end_multi_image_edit(self):
        custom = self.dir / "custom"
        rc, data, _ = self.run_cli(
            "--prompt-file", str(self.prompt_md), "--image", str(self.image),
            "--n", "2", "--output", str(custom),
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["image_count"], 2)
        self.assertEqual(data["input_images"], 1)
        expected = [
            str((custom / "qwen-image-req-123-1.png").resolve()),
            str((custom / "qwen-image-req-123-2.png").resolve()),
        ]
        self.assertEqual(data["output_paths"], expected)
        for path in expected:
            self.assertEqual(Path(path).read_bytes(), PNG_BYTES)
        body = self.server.state.last_body
        content = body["input"]["messages"][0]["content"]
        self.assertEqual(len(content), 2)
        self.assertTrue(content[0]["image"].startswith("data:image/png;base64,"))
        self.assertEqual(content[1]["text"], "画一只橘猫，像素风格")
        self.assertEqual(body["parameters"]["n"], 2)
        self.assertEqual(self.server.state.download_calls, 2)

    def test_output_rules(self):
        rc, data, _ = self.run_cli("--prompt", "x", "--output", str(self.dir / "poster"))
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["output_paths"], [str((self.dir / "poster.png").resolve())])

        self.server.state.reset()
        folder = self.dir / "folder"
        folder.mkdir()
        rc, data, _ = self.run_cli("--prompt", "x", "--output", str(folder))
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["output_paths"], [str((folder / "qwen-image-req-123.png").resolve())])

        self.server.state.reset()
        rc, data, _ = self.run_cli("--prompt", "x", "--output", str(self.dir / "exact.png"))
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["output_paths"], [str((self.dir / "exact.png").resolve())])

    def test_multi_output_existing_directory_named_like_png(self):
        folder = self.dir / "folder.png"
        folder.mkdir()
        rc, data, _ = self.run_cli("--prompt", "x", "--n", "2", "--output", str(folder))
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["output_paths"], [
            str((folder / "qwen-image-req-123-1.png").resolve()),
            str((folder / "qwen-image-req-123-2.png").resolve()),
        ])

        self.server.state.reset()
        dotted = self.dir / "out.v2"
        rc, data, _ = self.run_cli("--prompt", "x", "--n", "2", "--output", str(dotted) + "/")
        self.assertEqual(rc, 0, data)
        self.assertTrue(dotted.is_dir())
        self.assertEqual(data["output_paths"], [
            str((dotted / "qwen-image-req-123-1.png").resolve()),
            str((dotted / "qwen-image-req-123-2.png").resolve()),
        ])
        self.assert_cli_error(
            ("--dry-run", "--prompt", "x", "--n", "2", "--output", str(self.dir / "out.v3")),
            "必须是目录",
        )

        existing_dotted = self.dir / "existing.v2"
        existing_dotted.mkdir()
        rc, data, _ = self.run_cli(
            "--dry-run", "--prompt", "x", "--n", "2", "--output", str(existing_dotted)
        )
        self.assertEqual(rc, 0, data)
        for bad in (".out", "out.", "out.."):
            with self.subTest(output=bad):
                self.assert_cli_error(
                    ("--dry-run", "--prompt", "x", "--n", "2", "--output", str(self.dir / bad)),
                    "必须是目录",
                )
        self.assert_cli_error(
            ("--dry-run", "--prompt", "x", "--output", str(self.dir / "single.v2")),
            "PNG",
        )

    def test_output_overwrite_warning(self):
        target = self.dir / "existing.png"
        target.write_bytes(b"old")
        rc, data, stderr = self.run_cli("--prompt", "x", "--output", str(target))
        self.assertEqual(rc, 0, data)
        self.assertEqual(target.read_bytes(), PNG_BYTES)
        self.assertIn("将覆盖已存在的文件", stderr)

    def test_http_error_401_echo_redacted(self):
        self.server.state.create_error = (401, {
            "code": "InvalidApiKey",
            "message": "bad key echo Authorization: Bearer test-key",
            "request_id": "req-err",
        })
        data = self.assert_cli_error(("--prompt", "x"), "HTTP 401")
        self.assertEqual(data["http_status"], 401)
        self.assertEqual(data["code"], "InvalidApiKey")
        self.assertEqual(data["request_id"], "req-err")
        self.assertNotIn("test-key", self.last_stdout)
        self.assertIn("***", data["message"])

    def test_http_200_api_code_error(self):
        self.server.state.mode = "api_code"
        data = self.assert_cli_error(("--prompt", "x"), "InvalidParameter")
        self.assertEqual(data["code"], "InvalidParameter")
        self.assertEqual(data["request_id"], "req-err")

    def test_http_200_no_images(self):
        self.server.state.mode = "no_images"
        data = self.assert_cli_error(("--prompt", "x"), "没有图片")
        self.assertEqual(data["request_id"], "req-123")
        self.assertFalse(self.out.exists() and list(self.out.glob("*.png")))

    def test_cross_origin_redirect_not_followed(self):
        self.server.state.mode = "redirect_create"
        self.assert_cli_error(("--prompt", "x"), "HTTP 302")
        self.assertEqual(self.server.state.evil_hits, 0)
        self.assertNotIn("test-key", self.last_stdout)
        self.assertNotIn("test-key", self.run_cli("--prompt", "x")[2])

    def test_download_errors(self):
        for mode, needle in (
            ("download_html", "不是图片"),
            ("fake_png", "不是 PNG"),
            ("truncated", "下载不完整"),
            ("download_404", "HTTP 404"),
            ("download_redirect_file", "HTTP 302"),
        ):
            with self.subTest(mode=mode):
                self.server.state.reset()
                self.server.state.mode = mode
                data = self.assert_cli_error(("--prompt", "x"), needle)
                self.assertEqual(data["request_id"], "req-123")
                self.assertTrue(data["image_urls"])
                self.assertEqual(data["saved_paths"], [])
                self.assertFalse(list(self.out.glob("*.png")) if self.out.exists() else [])
                self.assertEqual(list(self.dir.rglob("*.part")), [])

    def test_partial_download_failure_reports_saved(self):
        self.server.state.mode = "download_fail_second"
        data = self.assert_cli_error(("--prompt", "x", "--n", "2"), "HTTP 404")
        self.assertEqual(len(data["image_urls"]), 2)
        self.assertEqual(len(data["saved_paths"]), 1)
        self.assertTrue(Path(data["saved_paths"][0]).is_file())
        self.assertEqual(len(data["output_paths"]), 2)
        self.assertEqual(data["cost_estimate"]["output_count"], 2)

    def test_download_recovery_from_result_json(self):
        self.server.state.mode = "download_fail_second"
        outdir = self.dir / "recover"
        data = self.assert_cli_error(("--prompt", "x", "--n", "2", "--output", str(outdir)), "HTTP 404")
        result_file = self.dir / "failed-result.json"
        result_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.server.state.generate_calls, 1)
        self.assertTrue(Path(data["saved_paths"][0]).is_file())

        self.server.state.reset()
        rc, recovered, _ = self.run_cli("--from-result", str(result_file))
        self.assertEqual(rc, 0, recovered)
        self.assertEqual(recovered["status"], "DOWNLOADED")
        self.assertEqual(recovered["image_count"], 2)
        self.assertEqual(recovered["output_paths"], data["output_paths"])
        self.assertEqual(self.server.state.generate_calls, 0)
        self.assertEqual(self.server.state.download_calls, 2)
        for path in recovered["output_paths"]:
            self.assertEqual(Path(path).read_bytes(), PNG_BYTES)

    def test_from_result_rejects_explicit_generation_flags(self):
        result_file = self.dir / "missing.json"
        for extra, needle in (
            (("--prompt", ""), "--prompt"),
            (("--prompt-file", str(self.prompt_md)), "--prompt-file"),
            (("--image", str(self.image)), "--image"),
            (("--dry-run",), "--dry-run"),
            (("--allow-insecure-http",), "--allow-insecure-http"),
            (("--output", ""), "--output"),
            (("--model", "qwen/qwen-image-3.0"), "--model"),
            (("--size", "auto"), "--size"),
            (("--n", "1"), "--n"),
            (("--negative-prompt", ""), "--negative-prompt"),
            (("--prompt-extend",), "--prompt-extend"),
            (("--no-prompt-extend",), "--no-prompt-extend"),
            (("--watermark",), "--watermark"),
            (("--no-watermark",), "--no-watermark"),
            (("--seed", "0"), "--seed"),
            (("--seed", "42"), "--seed"),
            (("--timeout", "30"), "--timeout"),
        ):
            with self.subTest(extra=extra):
                data = self.assert_cli_error(("--from-result", str(result_file), *extra), needle)
                self.assertIn("--from-result", data["error"])
        data = self.assert_cli_error(("--from-result", str(result_file)), "找不到结果文件")
        self.assertNotIn("--from-result", data["error"])
        bad_config = self.dir / "bad-config.json"
        bad_config.write_text("{bad", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--from-result", str(result_file), "--config", str(bad_config)],
            cwd=str(self.dir),
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        self.assertIn("找不到结果文件", data["error"])
        self.assertNotIn("JSON", data["error"])

    def test_more_images_than_requested_warns(self):
        self.server.state.mode = "more_images"
        rc, data, _ = self.run_cli("--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "SUCCEEDED")
        self.assertEqual(data["requested_count"], 1)
        self.assertEqual(data["actual_count"], 2)
        self.assertTrue(any("多于" in item for item in data["warnings"]))
        self.assertEqual(data["cost_estimate"]["output_count"], 2)

    def test_request_id_missing_uses_timestamp_name(self):
        self.server.state.request_id = None
        rc, data, _ = self.run_cli("--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["request_id"], "")
        name = Path(data["output_paths"][0]).name
        self.assertRegex(name, r"^qwen-image-\d{8}-\d{6}\.png$")

    def test_fewer_images_than_requested_still_names_by_directory(self):
        self.server.state.mode = "single_image"
        outdir = self.dir / "multi"
        rc, data, _ = self.run_cli("--prompt", "x", "--n", "2", "--output", str(outdir))
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "PARTIAL")
        self.assertEqual(data["image_count"], 1)
        self.assertEqual(data["requested_count"], 2)
        self.assertEqual(data["actual_count"], 1)
        self.assertEqual(data["output_paths"], [str((outdir / "qwen-image-req-123-1.png").resolve())])
        self.assertTrue(any("少于" in item for item in data["warnings"]))
        self.assertEqual(data["cost_estimate"]["output_count"], 1)

    def test_success_response_with_code_200(self):
        self.server.state.mode = "success_code_200"
        rc, data, _ = self.run_cli("--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["ok"], True)

    def test_long_request_id_is_truncated_in_filename(self):
        self.server.state.request_id = "a" * 100
        rc, data, _ = self.run_cli("--prompt", "x")
        self.assertEqual(rc, 0, data)
        name = Path(data["output_paths"][0]).name
        self.assertEqual(name, "qwen-image-" + "a" * 64 + ".png")

    def test_masked_data_uri_reports_payload_length(self):
        for uri, expected in (
            ("data:image/png;base64,AAAA", "data:image/png;base64,<base64 4 字符已省略>"),
            ('data:image/png;name="a,b";base64,AAAA', 'data:image/png;name="a,b";base64,<base64 4 字符已省略>'),
        ):
            with self.subTest(uri=uri):
                rc, data, _ = self.run_cli("--dry-run", "--prompt", "x", "--image", uri)
                self.assertEqual(rc, 0)
                url = data["request"]["body"]["input"]["messages"][0]["content"][0]["image"]
                self.assertEqual(url, expected)

    def test_download_redirect_handler_policy(self):
        spec = importlib.util.spec_from_file_location("qwen_image", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        handler = module.DownloadRedirectHandler()
        request = module.Request("https://a.example/files/1.png")
        self.assertIsNotNone(handler.redirect_request(request, None, 302, "Found", {}, "https://b.example/2.png"))
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", {}, "http://a.example/2.png"))
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", {}, "file:///C:/x.png"))


if __name__ == "__main__":
    unittest.main()
