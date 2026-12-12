#!/usr/bin/env python3
"""zeyu-coding 巡检脚本（Claude Code 转录层；其他 harness 见 references/portability.md）。

修复了评审报告 P1-3 指出的缺陷：
- 不再默认扫描全部 agent：--agents 与 --transcript-root 必须显式给，否则报错退出（exit 2）。
- 显式指定的 agent 一个都没找到时返回非零（exit 3），不制造"一切正常"的假象。
- 重复调用签名使用完整 canonical JSON（不再截断 200 字符）。
- 只实现实际可测的判据：context 用量、静默秒数、重复工具调用。
  「最后一条 assistant 输出重复段落」由主 agent 阅读输出时判断，脚本不承诺。
- 阈值由配置传入：--context-limit、--silence-limit。
- 已完成（meta.json finished=true）的 agent 不报静默/重复；未完成的不受时间窗口过滤——
  卡死越久越要报。

用法：
  python -X utf8 patrol.py --agents <id,...> --transcript-root "~/.claude/projects" \
      --context-limit 500000 --silence-limit 600

退出码：
  0  正常（无告警，或仅有静默/context/重复告警——告警不中断巡检）
  1  参数或目录错误
  2  指定的 agent 一个都没找到
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def meta_path_for(jsonl_path: str) -> str:
    return jsonl_path[: -len(".jsonl")] + ".meta.json"


def is_finished(jsonl_path: str) -> bool:
    try:
        with open(meta_path_for(jsonl_path), encoding="utf-8") as fh:
            return bool(json.load(fh).get("finished"))
    except (OSError, json.JSONDecodeError):
        return False


def find_transcripts(root: str, agents: list[str]) -> dict[str, str]:
    """返回 agent_id -> jsonl 路径；只认显式列出的 agent。"""
    found: dict[str, str] = {}
    for agent_id in agents:
        matches = glob.glob(os.path.join(root, "*", "*", "subagents", f"agent-{agent_id}.jsonl"))
        if matches:
            found[agent_id] = sorted(matches, key=os.path.getmtime)[-1]
    return found


def tool_signature(block: dict) -> str | None:
    name = block.get("name")
    if not name:
        return None
    inp = block.get("input") or {}
    try:
        raw = json.dumps(inp, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        raw = repr(inp)
    return f"{name}|{raw}"


def analyze(path: str) -> dict:
    context_tokens = 0
    has_usage = False
    last_ts_epoch = None
    tool_calls: list[str] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = rec.get("timestamp")
            if ts:
                try:
                    last_ts_epoch = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    pass
            if rec.get("type") != "assistant":
                continue
            msg = rec.get("message") or {}
            usage = msg.get("usage") or {}
            est = (
                (usage.get("cache_read_input_tokens") or 0)
                + (usage.get("cache_creation_input_tokens") or 0)
                + (usage.get("input_tokens") or 0)
            )
            if est:
                has_usage = True
                context_tokens = max(context_tokens, est)
            for block in msg.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    sig = tool_signature(block)
                    if sig:
                        tool_calls.append(sig)
    size = os.path.getsize(path)
    if not has_usage:
        context_tokens = int(size / 3.5)
    now = time.time()
    silent = int(now - last_ts_epoch) if last_ts_epoch else int(now - os.path.getmtime(path))
    repeats: dict[str, int] = {}
    for sig in tool_calls[-40:]:
        repeats[sig] = repeats.get(sig, 0) + 1
    repeated = {k: v for k, v in repeats.items() if v >= 3}
    return {
        "context_tokens": context_tokens,
        "silent_seconds": silent,
        "size_bytes": size,
        "repeated": repeated,
        "tool_call_count": len(tool_calls),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", required=True, help="逗号分隔的 agent id（必填，不扫全库）")
    ap.add_argument("--transcript-root", required=True, help="转录根目录，如 ~/.claude/projects")
    ap.add_argument("--context-limit", type=int, required=True, help="context 告警阈值（取自配置 restart_context_limit）")
    ap.add_argument("--silence-limit", type=int, required=True, help="静默告警阈值秒（取自配置 silence_seconds）")
    args = ap.parse_args()

    root = os.path.expanduser(args.transcript_root)
    if not os.path.isdir(root):
        print(f"ERROR 转录根不存在：{root}", file=sys.stderr)
        return 1
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    if not agents:
        print("ERROR --agents 为空", file=sys.stderr)
        return 1

    found = find_transcripts(root, agents)
    missing = [a for a in agents if a not in found]
    if not found:
        print(f"ERROR 指定的 agent 一个都没找到：{', '.join(missing)}", file=sys.stderr)
        return 2

    alerts = 0
    for agent_id in agents:
        path = found.get(agent_id)
        if not path:
            print(f"MISS  {agent_id}  转录不存在（可能拼写错误或尚未启动）")
            continue
        info = analyze(path)
        finished = is_finished(path)
        flags = []
        if info["context_tokens"] > args.context_limit:
            flags.append(f"context>{args.context_limit // 1000}k")
        if not finished and info["silent_seconds"] > args.silence_limit:
            flags.append(f"silent>{args.silence_limit}s")
        if info["repeated"] and not finished:
            flags.append("repeat:" + ",".join(f"{k[:80]}x{v}" for k, v in list(info["repeated"].items())[:3]))
        status = "ALERT" if flags else "ok"
        print(
            f"{status:5} {agent_id}  ctx={info['context_tokens'] / 1000:.0f}k "
            f"silent={info['silent_seconds']}s finished={finished} "
            f"tools={info['tool_call_count']} size={info['size_bytes'] // 1024}KiB"
            + (f"  !! {'; '.join(flags)}" if flags else "")
        )
        if flags:
            alerts += 1
    print(f"-- {len(found)}/{len(agents)} found, {alerts} alert(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
