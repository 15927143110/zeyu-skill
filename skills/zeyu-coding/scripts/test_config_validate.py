"""config_validate.py 回归测试。

运行：python -X utf8 -m pytest scripts/test_config_validate.py -q
"""
from __future__ import annotations

import os
import subprocess
import sys

SCRIPT = os.path.join(os.path.dirname(__file__), "config_validate.py")
VALID = """
tier_policy: auto
fix_rounds: 3
patrol_interval_minutes: 10
silence_seconds: 600
restart_context_limit: 500000
worktree: auto
final_review: on
frontend_design: frontend-design
"""


def _run(tmp_path, content: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
    path = tmp_path / "config.yaml"
    path.write_text(content, encoding="utf-8")
    return subprocess.run([sys.executable, "-X", "utf8", SCRIPT, str(path)] + (extra or []),
                          capture_output=True, text=True)


def _run_no_site(tmp_path, content: str) -> subprocess.CompletedProcess:
    """模拟无 PyYAML：-S 关闭 site-packages，触发 fallback 解析器。"""
    path = tmp_path / "config.yaml"
    path.write_text(content, encoding="utf-8")
    return subprocess.run([sys.executable, "-S", "-X", "utf8", SCRIPT, str(path)], capture_output=True, text=True)


def test_valid_config(tmp_path):
    res = _run(tmp_path, VALID)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "合法" in res.stdout


def test_factory_config_valid_without_pyyaml(tmp_path):
    """回归：无 PyYAML 时技能自带 config.yaml 必须能校验（行尾注释处理）。"""
    factory = os.path.join(os.path.dirname(SCRIPT), "..", "config.yaml")
    res = subprocess.run([sys.executable, "-S", "-X", "utf8", SCRIPT, factory], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "合法" in res.stdout


def test_inline_comment_parsed_without_pyyaml(tmp_path):
    res = _run_no_site(tmp_path, "fix_rounds: 3   # 修复轮数\nsilence_seconds: 600 # 静默\n")
    assert res.returncode == 0, res.stdout


def test_unknown_field_rejected(tmp_path):
    res = _run(tmp_path, VALID + "\ntypo_field: 1\n")
    assert res.returncode == 1
    assert "未知字段" in res.stdout


def test_deprecated_field_rejected(tmp_path):
    res = _run(tmp_path, VALID + "\nauto_resume: true\n")
    assert res.returncode == 1
    assert "废弃字段" in res.stdout


def test_bad_enum_rejected(tmp_path):
    res = _run(tmp_path, "tier_policy: sometimes\n")
    assert res.returncode == 1
    assert "不是合法值" in res.stdout


def test_zero_int_rejected(tmp_path):
    res = _run(tmp_path, "fix_rounds: 0\n")
    assert res.returncode == 1
    assert "正整数" in res.stdout


def test_models_must_be_mapping(tmp_path):
    res = _run(tmp_path, "models: inherit\n")
    assert res.returncode == 1
    assert "mapping" in res.stdout


def test_models_unknown_role(tmp_path):
    res = _run(tmp_path, "models:\n  coder: inherit\n")
    assert res.returncode == 1
    assert "未知角色" in res.stdout


def test_workspace_dir_empty_rejected(tmp_path):
    res = _run(tmp_path, 'workspace_dir: ""\n')
    assert res.returncode == 1
    assert "workspace_dir" in res.stdout


def test_workspace_dir_absolute_rejected(tmp_path):
    res = _run(tmp_path, 'workspace_dir: "D:/runs"\n')
    assert res.returncode == 1
    assert "绝对路径" in res.stdout


def test_workspace_dir_escape_rejected(tmp_path):
    res = _run(tmp_path, 'workspace_dir: "../outside"\n')
    assert res.returncode == 1
    assert ".." in res.stdout


def test_skills_local_requires_source(tmp_path):
    res = _run(tmp_path, "skills_setup: local\n")
    assert res.returncode == 1
    assert "skills_source" in res.stdout


def test_skills_local_bad_source(tmp_path):
    res = _run(tmp_path, 'skills_setup: local\nskills_source: "no/such/dir"\n')
    assert res.returncode == 1
    assert "不是可读目录" in res.stdout


def test_missing_file_ok(tmp_path):
    res = subprocess.run([sys.executable, "-X", "utf8", SCRIPT, str(tmp_path / "absent.yaml")],
                         capture_output=True, text=True)
    assert res.returncode == 0
    assert "不存在" in res.stdout


def test_models_partial_deep_merge(tmp_path):
    """部分 models 配置应继承未提供角色的默认值，不丢角色。"""
    res = _run(tmp_path, "models:\n  planner: my-model\n", extra=["--defaults"])
    assert res.returncode == 0, res.stdout
    out = res.stdout
    assert "planner" in out and "my-model" in out
    assert "reviewer" in out and "implementer" in out and "verifier" in out


def test_models_empty_uses_defaults(tmp_path):
    res = _run(tmp_path, "models: {}\n", extra=["--defaults"])
    assert res.returncode == 0, res.stdout
    assert "reviewer" in res.stdout


def test_defaults_output_normalized(tmp_path):
    """--defaults 输出不出现 True/False，统一 on/off。"""
    factory = os.path.join(os.path.dirname(SCRIPT), "..", "config.yaml")
    res = subprocess.run([sys.executable, "-X", "utf8", SCRIPT, factory, "--defaults"],
                         capture_output=True, text=True)
    assert res.returncode == 0
    assert "True" not in res.stdout and "False" not in res.stdout, res.stdout


def test_inline_empty_map_without_pyyaml(tmp_path):
    """无 PyYAML 时 models: {} 必须解析为空 mapping，而非字符串。"""
    res = _run_no_site(tmp_path, "models: {}\n")
    assert res.returncode == 0, res.stdout + res.stderr


def test_missing_colon_fails_without_pyyaml(tmp_path):
    res = _run_no_site(tmp_path, "fix_rounds 3\n")
    assert res.returncode == 1
    assert "缺少冒号" in res.stdout + res.stderr


def test_duplicate_key_fails_without_pyyaml(tmp_path):
    res = _run_no_site(tmp_path, "fix_rounds: 3\nfix_rounds: 5\n")
    assert res.returncode == 1
    assert "重复字段" in res.stdout + res.stderr


def test_bad_indent_fails_without_pyyaml(tmp_path):
    res = _run_no_site(tmp_path, "  fix_rounds: 3\n")
    assert res.returncode == 1
    assert "缩进不合法" in res.stdout + res.stderr
