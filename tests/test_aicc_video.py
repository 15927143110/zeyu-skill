# coding=utf-8
"""aicc_video.py 的不花钱验证：--dry-run、参数校验、本地 mock 服务的端到端流程。"""

import base64
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "moma-aicc-video" / "scripts" / "aicc_video.py"

TASKS_PATH = "/api/v3/contents/generations/tasks"
TASK_ID = "cgt-test-1"
TASK_PATH = f"{TASKS_PATH}/{TASK_ID}"
VIDEO_PATH = "/files/video.mp4"
VIDEO_BYTES = b"FAKE-MP4-BYTES"
LAST_FRAME_PATH = "/files/last.jpg"
LAST_FRAME_BYTES = b"FAKE-JPEG-BYTES"
USAGE = {"completion_tokens": 108000, "total_tokens": 108000}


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
        self.last_create_body = None
        self.force_last_frame = False
        self.encrypted_video = False
        self.video_enc_bytes = None
        self.video_enc_dek = None
        self.encrypted_last_frame = False
        self.last_enc_bytes = None
        self.last_enc_dek = None
        self.result_output_format = None
        self.result_encrypted_key = False
        self.no_usage = False


class Handler(BaseHTTPRequestHandler):
    server_version = "MockAICC/1.0"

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

    def _succeeded_body(self):
        state = self.server.state
        body = {
            "id": TASK_ID,
            "model": (state.last_create_body or {}).get("model", "doubao-seedance-2.5-flash"),
            "status": "succeeded",
            "content": {"video_url": f"http://127.0.0.1:{self.server.server_port}{VIDEO_PATH}"},
            "created_at": 1786329995,
            "updated_at": 1786330364,
            "seed": 43602,
            "resolution": "720p",
            "ratio": "16:9",
            "duration": 5,
            "framespersecond": 24,
            "generate_audio": True,
            "output_format": state.result_output_format or "mp4",
        }
        if not state.no_usage:
            body["usage"] = USAGE
        if state.result_encrypted_key:
            body["encrypted_key"] = "fake-encrypted-key"
        if state.force_last_frame or (state.last_create_body or {}).get("return_last_frame"):
            body["content"]["last_frame_url"] = f"http://127.0.0.1:{self.server.server_port}{LAST_FRAME_PATH}"
        return body

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self._record(body)
        state = self.server.state
        if self.path == TASKS_PATH:
            state.create_calls += 1
            if state.mode == "create_drop":
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.connection.close()
                return
            if state.mode == "redirect_create":
                self._send_redirect(f"http://localhost:{self.server.server_port}/evil")
                return
            try:
                state.last_create_body = json.loads(body.decode("utf-8"))
            except (ValueError, AttributeError):
                state.last_create_body = None
            if state.create_error:
                status, obj = state.create_error
                self._send_json(status, obj)
                return
            self._send_json(200, {"id": TASK_ID, "model": (state.last_create_body or {}).get("model", "")})
        else:
            self._send_json(404, {"error": {"code": "NotFound", "message": self.path}})

    def do_GET(self):
        self._record(b"")
        state = self.server.state
        if self.path == "/evil":
            self._send_json(200, {"id": "evil", "model": "evil"})
            return
        if self.path.startswith(TASKS_PATH + "/"):
            state.query_calls += 1
            state.poll_count += 1
            if state.mode == "query_502":
                self._send_json(502, {"error": {"code": "BadGateway", "message": "upstream unavailable"}})
                return
            if state.mode == "query_401":
                self._send_json(401, {"errorCode": "UNAUTHORIZED", "errorMessage": "bad key"})
                return
            if state.mode == "query_502_echo":
                self._send_json(502, {"error": {"code": "BadGateway", "message": "echo Authorization: Bearer test-key-12345678"}})
                return
            if state.mode == "flaky" and state.poll_count == 1:
                self._send_json(502, {"error": {"code": "BadGateway", "message": "upstream unavailable"}})
                return
            if state.mode == "failed":
                self._send_json(200, {
                    "id": TASK_ID,
                    "model": "doubao-seedance-2.5-flash",
                    "status": "failed",
                    "error": {"code": "InvalidParameter.TaskTypeConstraint", "message": "duration not compatible"},
                })
                return
            if state.mode == "cancelled":
                self._send_json(200, {"id": TASK_ID, "model": "doubao-seedance-2.5-flash", "status": "cancelled"})
                return
            if state.mode == "running":
                self._send_json(200, {"id": TASK_ID, "model": "doubao-seedance-2.5-flash", "status": "running"})
                return
            if state.mode == "query_succeeded":
                self._send_json(200, self._succeeded_body())
                return
            n = state.poll_count
            if n == 1:
                self._send_json(200, {"id": TASK_ID, "model": "doubao-seedance-2.5-flash", "status": "queued"})
            elif n == 2:
                self._send_json(200, {"id": TASK_ID, "model": "doubao-seedance-2.5-flash", "status": "running"})
            else:
                self._send_json(200, self._succeeded_body())
        elif self.path == LAST_FRAME_PATH:
            if state.mode == "last_frame_404":
                self._send_json(404, {"error": {"code": "NoSuchKey", "message": "expired"}})
                return
            body = LAST_FRAME_BYTES
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            if state.encrypted_last_frame and state.last_enc_bytes:
                body = state.last_enc_bytes
                self.send_header("x-tos-meta-enc-dek", state.last_enc_dek)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == VIDEO_PATH:
            state.download_calls += 1
            if state.mode == "truncated_video":
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"SHORT-BYTES")
                return
            if state.mode == "download_html":
                data = b"<html><body>error</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            body = VIDEO_BYTES
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            if state.encrypted_video and state.video_enc_bytes:
                body = state.video_enc_bytes
                self.send_header("x-tos-meta-enc-dek", state.video_enc_dek)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._send_json(404, {"error": {"code": "NotFound", "message": self.path}})


class AiccVideoCliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.state = MockState()
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.rsa_private = rsa.generate_private_key(public_exponent=65537, key_size=4096)
        cls.rsa_public = cls.rsa_private.public_key()
        cls.other_private = rsa.generate_private_key(public_exponent=65537, key_size=4096)
        cls.priv_pem = cls.rsa_private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        cls.pub_pem = cls.rsa_public.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        cls.other_priv_pem = cls.other_private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        cls.other_pub_pem = cls.other_private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )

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
        self.last_image = self.dir / "last.png"
        self.last_image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fake-last-image")
        self.audio = self.dir / "voice.mp3"
        self.audio.write_bytes(b"ID3fake-mp3-bytes")
        self.extra_env = {}
        self.pub_path = self.dir / "keys" / "seedance_pub.pem"
        self.priv_path = self.dir / "keys" / "seedance_priv.pem"
        self.pub_path.parent.mkdir(parents=True, exist_ok=True)
        self.pub_path.write_bytes(self.pub_pem)
        self.priv_path.write_bytes(self.priv_pem)

    def tearDown(self):
        self.tmp.cleanup()

    def default_config(self):
        return {
            "api_key": "test-key-12345678",
            "model": "doubao-seedance-2.5-flash",
            "base_url": f"http://127.0.0.1:{self.port}",
            "output_dir": str(self.out),
            "request_timeout": 10,
            "defaults": {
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
            },
        }

    def write_config(self, **overrides):
        cfg = self.default_config()
        defaults = overrides.pop("defaults", None)
        cfg.update(overrides)
        if defaults:
            cfg["defaults"].update(defaults)
        self.config.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    def run_cli(self, *args):
        env = os.environ.copy()
        env.update(self.extra_env)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args, "--config", str(self.config)],
            cwd=str(self.dir),
            capture_output=True,
            timeout=60,
            env=env,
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

    @staticmethod
    def encrypt_blob(plaintext, public_key):
        dek = os.urandom(32)
        iv = os.urandom(12)
        ct = AESGCM(dek).encrypt(iv, plaintext, None)
        enc_dek = public_key.encrypt(
            dek,
            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        return iv + ct, quote(base64.b64encode(enc_dek).decode())

    def use_encrypted_video(self, plaintext=VIDEO_BYTES):
        blob, header = self.encrypt_blob(plaintext, self.rsa_public)
        self.server.state.encrypted_video = True
        self.server.state.video_enc_bytes = blob
        self.server.state.video_enc_dek = header

    def use_encrypted_last_frame(self, plaintext=LAST_FRAME_BYTES):
        blob, header = self.encrypt_blob(plaintext, self.rsa_public)
        self.server.state.encrypted_last_frame = True
        self.server.state.last_enc_bytes = blob
        self.server.state.last_enc_dek = header

    def install_sdk_stub(self):
        stub_dir = self.dir / "sdk_stub"
        pkg = stub_dir / "maas_seedance"
        pkg.mkdir(parents=True, exist_ok=True)
        log_path = self.dir / "sdk_stub_log.jsonl"
        (pkg / "__init__.py").write_text(stub_source, encoding="utf-8")
        existing = os.environ.get("PYTHONPATH", "")
        self.extra_env["PYTHONPATH"] = str(stub_dir) + (os.pathsep + existing if existing else "")
        self.extra_env["AICC_SDK_STUB_LOG"] = str(log_path)
        return log_path

    def sdk_events(self, log_path):
        if not Path(log_path).is_file():
            return []
        return [
            json.loads(line)
            for line in Path(log_path).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def write_record(self, task_id, video_encrypt, **extra):
        record = {
            "task_id": task_id,
            "model": "doubao-seedance-2.5-flash",
            "parameters": {"resolution": "720p", "ratio": "adaptive", "duration": 5, "output_format": "mp4"},
            "has_video_input": False,
            "video_encrypt": video_encrypt,
            "output_path": str((self.out / f"aicc-video-{task_id}.mp4").resolve()),
        }
        record.update(extra)
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / f"aicc-video-{task_id}.task.json").write_text(
            json.dumps(record, ensure_ascii=False), encoding="utf-8"
        )

    # ---------- dry-run 与参数校验 ----------

    def test_dry_run_text_to_video_defaults(self):
        self.write_config(api_key="")
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "一只小猫在草地上缓缓行走")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["ok"], True)
        self.assertIs(data["dry_run"], True)
        request = data["request"]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["url"], f"http://127.0.0.1:{self.port}{TASKS_PATH}")
        self.assertEqual(request["headers"]["Authorization"], "Bearer <未配置 api_key>")
        body = request["body"]
        self.assertEqual(body["model"], "doubao-seedance-2.5-flash")
        self.assertEqual(body["content"], [{"type": "text", "text": "一只小猫在草地上缓缓行走"}])
        self.assertEqual(body["resolution"], "720p")
        self.assertEqual(body["ratio"], "adaptive")
        self.assertEqual(body["duration"], 5)
        self.assertIs(body["generate_audio"], True)
        self.assertIs(body["watermark"], False)
        self.assertIs(body["return_last_frame"], False)
        self.assertEqual(body["priority"], 0)
        self.assertNotIn("omni_reference_task_type", body)
        self.assertEqual(body["output_format"], "mp4")
        self.assertEqual(data["warnings"], [])
        estimate = data["cost_estimate"]
        self.assertEqual(estimate["tokens"], 108000)
        self.assertEqual(estimate["cny"], 9.94)
        self.assertEqual(estimate["unit_price_cny_per_million_tokens"], 92)
        self.assertIs(estimate["has_video_input"], False)

    def test_dry_run_prompt_file_and_frames(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run",
            "--prompt-file", str(self.prompt_md),
            "--first-frame", str(self.image),
            "--last-frame", str(self.last_image),
        )
        self.assertEqual(rc, 0, data)
        content = data["request"]["body"]["content"]
        self.assertEqual([item["type"] for item in content], ["text", "image_url", "image_url"])
        self.assertEqual(content[0]["text"], "一只小猫在草地上缓缓行走，镜头平稳跟随")
        self.assertEqual(content[1]["role"], "first_frame")
        self.assertEqual(content[2]["role"], "last_frame")
        for item in content[1:]:
            self.assertTrue(item["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertIn("已省略", content[1]["image_url"]["url"])
        self.assertEqual(data["request"]["headers"]["Authorization"], "Bearer <API_KEY 已隐藏>")
        self.assertNotIn("omni_reference_task_type", data["request"]["body"])

    def test_omni_reference_task_type_only_sent_with_reference_inputs(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--reference-image", str(self.image),
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["request"]["body"]["omni_reference_task_type"], "auto")
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--first-frame", str(self.image),
        )
        self.assertEqual(rc, 0, data)
        self.assertNotIn("omni_reference_task_type", data["request"]["body"])

    def test_first_frame_only_without_prompt(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--first-frame", str(self.image))
        self.assertEqual(rc, 0, data)
        content = data["request"]["body"]["content"]
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]["role"], "first_frame")

    def test_dry_run_accepts_data_uri_and_asset(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x",
            "--first-frame", "data:image/png;base64,AAAA",
            "--reference-image", "asset://asset-123",
        )
        # 首帧和参考素材互斥
        self.assertEqual(rc, 1)
        self.assertIn("不能和参考素材", data["error"])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x",
            "--reference-image", "asset://asset-123",
            "--reference-image", "https://example.com/a.png",
        )
        self.assertEqual(rc, 0, data)
        urls = [item["image_url"]["url"] for item in data["request"]["body"]["content"] if item["type"] == "image_url"]
        self.assertEqual(urls, ["asset://asset-123", "https://example.com/a.png"])

    def test_validation_errors(self):
        self.assert_cli_error(("generate", "--dry-run", "--last-frame", str(self.last_image)), "必须和 --first-frame")
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--first-frame", str(self.image), "--reference-image", str(self.image)),
            "不能和参考素材",
        )
        self.assert_cli_error(("generate", "--dry-run"), "至少要提供提示词")
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--reference-audio", str(self.audio), "--model", "doubao-seedance-2.0"),
            "不支持仅传入音频",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--resolution", "1080p"),
            "不支持分辨率",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.0", "--resolution", "4k"),
            "不支持分辨率",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.0", "--duration", "16"),
            "4–15",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.5", "--duration", "31"),
            "4–30",
        )
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--duration", "3"), "4–30")
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.0", "--output-format", "mov"),
            "不支持 output_format",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--draft"),
            "仅 doubao-seedance-2.5 支持",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--draft-task", "cgt-draft-1"),
            "仅 doubao-seedance-2.5 支持",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--task-type", "edit", "--reference-video", "https://example.com/a.mp4"),
            "duration 仅支持 -1",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--task-type", "edit", "--reference-video", "https://example.com/a.mp4", "--duration", "-1", "--ratio", "16:9"),
            "仅支持 adaptive",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--task-type", "edit", "--duration", "-1"),
            "需要至少 1 个参考视频",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--task-type", "reference"),
            "需要至少 1 个参考素材",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.0", "--task-type", "reference", "--reference-image", str(self.image)),
            "仅 Seedance 2.5 系列支持",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--first-frame", str(self.image), "--ratio", "16:9"),
            "仅支持 adaptive",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--reference-video", str(self.video_path())),
            "只支持公网 http(s) URL",
        )
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--poll-interval", "0"), "大于 0")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--max-wait", "-1"), "≥ 0")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--timeout", "0"), "大于 0")

    def video_path(self):
        p = self.dir / "clip.mp4"
        p.write_bytes(b"fake-video")
        return str(p)

    def test_reference_limit_boundaries(self):
        args = ["generate", "--dry-run", "--prompt", "x"]
        for _ in range(10):
            args += ["--reference-image", "https://example.com/a.png"]
        for _ in range(5):
            args += ["--reference-video", "https://example.com/a.mp4"]
        for _ in range(5):
            args += ["--reference-audio", "https://example.com/a.mp3"]
        rc, data, _ = self.run_cli(*args)
        self.assertEqual(rc, 0, data)
        content = data["request"]["body"]["content"]
        self.assertEqual(len([c for c in content if c["type"] == "image_url"]), 10)
        self.assertEqual(len([c for c in content if c["type"] == "video_url"]), 5)
        self.assertEqual(len([c for c in content if c["type"] == "audio_url"]), 5)
        self.assertIs(data["cost_estimate"]["has_video_input"], True)
        self.assertEqual(data["cost_estimate"]["unit_price_cny_per_million_tokens"], 56)
        args += ["--reference-image", "https://example.com/a.png"]
        rc, data, _ = self.run_cli(*args)
        self.assertEqual(rc, 1)
        self.assertIn("参考图片最多 10 张", data["error"])
        args2 = ["generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.5"]
        for _ in range(31):
            args2 += ["--reference-image", "https://example.com/a.png"]
        rc, data, _ = self.run_cli(*args2)
        self.assertEqual(rc, 1)
        self.assertIn("参考图片最多 30 张", data["error"])
        args3 = ["generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.0"]
        for _ in range(10):
            args3 += ["--reference-image", "https://example.com/a.png"]
        rc, data, _ = self.run_cli(*args3)
        self.assertEqual(rc, 1)
        self.assertIn("参考图片最多 9 张", data["error"])

    def test_audio_only_supported_on_25_series(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--reference-audio", str(self.audio))
        self.assertEqual(rc, 0, data)
        content = data["request"]["body"]["content"]
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]["type"], "audio_url")
        self.assertEqual(content[0]["role"], "reference_audio")

    def test_draft_forces_480p(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.5",
            "--draft", "--resolution", "1080p",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["resolution"], "480p")
        self.assertIs(body["draft"], True)

    def test_draft_task_content(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.5",
            "--draft-task", "cgt-draft-1",
        )
        self.assertEqual(rc, 0, data)
        content = data["request"]["body"]["content"]
        self.assertEqual(content[-1], {"type": "draft_task", "draft_task": {"id": "cgt-draft-1"}})
        self.assert_cli_error(
            ("generate", "--dry-run", "--model", "doubao-seedance-2.5", "--draft-task", "cgt-draft-1"),
            "需要提供提示词",
        )

    def test_edit_payload_valid(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.5",
            "--reference-video", "https://example.com/src.mp4",
            "--task-type", "edit", "--duration", "-1",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["omni_reference_task_type"], "edit")
        self.assertEqual(body["ratio"], "adaptive")
        self.assertEqual(body["duration"], -1)
        self.assertEqual(body["content"][1]["role"], "reference_video")
        self.assertIs(data["cost_estimate"]["has_video_input"], True)

    def test_model_20_body_omits_25_only_params(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.0")
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["model"], "doubao-seedance-2.0")
        self.assertNotIn("omni_reference_task_type", body)
        self.assertNotIn("output_format", body)
        self.assertNotIn("draft", body)
        self.assertEqual(data["cost_estimate"]["unit_price_cny_per_million_tokens"], 92)

    def test_25_model_4k_and_mov_supported(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.5",
            "--resolution", "4k", "--output-format", "mov",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["resolution"], "4k")
        self.assertEqual(body["output_format"], "mov")
        self.assertEqual(data["cost_estimate"]["unit_price_cny_per_million_tokens"], 62)

    def test_smart_duration_cost_range(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--duration", "-1")
        self.assertEqual(rc, 0, data)
        estimate = data["cost_estimate"]
        self.assertEqual(estimate["basis"], "duration_range")
        self.assertEqual(estimate["tokens_min"], 86400)
        self.assertEqual(estimate["tokens_max"], 648000)
        self.assertIn("cny_min", estimate)
        self.assertIn("cny_max", estimate)

    def test_config_defaults_and_unknown_keys(self):
        self.write_config(
            model="doubao-seedance-2.5",
            extra_key="ignored",
            defaults={"duration": 10, "watermark": True, "generate_audio": False, "resolution": "4k", "bogus": 1},
        )
        rc, data, stderr = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["model"], "doubao-seedance-2.5")
        self.assertEqual(body["duration"], 10)
        self.assertEqual(body["resolution"], "4k")
        self.assertIs(body["watermark"], True)
        self.assertIs(body["generate_audio"], False)
        self.assertIn("未识别的键", stderr)
        self.assertIn("extra_key", stderr)
        self.assertIn("bogus", stderr)

    def test_missing_api_key(self):
        self.write_config(api_key="")
        self.assert_cli_error(("generate", "--prompt", "x"), "缺少 api_key")

    def test_bad_model_in_config(self):
        self.write_config(model="AICC-doubao-seedance-2.5")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x"), "必须是")

    def test_bad_base_url_and_non_utf8_config(self):
        self.write_config(base_url="ftp://example.com")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x"), "base_url")
        self.config.write_bytes(b"\xff\xfe\x00")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x"), "UTF-8")

    def test_non_utf8_prompt_file(self):
        bad = self.dir / "bad.md"
        bad.write_bytes(b"\xff\xfe\x00")
        self.assert_cli_error(("generate", "--dry-run", "--prompt-file", str(bad)), "UTF-8")

    def test_argument_errors_are_json(self):
        self.assert_cli_error(("generate", "--no-such-flag"), "参数错误")

    def test_prompt_warning(self):
        long_prompt = "猫" * 501
        rc, data, stderr = self.run_cli("generate", "--dry-run", "--prompt", long_prompt)
        self.assertEqual(rc, 0, data)
        self.assertEqual(len(data["warnings"]), 1)
        self.assertIn("500", data["warnings"][0])
        self.assertIn("500", stderr)

    def test_content_warnings(self):
        dialogue = "旁白：“" + "字" * 40 + "”"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", dialogue)
        self.assertEqual(rc, 0, data)
        self.assertTrue(
            any("台词" in w and "超过所选时长 5 秒" in w and "经验估算" in w for w in data["warnings"]),
            data["warnings"],
        )

        timeline = "镜头 1（0–2 秒）：猫走。镜头 2（2–5 秒）：猫跳。镜头 3（5–9 秒）：猫坐下。"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", timeline)
        self.assertEqual(rc, 0, data)
        self.assertTrue(any("时间轴写到约 9 秒" in w for w in data["warnings"]), data["warnings"])
        self.assertTrue(any("3 个镜头" in w for w in data["warnings"]), data["warnings"])

        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", dialogue, "--no-generate-audio")
        self.assertTrue(any("音频已关闭" in w for w in data["warnings"]), data["warnings"])

        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", dialogue, "--duration", "-1")
        self.assertEqual(data["warnings"], [])

        # duration=-1 时仍按模型最大时长（2.5 Flash 30 秒）做上限检查
        long_dialogue = "旁白：“" + "字" * 200 + "”"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", long_dialogue, "--duration", "-1")
        self.assertTrue(any("模型最大时长 30 秒" in w for w in data["warnings"]), data["warnings"])

        # “无旁白、无台词”这类否定约束不应在关闭音频时误报
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "雨夜街道，无旁白、无台词，只有雨声", "--no-generate-audio",
        )
        self.assertEqual(data["warnings"], [])

        # 全角冒号的时间轴也能识别
        fullwidth = "镜头 1（0：00–0：02）：猫走。镜头 2（0：02–0：09）：猫跳。"
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", fullwidth)
        self.assertTrue(any("时间轴写到约 9 秒" in w for w in data["warnings"]), data["warnings"])

        # 更长距离的否定措辞同样不误报
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "雨夜街道，请不要在画面中出现任何旁白", "--no-generate-audio",
        )
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "雨夜街道，无需旁白", "--no-generate-audio",
        )
        self.assertEqual(data["warnings"], [])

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
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", prompt, "--duration", "5",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["warnings"], [])

        # 字幕/标语/文字标签后的引号不算台词，也不触发关闭音频告警
        captions = (
            "镜头 1：画面字幕：“本店活动持续 20 秒。” "
            "标语：“欢迎光临” 招牌写着：“老字号” 请勿吸烟。"
        )
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", captions, "--duration", "5",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", captions, "--duration", "5",
            "--no-generate-audio",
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
            "generate", "--dry-run", "--prompt", "人物参考 @图像2", "--reference-image", str(self.image),
        )
        self.assertEqual(rc, 0, data)
        self.assertTrue(
            any("@图像2" in w and "只提供了 1 个参考图" in w for w in data["warnings"]), data["warnings"]
        )
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "人物参考 @图像1", "--reference-image", str(self.image),
        )
        self.assertEqual(data["warnings"], [])
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "人物参考 @图0", "--reference-image", str(self.image),
        )
        self.assertTrue(any("@图0" in w and "不能用 0" in w for w in data["warnings"]), data["warnings"])

    def test_web_search_and_priority(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--web-search", "--priority", "9",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["tools"], [{"type": "web_search"}])
        self.assertEqual(body["priority"], 9)
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--priority", "10"), "0–9")

    # ---------- 端到端（mock 服务） ----------

    def test_generate_end_to_end(self):
        rc, data, stderr = self.run_cli(
            "generate", "--prompt", "一只小猫", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        self.assertIs(data["ok"], True)
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertEqual(data["model"], "doubao-seedance-2.5-flash")
        self.assertEqual(Path(data["output_path"]), (self.out / f"aicc-video-{TASK_ID}.mp4").resolve())
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)
        self.assertEqual(data["usage"], USAGE)
        self.assertEqual(data["actual"]["duration"], 5)
        self.assertEqual(data["actual"]["framespersecond"], 24)
        self.assertEqual(data["cost_estimate"]["tokens"], 108000)
        self.assertEqual(data["cost_estimate"]["cny"], 9.94)
        self.assertEqual(data["cost_estimate"]["basis"], "usage.completion_tokens")
        create = self.requests_to(TASKS_PATH)[0]
        self.assertEqual(create["headers"]["authorization"], "Bearer test-key-12345678")
        self.assertEqual(create["headers"]["content-type"], "application/json")
        self.assertEqual(json.loads(create["body"])["model"], "doubao-seedance-2.5-flash")
        downloads = self.requests_to(VIDEO_PATH)
        self.assertEqual(len(downloads), 1)
        self.assertNotIn("authorization", downloads[0]["headers"])
        record = json.loads((self.out / f"aicc-video-{TASK_ID}.task.json").read_text(encoding="utf-8"))
        self.assertEqual(record["task_id"], TASK_ID)
        self.assertEqual(record["model"], "doubao-seedance-2.5-flash")
        self.assertEqual(record["parameters"]["resolution"], "720p")
        self.assertIs(record["has_video_input"], False)
        self.assertEqual(record["output_path"], data["output_path"])
        self.assertEqual(self.server.state.create_calls, 1)
        self.assertEqual(self.server.state.query_calls, 3)

    def test_generate_return_last_frame_downloads(self):
        rc, data, _ = self.run_cli(
            "generate", "--prompt", "x", "--return-last-frame", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["last_frame_url"], f"http://127.0.0.1:{self.port}{LAST_FRAME_PATH}")
        self.assertEqual(Path(data["last_frame_path"]), (self.out / f"aicc-video-{TASK_ID}-last-frame.jpg").resolve())
        self.assertEqual(Path(data["last_frame_path"]).read_bytes(), LAST_FRAME_BYTES)
        self.assertIs(json.loads(self.requests_to(TASKS_PATH)[0]["body"])["return_last_frame"], True)

    def test_last_frame_download_failure_does_not_fail_task(self):
        self.server.state.mode = "last_frame_404"
        rc, data, stderr = self.run_cli(
            "generate", "--prompt", "x", "--return-last-frame", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        self.assertIs(data["ok"], True)
        self.assertIn("last_frame_url", data)
        self.assertNotIn("last_frame_path", data)
        self.assertIn("尾帧图片下载失败", stderr)

    def test_generate_resume_with_task_id(self):
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.out.joinpath(f"aicc-video-{TASK_ID}.mp4").unlink()
        self.server.state.reset()
        rc, data, stderr = self.run_cli("generate", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)
        self.assertNotIn("未找到任务", stderr)

    def test_generate_resume_without_record_warns_and_falls_back(self):
        rc, data, stderr = self.run_cli("generate", "--task-id", "cgt-unknown", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["task_id"], "cgt-unknown")
        self.assertIn("未找到任务", stderr)
        self.assertEqual(Path(data["output_path"]), (self.out / "aicc-video-cgt-unknown.mp4").resolve())
        self.assertEqual(self.server.state.create_calls, 0)

    def test_custom_output_path_and_resume(self):
        target = self.dir / "custom" / "my-video.mp4"
        rc, data, _ = self.run_cli(
            "generate", "--prompt", "x", "--output", str(target), "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(Path(data["output_path"]), target.resolve())
        self.assertTrue(target.is_file())
        self.server.state.reset()
        rc, data, _ = self.run_cli("generate", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.assertEqual(Path(data["output_path"]), target.resolve())
        self.assertEqual(self.server.state.create_calls, 0)

    def test_query_single_running(self):
        self.server.state.mode = "running"
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID)
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "running")
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertEqual(self.server.state.download_calls, 0)
        self.assertEqual(self.server.state.query_calls, 1)

    def test_query_wait_success(self):
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID, "--wait", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)
        self.assertEqual(self.server.state.create_calls, 0)

    def test_query_succeeded_downloads(self):
        self.server.state.mode = "query_succeeded"
        self.server.state.force_last_frame = True
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.assertIn("last_frame_path", data)
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)

    def test_query_failed(self):
        self.server.state.mode = "failed"
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID)
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertEqual(data["error_code"], "InvalidParameter.TaskTypeConstraint")
        self.assertIn("未成功", data["error"])

    def test_query_cancelled(self):
        self.server.state.mode = "cancelled"
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID)
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "cancelled")

    def test_generate_task_failed(self):
        self.server.state.mode = "failed"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertEqual(data["error_code"], "InvalidParameter.TaskTypeConstraint")
        self.assertEqual(json.loads(self.requests_to(TASKS_PATH)[0]["body"])["model"], "doubao-seedance-2.5-flash")

    def test_create_http_error_details(self):
        self.server.state.create_error = (400, {"error": {"code": "InvalidParameter", "message": "bad param", "type": "BadRequest"}})
        data = self.assert_cli_error(("generate", "--prompt", "x"), "HTTP 400")
        self.assertEqual(data["http_status"], 400)
        self.assertEqual(data["error_code"], "InvalidParameter")
        self.assertEqual(data["error_message"], "bad param")

    def test_transient_query_errors_are_retried(self):
        self.server.state.mode = "flaky"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(self.server.state.query_calls, 3)

    def test_persistent_query_errors_stop_with_task_id(self):
        self.server.state.mode = "query_502"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "poll_error")
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertEqual(self.server.state.query_calls, 3)

    def test_query_4xx_fails_fast(self):
        self.server.state.mode = "query_401"
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "poll_error")
        self.assertEqual(self.server.state.query_calls, 1)

    def test_truncated_download_is_rejected(self):
        self.server.state.mode = "truncated_video"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10"), "下载不完整")
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertIn("video_url", data)
        self.assertFalse((self.out / f"aicc-video-{TASK_ID}.mp4").exists())
        leftovers = list(self.out.glob("*.part")) if self.out.exists() else []
        self.assertEqual(leftovers, [])

    def test_download_html_is_rejected(self):
        self.server.state.mode = "download_html"
        data = self.assert_cli_error(("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10"), "不是媒体文件")
        self.assertEqual(data["status"], "succeeded")
        self.assertIn("video_url", data)

    def test_output_conflict_with_prompt_file(self):
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt-file", str(self.prompt_md), "--output", str(self.prompt_md)),
            "不能指向输入文件",
        )

    def test_output_conflict_with_derived_last_frame(self):
        conflict = self.dir / "out-last-frame.jpg"
        conflict.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--first-frame", str(conflict),
             "--output", str(self.dir / "out.mp4"), "--return-last-frame"),
            "不能指向输入文件",
        )

    def test_output_directory_errors(self):
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--output", str(self.dir) + "/"), "不能是目录")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--output", str(self.dir) + "/a.txt"), "以 .mp4 / .mov 结尾")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x", "--output", str(self.dir)), "是目录")

    def test_redirect_is_not_followed_and_key_not_forwarded(self):
        self.server.state.mode = "redirect_create"
        rc, data, _ = self.run_cli("generate", "--prompt", "x")
        self.assertEqual(rc, 1)
        self.assertIs(data["ok"], False)
        self.assertEqual(data["http_status"], 302)
        self.assertEqual(self.requests_to("/evil"), [])
        self.assertNotIn("test-key", self.last_stdout)

    def test_api_key_echo_in_error_is_redacted(self):
        self.server.state.create_error = (
            401,
            {"errorCode": "UNAUTHORIZED", "errorMessage": "echo Authorization: Bearer test-key-12345678"},
        )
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
        self.assertEqual(data["status"], "poll_error")
        self.assertNotIn("test-key", self.last_stdout)
        self.assertNotIn("test-key", stderr)
        self.assertIn("***", data["response_body"])

    def test_safe_name_sanitizes_task_id(self):
        spec = importlib.util.spec_from_file_location("aicc_video_mod", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.safe_name("../../evil"), "______evil")
        self.assertEqual(mod.safe_name("a/b c"), "a_b_c")
        self.assertEqual(mod.safe_name("cgt-20260810-abc_1"), "cgt-20260810-abc_1")


    # ---------- 加密调用 ----------

    def test_dry_run_encrypted_shows_headers_and_key_paths(self):
        self.write_config(video_encrypt=True)
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--reference-video", "https://example.com/a.mp4")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["video_encrypt"], True)
        headers = data["request"]["headers"]
        self.assertEqual(headers["Enable-TOS-Content-Result-Encryption"], "true")
        self.assertEqual(headers["X-Encryption-Algorithm"], "RSA_OAEP_4096_AES_256")
        self.assertIn("PK", headers)
        self.assertEqual(headers["Input-Has-Video"], "true")
        self.assertEqual(headers["Authorization"], "Bearer <API_KEY 已隐藏>")
        skill_root = SCRIPT.resolve().parent.parent
        self.assertEqual(data["encryption"]["public_key_path"], str(skill_root / "keys" / "seedance_pub.pem"))
        self.assertEqual(data["encryption"]["private_key_path"], str(skill_root / "keys" / "seedance_priv.pem"))
        self.assertIn("SDK", data["request"]["transport"])

    def test_dry_run_no_video_encrypt_override(self):
        self.write_config(video_encrypt=True)
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--no-video-encrypt")
        self.assertEqual(rc, 0, data)
        self.assertIs(data["video_encrypt"], False)
        self.assertNotIn("Enable-TOS-Content-Result-Encryption", data["request"]["headers"])
        self.assertNotIn("encryption", data)

    def test_plain_mode_input_has_video_header(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertNotIn("Input-Has-Video", data["request"]["headers"])
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--reference-video", "https://example.com/a.mp4")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["request"]["headers"]["Input-Has-Video"], "true")

    def test_encrypted_mode_without_sdk_errors(self):
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        # 本机可能已装官方 SDK：用 PYTHONPATH 里的同名包抛 ImportError，模拟“没装 SDK”的环境
        shadow = self.dir / "no_sdk"
        pkg = shadow / "maas_seedance"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text("raise ImportError('simulated missing SDK')\n", encoding="utf-8")
        self.extra_env["PYTHONPATH"] = str(shadow)
        data = self.assert_cli_error(("generate", "--prompt", "x"), "没有安装官方 AICC SDK")
        self.assertIn("video_encrypt", data["error"])
        self.assertEqual(self.server.state.create_calls, 0)

    def test_flash_encrypted_warning(self):
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x", "--video-encrypt")
        self.assertEqual(rc, 0, data)
        self.assertTrue(any("doubao-seedance-2.5-flash" in w and "不支持加密调用" in w for w in data["warnings"]))
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--video-encrypt", "--model", "doubao-seedance-2.5",
        )
        self.assertEqual(rc, 0, data)
        self.assertFalse(any("不支持加密调用" in w for w in data["warnings"]))

    def test_config_video_encrypt_type_error(self):
        self.write_config(video_encrypt="yes")
        self.assert_cli_error(("generate", "--dry-run", "--prompt", "x"), "video_encrypt 必须是 true / false")

    def test_encrypted_generate_end_to_end_with_stub_sdk(self):
        log_path = self.install_sdk_stub()
        self.use_encrypted_video()
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        rc, data, stderr = self.run_cli(
            "generate", "--prompt", "一只小猫", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, f"{data}\n{stderr}")
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)
        self.assertEqual(self.server.state.create_calls, 1)
        self.assertEqual(self.server.state.query_calls, 3)
        events = self.sdk_events(log_path)
        init = [e for e in events if e["event"] == "init"][0]
        self.assertEqual(init["base_url"], f"http://127.0.0.1:{self.port}/api/v3")
        self.assertEqual(init["model"], "doubao-seedance-2.5-flash")
        self.assertEqual(init["api_key"], "test-key-12345678")
        self.assertIs(init["enable_video_encrypt"], True)
        keys = [e for e in events if e["event"] == "set_keys"][0]
        self.assertEqual(keys["pub"], str(self.pub_path))
        self.assertEqual(keys["priv"], str(self.priv_path))
        self.assertIn("keys_loaded", [e["event"] for e in events])
        create = [e for e in events if e["event"] == "create"][0]
        self.assertEqual(create["data"]["content"][0]["text"], "一只小猫")
        self.assertEqual(create["data"]["resolution"], "720p")
        self.assertEqual(len([e for e in events if e["event"] == "query"]), 3)
        record = json.loads((self.out / f"aicc-video-{TASK_ID}.task.json").read_text(encoding="utf-8"))
        self.assertIs(record["video_encrypt"], True)
        self.assertEqual(record["public_key_path"], str(self.pub_path))
        self.assertEqual(record["private_key_path"], str(self.priv_path))
        self.assertEqual(data["cost_estimate"]["tokens"], 108000)
        self.assertNotIn("SDK-STDOUT-NOISE", self.last_stdout)
        self.assertIn("SDK-STDOUT-NOISE", stderr)
        timeouts = [e for e in events if e["event"] == "timeout"]
        self.assertTrue(timeouts)
        self.assertEqual(timeouts[0]["value"], 10.0)

    def test_encrypted_last_frame_decrypted(self):
        self.install_sdk_stub()
        self.use_encrypted_video()
        self.use_encrypted_last_frame()
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        rc, data, stderr = self.run_cli(
            "generate", "--prompt", "x", "--return-last-frame", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, f"{data}\n{stderr}")
        self.assertEqual(Path(data["last_frame_path"]).read_bytes(), LAST_FRAME_BYTES)

    def test_encrypted_wrong_private_key_fails_decrypt(self):
        self.install_sdk_stub()
        self.use_encrypted_video()
        self.pub_path.write_bytes(self.other_pub_pem)
        self.priv_path.write_bytes(self.other_priv_pem)
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "succeeded")
        self.assertIn("解密失败", data["error"])
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertFalse((self.out / f"aicc-video-{TASK_ID}.mp4").exists())
        leftovers = list(self.out.glob("*.part")) if self.out.exists() else []
        self.assertEqual(leftovers, [])

    def test_encrypted_auto_generates_keys_when_both_missing(self):
        log_path = self.install_sdk_stub()
        self.server.state.mode = "failed"
        new_pub = self.dir / "newkeys" / "sub" / "seedance_pub.pem"
        new_priv = self.dir / "newkeys" / "sub" / "seedance_priv.pem"
        self.write_config(video_encrypt=True, public_key_path=str(new_pub), private_key_path=str(new_priv))
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "failed")
        self.assertTrue(new_pub.is_file() and new_priv.is_file())
        events = self.sdk_events(log_path)
        self.assertIn("keys_missing", [e["event"] for e in events])
        keys = [e for e in events if e["event"] == "set_keys"][0]
        self.assertEqual(keys["pub"], str(new_pub))

    def test_encrypted_incomplete_keys_error(self):
        log_path = self.install_sdk_stub()
        self.priv_path.unlink()
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        data = self.assert_cli_error(("generate", "--prompt", "x"), "密钥对不完整")
        self.assertIn("seedance_priv.pem", data["error"])
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertNotIn("create", [e["event"] for e in self.sdk_events(log_path)])

    def test_encrypted_resume_requires_existing_keys(self):
        self.install_sdk_stub()
        self.write_record(TASK_ID, video_encrypt=True)
        missing_pub = self.dir / "missing" / "pub.pem"
        missing_priv = self.dir / "missing" / "priv.pem"
        self.write_config(public_key_path=str(missing_pub), private_key_path=str(missing_priv))
        rc, data, _ = self.run_cli("generate", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertIn("RSA 密钥对不存在", data["error"])
        self.assertEqual(self.server.state.query_calls, 0)
        self.assertFalse(missing_pub.exists() or missing_priv.exists())

    def test_encrypted_record_flag_used_for_query(self):
        self.install_sdk_stub()
        self.write_record(TASK_ID, video_encrypt=True)
        self.use_encrypted_video()
        self.write_config(
            video_encrypt=False,
            public_key_path=str(self.pub_path),
            private_key_path=str(self.priv_path),
        )
        rc, data, stderr = self.run_cli(
            "query", "--task-id", TASK_ID, "--wait", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, f"{data}\n{stderr}")
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertEqual(self.server.state.download_calls, 1)

    def test_encrypted_unencrypted_response_saved_raw(self):
        self.install_sdk_stub()
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        rc, data, stderr = self.run_cli(
            "generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, f"{data}\n{stderr}")
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)
        self.assertIn("x-tos-meta-enc-dek", stderr)

    def test_documented_first_frame_example_dry_run(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt-file", str(self.prompt_md),
            "--first-frame", str(self.image), "--duration", "8",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["model"], "doubao-seedance-2.5-flash")
        self.assertEqual(body["ratio"], "adaptive")
        self.assertEqual(body["duration"], 8)

    def test_cost_estimate_includes_input_video_seconds(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x",
            "--reference-video", "https://example.com/a.mp4",
            "--input-video-seconds", "5",
        )
        self.assertEqual(rc, 0, data)
        estimate = data["cost_estimate"]
        self.assertEqual(estimate["tokens"], 216000)
        self.assertEqual(estimate["cny"], 12.1)
        self.assertIs(estimate["input_video_seconds_included"], True)
        self.assertNotIn("incomplete", estimate)
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x",
            "--reference-video", "https://example.com/a.mp4",
        )
        self.assertEqual(rc, 0, data)
        estimate = data["cost_estimate"]
        self.assertEqual(estimate["tokens"], 108000)
        self.assertIs(estimate["input_video_seconds_included"], False)
        self.assertIs(estimate["incomplete"], True)
        self.assertIn("input-video-seconds", estimate["note"])
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--input-video-seconds", "-1"),
            "input_video_seconds",
        )

    def test_draft_and_draft_task_conflict(self):
        self.assert_cli_error(
            ("generate", "--dry-run", "--model", "doubao-seedance-2.5", "--prompt", "x",
             "--draft", "--draft-task", "cgt-draft-1"),
            "不能同时使用",
        )
        self.write_config(defaults={"draft": True})
        self.assert_cli_error(
            ("generate", "--dry-run", "--model", "doubao-seedance-2.5", "--prompt", "x",
             "--draft-task", "cgt-draft-1"),
            "不能同时使用",
        )

    def test_draft_task_requires_prompt_even_with_media(self):
        self.assert_cli_error(
            ("generate", "--dry-run", "--model", "doubao-seedance-2.5",
             "--reference-image", "https://example.com/a.png", "--draft-task", "cgt-draft-1"),
            "需要提供提示词",
        )

    def test_draft_task_sends_only_explicit_params(self):
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--model", "doubao-seedance-2.5", "--prompt", "x",
            "--draft-task", "cgt-draft-1",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(set(body), {"model", "content"})
        self.assertEqual(body["model"], "doubao-seedance-2.5")
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--model", "doubao-seedance-2.5", "--prompt", "x",
            "--draft-task", "cgt-draft-1", "--resolution", "1080p", "--duration", "10", "--no-watermark",
        )
        self.assertEqual(rc, 0, data)
        body = data["request"]["body"]
        self.assertEqual(body["resolution"], "1080p")
        self.assertEqual(body["duration"], 10)
        self.assertIs(body["watermark"], False)
        self.assertNotIn("ratio", body)
        self.assertNotIn("output_format", body)
        self.assertNotIn("omni_reference_task_type", body)

    def test_draft_task_dry_run_uses_inherited_record(self):
        self.write_record(
            "cgt-draft-1", False,
            model="doubao-seedance-2.5",
            parameters={"resolution": "480p", "ratio": "16:9", "duration": 10, "output_format": "mp4", "draft": True},
        )
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--model", "doubao-seedance-2.5", "--prompt", "x",
            "--draft-task", "cgt-draft-1",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["draft_task_inherited"]["resolution"], "480p")
        self.assertNotIn("draft", data["draft_task_inherited"])
        estimate = data["cost_estimate"]
        self.assertEqual(estimate["resolution"], "480p")
        self.assertEqual(estimate["ratio"], "16:9")
        self.assertIn("输出时长 10 秒", estimate["note"])
        self.assertIsNot(estimate.get("incomplete"), True)

        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--model", "doubao-seedance-2.5", "--prompt", "x",
            "--draft-task", "cgt-draft-1", "--duration", "5",
        )
        self.assertEqual(rc, 0, data)
        self.assertIn("输出时长 5 秒", data["cost_estimate"]["note"])

        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--model", "doubao-seedance-2.5", "--prompt", "x",
            "--draft-task", "cgt-missing",
        )
        self.assertEqual(rc, 0, data)
        self.assertIs(data["cost_estimate"]["incomplete"], True)
        self.assertEqual(data["cost_estimate"]["basis"], "draft_task_record_missing")
        self.assertNotIn("draft_task_inherited", data)

    def test_draft_task_submit_uses_inherited_effective_params(self):
        self.write_record(
            "cgt-draft-1", False,
            model="doubao-seedance-2.5",
            parameters={
                "resolution": "480p", "ratio": "16:9", "duration": 10,
                "output_format": "mov", "draft": True,
            },
        )
        rc, data, _ = self.run_cli(
            "generate", "--model", "doubao-seedance-2.5", "--prompt", "x",
            "--draft-task", "cgt-draft-1", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        body = self.server.state.last_create_body
        self.assertEqual(set(body), {"model", "content"})
        self.assertTrue(data["output_path"].endswith(".mov"), data["output_path"])
        record = json.loads(
            (self.out / f"aicc-video-{TASK_ID}.task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(record["parameters"]["resolution"], "480p")
        self.assertEqual(record["parameters"]["duration"], 10)
        self.assertEqual(record["parameters"]["output_format"], "mov")
        self.assertNotIn("draft", record["parameters"])

    def test_output_without_suffix_gets_extension(self):
        target = self.dir / "noext"
        rc, data, _ = self.run_cli(
            "generate", "--prompt", "x", "--output", str(target), "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(Path(data["output_path"]), target.with_name("noext.mp4").resolve())
        self.assertTrue(Path(data["output_path"]).is_file())

    def test_output_suffix_must_match_output_format(self):
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--output", str(self.dir / "a.mov")),
            "不一致",
        )
        self.assert_cli_error(
            ("generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.0",
             "--output", str(self.dir / "a.mov")),
            "不一致",
        )
        rc, data, _ = self.run_cli(
            "generate", "--dry-run", "--prompt", "x", "--model", "doubao-seedance-2.5",
            "--output-format", "mov", "--output", str(self.dir / "a.mov"),
        )
        self.assertEqual(rc, 0, data)

    def test_warnings_in_success_json(self):
        rc, data, _ = self.run_cli(
            "generate", "--prompt", "猫" * 501, "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(len(data["warnings"]), 1)
        self.assertIn("500", data["warnings"][0])

    def test_resume_and_query_output_conflict_checks(self):
        self.write_record(TASK_ID, video_encrypt=False)
        self.assert_cli_error(
            ("generate", "--task-id", TASK_ID, "--output", str(self.config)),
            "不能指向输入文件",
        )
        self.assert_cli_error(
            ("query", "--task-id", TASK_ID, "--output", str(self.config)),
            "不能指向输入文件",
        )
        self.assert_cli_error(
            ("query", "--task-id", TASK_ID, "--output", str(self.dir) + "/"),
            "不能是目录",
        )

    def test_resume_without_record_uses_server_output_format(self):
        self.server.state.mode = "query_succeeded"
        self.server.state.result_output_format = "mov"
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        self.assertEqual(Path(data["output_path"]), (self.out / f"aicc-video-{TASK_ID}.mov").resolve())

    def test_create_transport_error_is_marked_uncertain(self):
        self.server.state.mode = "create_drop"
        data = self.assert_cli_error(("generate", "--prompt", "x"), "可能已创建")
        self.assertIs(data.get("submitted_uncertain"), True)
        self.assertNotIn("http_status", data)

    def test_base_url_with_api_v3_suffix_is_normalized(self):
        self.write_config(base_url=f"http://127.0.0.1:{self.port}/api/v3")
        rc, data, stderr = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["request"]["url"], f"http://127.0.0.1:{self.port}{TASKS_PATH}")
        self.assertIn("/api/v3", stderr)

    def test_plain_download_rejects_encrypted_object(self):
        self.use_encrypted_video()
        rc, data, _ = self.run_cli("generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "succeeded")
        self.assertIn("下载对象是加密的", data["error"])
        self.assertEqual(data["task_id"], TASK_ID)
        self.assertFalse((self.out / f"aicc-video-{TASK_ID}.mp4").exists())
        leftovers = list(self.out.glob("*.part")) if self.out.exists() else []
        self.assertEqual(leftovers, [])

    def test_encrypted_task_detected_without_record(self):
        self.server.state.mode = "query_succeeded"
        self.server.state.result_encrypted_key = True
        self.use_encrypted_video()
        self.write_config(public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        rc, data, stderr = self.run_cli("query", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, f"{data}\n{stderr}")
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)
        self.assertIn("检测到加密任务", stderr)

    def test_encrypted_task_without_record_missing_key(self):
        self.server.state.mode = "query_succeeded"
        self.server.state.result_encrypted_key = True
        self.use_encrypted_video()
        self.write_config(
            public_key_path=str(self.dir / "missing" / "pub.pem"),
            private_key_path=str(self.dir / "missing" / "priv.pem"),
        )
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "succeeded")
        self.assertIn("找不到 RSA 私钥", data["error"])
        self.assertFalse((self.out / f"aicc-video-{TASK_ID}.mp4").exists())

    def test_encrypted_key_pair_mismatch_rejected_before_submit(self):
        log_path = self.install_sdk_stub()
        self.priv_path.write_bytes(self.other_priv_pem)
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        data = self.assert_cli_error(("generate", "--prompt", "x"), "不是同一对 RSA 密钥")
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertNotIn("create", [e["event"] for e in self.sdk_events(log_path)])

    def test_encrypted_2048_key_rejected(self):
        log_path = self.install_sdk_stub()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pub_path.write_bytes(key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ))
        self.priv_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ))
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        data = self.assert_cli_error(("generate", "--prompt", "x"), "4096")
        self.assertEqual(self.server.state.create_calls, 0)
        self.assertNotIn("create", [e["event"] for e in self.sdk_events(log_path)])

    def test_encrypted_query_4xx_fails_fast(self):
        self.install_sdk_stub()
        self.write_record(TASK_ID, video_encrypt=True)
        self.server.state.mode = "query_401"
        self.write_config(
            video_encrypt=False,
            public_key_path=str(self.pub_path),
            private_key_path=str(self.priv_path),
        )
        rc, data, _ = self.run_cli(
            "query", "--task-id", TASK_ID, "--wait", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 1)
        self.assertEqual(data["status"], "poll_error")
        self.assertEqual(self.server.state.query_calls, 1)

    def test_encrypted_custom_key_paths_saved_and_reused_on_resume(self):
        self.install_sdk_stub()
        self.use_encrypted_video()
        self.write_config(video_encrypt=True, public_key_path=str(self.pub_path), private_key_path=str(self.priv_path))
        rc, data, stderr = self.run_cli(
            "generate", "--prompt", "x", "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, f"{data}\n{stderr}")
        record = json.loads((self.out / f"aicc-video-{TASK_ID}.task.json").read_text(encoding="utf-8"))
        self.assertEqual(record["public_key_path"], str(self.pub_path))
        self.assertEqual(record["private_key_path"], str(self.priv_path))
        self.server.state.reset()
        self.server.state.mode = "query_succeeded"
        self.server.state.result_encrypted_key = True
        self.use_encrypted_video()
        self.write_config(
            video_encrypt=False,
            public_key_path=str(self.dir / "missing" / "pub.pem"),
            private_key_path=str(self.dir / "missing" / "priv.pem"),
        )
        rc, data, stderr = self.run_cli("query", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, f"{data}\n{stderr}")
        self.assertEqual(Path(data["output_path"]).read_bytes(), VIDEO_BYTES)

    def test_input_video_seconds_ignored_without_video_input(self):
        self.write_config(defaults={"input_video_seconds": 5})
        rc, data, _ = self.run_cli("generate", "--dry-run", "--prompt", "x")
        self.assertEqual(rc, 0, data)
        estimate = data["cost_estimate"]
        self.assertEqual(estimate["tokens"], 108000)
        self.assertEqual(estimate["input_video_seconds"], 0.0)
        self.assertIs(estimate["input_video_seconds_included"], True)

    def test_query_output_without_suffix(self):
        self.write_record(TASK_ID, video_encrypt=False)
        self.server.state.mode = "query_succeeded"
        rc, data, _ = self.run_cli(
            "query", "--task-id", TASK_ID, "--output", str(self.dir / "noext"), "--poll-interval", "0.01", "--max-wait", "10",
        )
        self.assertEqual(rc, 0, data)
        self.assertEqual(Path(data["output_path"]), (self.dir / "noext.mp4").resolve())

    def test_record_input_video_seconds_restored(self):
        self.write_record(TASK_ID, video_encrypt=False, has_video_input=True, input_video_seconds=5)
        self.server.state.mode = "query_succeeded"
        self.server.state.no_usage = True
        rc, data, _ = self.run_cli("query", "--task-id", TASK_ID, "--poll-interval", "0.01", "--max-wait", "10")
        self.assertEqual(rc, 0, data)
        estimate = data["cost_estimate"]
        self.assertEqual(estimate["tokens"], 216000)
        self.assertEqual(estimate["cny"], 12.1)
        self.assertIs(estimate["input_video_seconds_included"], True)

    def test_empty_task_id_is_rejected(self):
        self.assert_cli_error(("generate", "--task-id", ""), "--task-id 不能为空")
        self.assertEqual(self.server.state.create_calls, 0)
        self.assert_cli_error(("query", "--task-id", ""), "--task-id 不能为空")
        self.assertEqual(self.server.state.query_calls, 0)


stub_source = r'''
import json
import os
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


class _VolcClient:
    def __init__(self):
        self._timeout = 120.0

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        self._timeout = value
        MaasSeedanceClient.log("timeout", value=value)


class MaasSeedanceClient:
    def __init__(self, maas_base_url, maas_api_key, maas_model, enable_video_encrypt=True):
        print("SDK-STDOUT-NOISE init")
        self.base_url = maas_base_url.rstrip("/")
        self.api_key = maas_api_key
        self.model = maas_model
        self.enable_video_encrypt = enable_video_encrypt
        self.volc_client = _VolcClient()
        self.log("init", base_url=self.base_url, api_key=maas_api_key, model=maas_model,
                 enable_video_encrypt=enable_video_encrypt)

    @staticmethod
    def log(event, **kwargs):
        with open(os.environ["AICC_SDK_STUB_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"event": event, **kwargs}, ensure_ascii=False) + "\n")

    def set_video_file_encrypt_key(self, public_key_path, private_key_path):
        self.log("set_keys", pub=public_key_path, priv=private_key_path)
        generated = False
        if not os.path.exists(public_key_path) or not os.path.exists(private_key_path):
            key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
            for path, data in (
                (private_key_path, key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )),
                (public_key_path, key.public_key().public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                )),
            ):
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(data)
            generated = True
        self.log("keys_missing" if generated else "keys_loaded")

    def _request(self, method, path, data=None):
        print("SDK-STDOUT-NOISE " + method)
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + self.api_key}
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
        req = urllib.request.Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return json.loads(raw)
            except ValueError:
                raise RuntimeError("sdk http error: " + raw)

    def create_video_generation_task(self, data):
        self.log("create", data=data)
        result = self._request("POST", "/contents/generations/tasks", data)
        return result.get("id")

    def query_video_generation_task(self, task_id):
        self.log("query", task_id=task_id)
        return self._request("GET", "/contents/generations/tasks/" + task_id)
'''


class RealSdkContractTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("maas_seedance"), "未安装官方 maas_seedance SDK，跳过真实 SDK 契约检查")
    def test_real_sdk_contract(self):
        import inspect
        from maas_seedance import MaasSeedanceClient
        params = inspect.signature(MaasSeedanceClient.__init__).parameters
        for name in ("maas_base_url", "maas_api_key", "maas_model", "enable_video_encrypt"):
            self.assertIn(name, params)
        for name in ("set_video_file_encrypt_key", "create_video_generation_task", "query_video_generation_task"):
            self.assertTrue(callable(getattr(MaasSeedanceClient, name, None)))


if __name__ == "__main__":
    unittest.main()
