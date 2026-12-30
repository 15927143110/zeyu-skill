"""ark_imagegen.py 回归测试。

运行：
  python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import ark_imagegen as mod

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class MockArkServer:
    def __init__(self) -> None:
        self.mode = "b64"
        self.posts: list[dict] = []
        self.gets: list[dict] = []
        self.expected_key = "test-key"
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def _send_json(self, status: int, obj: dict) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                recorder.posts.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("Authorization"),
                        "payload": payload,
                    }
                )
                if recorder.mode == "reflect-error":
                    authorization = self.headers.get("Authorization", "")
                    secret = authorization.removeprefix("Bearer ")
                    self._send_json(
                        401,
                        {"error": {"code": "AuthenticationError", "message": f"bad key {secret}"}},
                    )
                    return
                if self.path != "/api/plan/v3/images/generations":
                    self._send_json(404, {"error": {"code": "NotFound", "message": "bad path"}})
                    return
                if self.headers.get("Authorization") != f"Bearer {recorder.expected_key}":
                    self._send_json(401, {"error": {"code": "AuthenticationError", "message": "unauthorized"}})
                    return

                if recorder.mode == "url":
                    host = self.headers.get("Host")
                    self._send_json(
                        200,
                        {
                            "model": payload["model"],
                            "data": [{"url": f"http://{host}/asset.png", "output_format": "png"}],
                        },
                    )
                    return
                if recorder.mode == "jpeg_url":
                    host = self.headers.get("Host")
                    self._send_json(
                        200,
                        {
                            "model": payload["model"],
                            "data": [{"url": f"http://{host}/asset.jpg", "output_format": "jpeg"}],
                        },
                    )
                    return
                self._send_json(
                    200,
                    {
                        "model": payload["model"],
                        "data": [
                            {
                                "b64_json": base64.b64encode(PNG_BYTES).decode("ascii"),
                                "output_format": "png",
                            }
                        ],
                    },
                )

            def do_GET(self) -> None:
                recorder.gets.append(
                    {"path": self.path, "authorization": self.headers.get("Authorization")}
                )
                if self.path in {"/asset.png", "/asset.jpg"}:
                    content_type = "image/png" if self.path.endswith(".png") else "image/jpeg"
                    self._send_bytes(200, PNG_BYTES, content_type)
                else:
                    self._send_bytes(404, b"missing", "text/plain")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address
        return f"http://{host}:{port}/api/plan/v3"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class ArkImagegenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = MockArkServer()
        self.addCleanup(self.server.close)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.env = {
            "ARK_IMAGE_API_KEY": "test-key",
            "ARK_IMAGE_BASE_URL": self.server.base_url,
        }
        self.default_config = self.tmp / "default-empty-config.json"
        self.default_config.write_text("{}", encoding="utf-8")

    def _run_main(self, argv: list[str], env: dict[str, str] | None = None):
        out = io.StringIO()
        err = io.StringIO()
        effective_env = dict(self.env if env is None else env)
        effective_env.setdefault("ARK_IMAGE_CONFIG", str(self.default_config))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mod.main(argv, env=effective_env)
        return code, out.getvalue(), err.getvalue()

    def test_default_config_path_is_inside_skill_directory(self) -> None:
        self.assertEqual(mod.default_config_path(), SCRIPT_DIR.parent / "config.json")

    def test_end_to_end_b64_generation(self) -> None:
        out_path = self.tmp / "cat.png"
        code, stdout, stderr = self._run_main(["一只赛博朋克猫", "--out", str(out_path)])

        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(out_path.read_bytes(), PNG_BYTES)
        self.assertIn("已保存:", stdout)
        self.assertIn("模型: doubao-seedream-5.5", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(len(self.server.posts), 1)
        req = self.server.posts[0]
        self.assertEqual(req["path"], "/api/plan/v3/images/generations")
        self.assertEqual(req["authorization"], "Bearer test-key")
        self.assertEqual(
            req["payload"],
            {
                "model": "doubao-seedream-5.5",
                "prompt": "一只赛博朋克猫",
                "size": "1.5K",
                "output_format": "png",
                "response_format": "b64_json",
                "watermark": True,
            },
        )

    def test_model_aliases_resolve_to_agent_plan_models(self) -> None:
        cases = {
            "5.5": "doubao-seedream-5.5",
            "seedream-5-5": "doubao-seedream-5.5",
            "doubao-seedream-5.5": "doubao-seedream-5.5",
            "flash": "doubao-seedream-5.0-flash",
            "FLASH": "doubao-seedream-5.0-flash",
            "5.0-flash": "doubao-seedream-5.0-flash",
            "doubao-seedream-5.0-flash": "doubao-seedream-5.0-flash",
            "pro": "doubao-seedream-5.0-pro",
            "5.0-pro": "doubao-seedream-5.0-pro",
            "doubao-seedream-5.0-pro": "doubao-seedream-5.0-pro",
            "doubao-seedream-5-5-261028": "doubao-seedream-5-5-261028",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(mod.resolve_model_name(raw), expected)

    def test_list_models_works_without_key_or_network(self) -> None:
        code, stdout, stderr = self._run_main(["--list-models"], env={})
        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(stderr, "")
        for model_id in (
            "doubao-seedream-5.5",
            "doubao-seedream-5.0-flash",
            "doubao-seedream-5.0-pro",
        ):
            self.assertIn(model_id, stdout)
        self.assertIn("--model flash", stdout)
        self.assertIn("ARK_IMAGE_MODEL", stdout)
        self.assertEqual(self.server.posts, [])

    def test_flash_and_seedream_55_can_be_selected_per_call(self) -> None:
        flash_out = self.tmp / "flash.png"
        code, stdout, stderr = self._run_main(
            ["一只猫", "--model", "flash", "--out", str(flash_out)]
        )
        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(self.server.posts[0]["payload"]["model"], "doubao-seedream-5.0-flash")

        seedream_out = self.tmp / "seedream-55.png"
        code, stdout, stderr = self._run_main(
            ["一只狗", "-m", "5.5", "--out", str(seedream_out)]
        )
        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(self.server.posts[1]["payload"]["model"], "doubao-seedream-5.5")
        self.assertEqual(flash_out.read_bytes(), PNG_BYTES)
        self.assertEqual(seedream_out.read_bytes(), PNG_BYTES)

    def test_config_and_env_model_aliases_resolve(self) -> None:
        config_path = self.tmp / "model-alias.json"
        config_path.write_text(json.dumps({"model": "pro"}), encoding="utf-8")
        args = mod.build_parser().parse_args(["p", "--config", str(config_path)])
        settings = mod.build_settings(args, {"ARK_IMAGE_API_KEY": "k"})
        self.assertEqual(settings.model, "doubao-seedream-5.0-pro")

        args = mod.build_parser().parse_args(["p"])
        settings = mod.build_settings(
            args,
            {
                "ARK_IMAGE_API_KEY": "k",
                "ARK_IMAGE_MODEL": "flash",
                "ARK_IMAGE_CONFIG": str(self.default_config),
            },
        )
        self.assertEqual(settings.model, "doubao-seedream-5.0-flash")

    def test_config_env_cli_precedence_and_reference_images(self) -> None:
        local_ref = self.tmp / "参考图.png"
        local_ref.write_bytes(PNG_BYTES)
        config_path = self.tmp / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "base_url": "https://wrong.example/v3",
                    "model": "config-model",
                    "size": "1K",
                    "output_format": "png",
                    "background": "transparent",
                    "watermark": False,
                    "response_format": "b64_json",
                    "api_key_env": "CUSTOM_ARK_KEY",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        env = {
            "CUSTOM_ARK_KEY": "custom-secret",
            "ARK_IMAGE_API_KEY": "ignored-default-key",
            "ARK_IMAGE_MODEL": "env-model",
            "ARK_IMAGE_BASE_URL": self.server.base_url,
        }
        self.server.expected_key = "custom-secret"
        out_path = self.tmp / "with-ref.png"
        code, stdout, stderr = self._run_main(
            [
                "把参考图一换成参考图二，透明背景",
                "--config",
                str(config_path),
                "--size",
                "1.5K",
                "--watermark",
                "--image",
                "https://example.com/ref-a.png",
                "--image",
                str(local_ref),
                "--out",
                str(out_path),
            ],
            env=env,
        )

        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(out_path.read_bytes(), PNG_BYTES)
        payload = self.server.posts[0]["payload"]
        self.assertEqual(payload["model"], "env-model")
        self.assertEqual(payload["size"], "1.5K")
        self.assertEqual(payload["background"], "transparent")
        self.assertIs(payload["watermark"], True)
        self.assertEqual(payload["image"][0], "https://example.com/ref-a.png")
        self.assertTrue(payload["image"][1].startswith("data:image/png;base64,"))

    def test_cli_overrides_env_model(self) -> None:
        args = mod.build_parser().parse_args(["p", "--model", "cli-model", "--base-url", self.server.base_url])
        settings = mod.build_settings(args, {"ARK_IMAGE_MODEL": "env-model", "ARK_IMAGE_API_KEY": "k"})
        self.assertEqual(settings.model, "cli-model")

    def test_url_response_is_downloaded_without_forwarding_auth(self) -> None:
        self.server.mode = "jpeg_url"
        config_path = self.tmp / "config.json"
        config_path.write_text(
            json.dumps({"base_url": self.server.base_url, "response_format": "url", "output_format": "jpeg"}),
            encoding="utf-8",
        )
        out_path = self.tmp / "photo.jpg"
        code, stdout, stderr = self._run_main(
            ["海边日落", "--config", str(config_path), "--out", str(out_path)],
            env={"ARK_IMAGE_API_KEY": "test-key"},
        )

        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(out_path.read_bytes(), PNG_BYTES)
        self.assertEqual(len(self.server.gets), 1)
        self.assertIsNone(self.server.gets[0]["authorization"])
        self.assertEqual(self.server.posts[0]["payload"]["response_format"], "url")

    def test_api_error_redacts_api_key(self) -> None:
        secret = "super-secret-key"
        self.server.mode = "reflect-error"
        code, stdout, stderr = self._run_main(
            ["test"],
            env={"ARK_IMAGE_API_KEY": secret, "ARK_IMAGE_BASE_URL": self.server.base_url},
        )
        self.assertEqual(code, 1)
        self.assertIn("HTTP 401", stderr)
        self.assertNotIn(secret, stdout + stderr)
        self.assertIn("[REDACTED]", stderr)

    def test_check_config_reports_missing_key_and_redacts_present_key(self) -> None:
        config_path = self.tmp / "config.json"
        config_path.write_text(json.dumps({"base_url": self.server.base_url}), encoding="utf-8")
        code, stdout, stderr = self._run_main(["--check-config", "--config", str(config_path)], env={})
        self.assertEqual(code, 1)
        self.assertIn("API Key: 未配置", stdout)
        self.assertIn("ARK_IMAGE_API_KEY", stderr)
        self.assertEqual(self.server.posts, [])

        secret = "very-secret-value"
        code, stdout, stderr = self._run_main(
            ["--check-config", "--config", str(config_path)],
            env={"ARK_IMAGE_API_KEY": secret, "ARK_IMAGE_BASE_URL": self.server.base_url},
        )
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn("配置检查通过", stdout)
        self.assertNotIn(secret, stdout + stderr)

    def test_unknown_config_key_is_rejected_before_network(self) -> None:
        config_path = self.tmp / "bad.json"
        config_path.write_text(json.dumps({"modle": "typo"}), encoding="utf-8")
        code, _stdout, stderr = self._run_main(
            ["test", "--config", str(config_path), "--out", str(self.tmp / "x.png")]
        )
        self.assertEqual(code, 2)
        self.assertIn("未知字段: modle", stderr)
        self.assertEqual(self.server.posts, [])

    def test_jpeg_transparent_is_rejected_before_network(self) -> None:
        code, _stdout, stderr = self._run_main(
            ["test", "--output-format", "jpeg", "--background", "transparent"]
        )
        self.assertEqual(code, 2)
        self.assertIn("不能与 background=transparent", stderr)
        self.assertEqual(self.server.posts, [])

    def test_dry_run_makes_no_request_and_needs_no_key(self) -> None:
        code, stdout, stderr = self._run_main(
            ["test prompt", "--model", "my-model", "--background", "opaque", "--no-watermark", "--dry-run"],
            env={"ARK_IMAGE_BASE_URL": self.server.base_url},
        )
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn('"model": "my-model"', stdout)
        self.assertIn('"background": "opaque"', stdout)
        self.assertIn('"watermark": false', stdout)
        self.assertIn("API Key: 未配置", stdout)
        self.assertEqual(self.server.posts, [])

    def test_existing_output_is_versioned_not_overwritten(self) -> None:
        out_path = self.tmp / "same.png"
        out_path.write_bytes(b"old")
        code, stdout, stderr = self._run_main(["test", "--out", str(out_path)])
        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(out_path.read_bytes(), b"old")
        self.assertEqual((self.tmp / "same-2.png").read_bytes(), PNG_BYTES)

    def test_force_overwrites_explicit_file(self) -> None:
        out_path = self.tmp / "same.png"
        out_path.write_bytes(b"old")
        code, stdout, stderr = self._run_main(["test", "--out", str(out_path), "--force"])
        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(out_path.read_bytes(), PNG_BYTES)

    def test_endpoint_accepts_full_generation_path(self) -> None:
        self.assertEqual(
            mod.endpoint_for_base_url("https://example.com/api/plan/v3/images/generations"),
            "https://example.com/api/plan/v3/images/generations",
        )
        self.assertEqual(
            mod.endpoint_for_base_url("https://example.com/api/plan/v3/"),
            "https://example.com/api/plan/v3/images/generations",
        )

    def test_default_output_directory_is_under_cwd(self) -> None:
        old_cwd = Path.cwd()
        try:
            import os

            os.chdir(self.tmp)
            code, stdout, stderr = self._run_main(["test"])
        finally:
            os.chdir(old_cwd)
        self.assertEqual(code, 0, stdout + stderr)
        files = list((self.tmp / "output" / "ark-imagegen").glob("seedream-*.png"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), PNG_BYTES)


if __name__ == "__main__":
    unittest.main()
