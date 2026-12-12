"""patrol.py 回归测试：覆盖评审报告 P1-3 的缺陷。

运行：python -X utf8 -m pytest scripts/test_patrol.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

SCRIPT = os.path.join(os.path.dirname(__file__), "patrol.py")


def _make_transcript(root: str, agent_id: str, records: list[dict], finished: bool, age_seconds: int = 0) -> str:
    sub = os.path.join(root, "proj", "sess", "subagents")
    os.makedirs(sub, exist_ok=True)
    jsonl = os.path.join(sub, f"agent-{agent_id}.jsonl")
    with open(jsonl, "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    with open(jsonl[: -len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as fh:
        json.dump({"finished": finished}, fh)
    old = time.time() - age_seconds
    os.utime(jsonl, (old, old))
    return jsonl


def _run(root: str, agents: list[str], extra: list[str] | None = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-X", "utf8", SCRIPT, "--agents", ",".join(agents),
           "--transcript-root", root, "--context-limit", "500000", "--silence-limit", "600"]
    return subprocess.run(cmd + (extra or []), capture_output=True, text=True)


def _assistant(ts: str, tools: list[tuple[str, dict]] | None = None, tokens: int = 1000) -> dict:
    content = [{"type": "tool_use", "name": n, "input": i} for n, i in (tools or [])]
    return {"type": "assistant", "timestamp": ts,
            "message": {"content": content, "usage": {"input_tokens": tokens}}}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def test_silent_unfinished_agent_reported(tmp_path):
    _make_transcript(str(tmp_path), "dead", [_assistant("2020-01-01T00:00:00Z")], finished=False, age_seconds=2400)
    res = _run(str(tmp_path), ["dead"])
    assert "dead" in res.stdout and "ALERT" in res.stdout, res.stdout
    assert res.returncode == 0, res.returncode


def test_missing_agents_returns_nonzero(tmp_path):
    """缺陷：指定 agent 不存在时必须非零，不能伪装正常。"""
    _make_transcript(str(tmp_path), "alive", [_assistant(_now())], finished=False)
    res = _run(str(tmp_path), ["definitely-not-real"])
    assert res.returncode == 2, (res.returncode, res.stdout, res.stderr)


def test_partial_missing_is_reported_but_exit_zero(tmp_path):
    _make_transcript(str(tmp_path), "alive", [_assistant(_now())], finished=False)
    res = _run(str(tmp_path), ["alive", "ghost"])
    assert "MISS" in res.stdout and "ghost" in res.stdout
    assert res.returncode == 0


def test_different_websearches_not_flagged(tmp_path):
    recs = [_assistant(_now(), [("WebSearch", {"query": f"q{i}"})]) for i in range(3)]
    _make_transcript(str(tmp_path), "searcher", recs, finished=False)
    res = _run(str(tmp_path), ["searcher"])
    assert "repeat" not in res.stdout, res.stdout


def test_identical_calls_flagged(tmp_path):
    recs = [_assistant(_now(), [("Bash", {"command": "go test ./..."})]) for _ in range(3)]
    _make_transcript(str(tmp_path), "looper", recs, finished=False)
    res = _run(str(tmp_path), ["looper"])
    assert "repeat" in res.stdout, res.stdout


def test_finished_agent_no_silence_alert(tmp_path):
    _make_transcript(str(tmp_path), "done", [_assistant("2020-01-01T00:00:00Z")], finished=True, age_seconds=36000)
    res = _run(str(tmp_path), ["done"])
    assert "done" in res.stdout and "ALERT" not in res.stdout, res.stdout


def test_requires_explicit_agents_and_root():
    res = subprocess.run([sys.executable, "-X", "utf8", SCRIPT], capture_output=True, text=True)
    assert res.returncode != 0
    assert "--agents" in res.stderr or "required" in res.stderr.lower()


def test_bad_root_returns_one(tmp_path):
    res = _run(str(tmp_path / "nope"), ["x"])
    assert res.returncode == 1, res.returncode


def test_context_limit_from_argument(tmp_path):
    recs = [_assistant(_now(), tokens=900)]
    _make_transcript(str(tmp_path), "big", recs, finished=False)
    cmd = [sys.executable, "-X", "utf8", SCRIPT, "--agents", "big", "--transcript-root", str(tmp_path),
           "--context-limit", "500", "--silence-limit", "600"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert "context>0k" in res.stdout or "ctx=" in res.stdout
    assert "ALERT" in res.stdout, res.stdout
