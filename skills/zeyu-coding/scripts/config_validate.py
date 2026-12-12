#!/usr/bin/env python3
"""zeyu-coding 配置校验。

唯一默认源：技能目录 config.yaml。本脚本不再维护 DEFAULTS 副本——
读取技能自带的 config.yaml 得到默认值，再与用户配置合并校验。

用法：
  python -X utf8 config_validate.py <config.yaml>
  python -X utf8 config_validate.py <config.yaml> --defaults   # 打印补齐默认后的结果

缺字段用默认值补齐（不自动改写文件）；未知字段报错；越界值报错；
结构化字段（models / skills_source / workspace_dir）做形状与跨字段校验。
退出码：0 合法；1 非法。
"""
from __future__ import annotations

import argparse
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACTORY_CONFIG = os.path.join(SKILL_DIR, "config.yaml")

MODEL_ROLES = {"planner", "reviewer", "implementer", "verifier"}

ENUMS = {
    "tier_policy": {"auto", "always_ask", "light_only"},
    "stage_gate": {"on", "off"},
    "parallel_stages": {"on", "off", "ask"},
    "worktree": {"auto", "always", "off"},
    "final_review": {"on", "off"},
    "frontend_design": {"frontend-design", "oil-ui", "none"},
    "skills_setup": {"ask", "local", "native", "off"},
}

POSITIVE_INTS = {
    "fix_rounds",
    "replan_rounds",
    "patrol_interval_minutes",
    "silence_seconds",
    "restart_context_limit",
}

DEPRECATED = {
    "auto_resume": "删除（无消费方）",
    "final_pass": "改用 final_review",
    "patrol_interval": "改名为 patrol_interval_minutes",
}


def _load_yaml(path: str) -> dict:
    try:
        import yaml  # type: ignore
    except ImportError:
        return _load_minimal(path)
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("配置顶层必须是 mapping")
    return data


def _strip_comment(line: str) -> str:
    """去掉行尾注释；引号内的 # 不算注释。"""
    in_single = in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or line[i - 1] in " \t":
                return line[:i]
    return line


def _load_minimal(path: str) -> dict:
    """无 PyYAML 时解析本技能模板的简单子集（含行尾注释处理）。

    遇到不支持的语法直接抛 ValueError，不静默跳过——漏冒号、错误缩进、
    重复字段若被静默忽略，安全相关字段（fix_rounds/worktree/final_review）
    会被悄悄按默认值执行。
    """
    data: dict = {}
    current_map: dict | None = None
    with open(path, encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = _strip_comment(raw.rstrip("\n")).rstrip()
            if not line.strip():
                continue
            if line.startswith(" ") and current_map is not None and ":" in line:
                k, v = line.strip().split(":", 1)
                key = k.strip()
                if not key or key in current_map:
                    raise ValueError(f"第 {lineno} 行：环境不支持 PyYAML 时，重复或空的映射键无法安全解析：{line.strip()!r}")
                current_map[key] = _scalar(v.strip())
                continue
            if ":" not in line:
                raise ValueError(f"第 {lineno} 行：缺少冒号，无法解析（无 PyYAML 回退器不会猜测）：{line.strip()!r}")
            if line[0] in " \t":
                raise ValueError(f"第 {lineno} 行：缩进不合法或父级不是 mapping：{line.strip()!r}")
            key, val = line.split(":", 1)
            key, val = key.strip(), val.strip()
            if key in data:
                raise ValueError(f"第 {lineno} 行：重复字段 {key!r}")
            if val == "":
                current_map = {}
                data[key] = current_map
            elif val.startswith("{") and val.endswith("}"):
                # 内联 mapping（如 models: {}），仅支持空 mapping 与 key: val 形式
                current_map = None
                data[key] = _inline_map(val, lineno)
            elif val.startswith("[") and val.endswith("]"):
                current_map = None
                data[key] = [s.strip() for s in val[1:-1].split(",") if s.strip()]
            else:
                current_map = None
                data[key] = _scalar(val)
    return data


def _inline_map(val: str, lineno: int) -> dict:
    inner = val[1:-1].strip()
    if not inner:
        return {}
    result = {}
    for pair in inner.split(","):
        if ":" not in pair:
            raise ValueError(f"第 {lineno} 行：内联 mapping 项缺少冒号：{pair.strip()!r}")
        k, v = pair.split(":", 1)
        result[k.strip()] = _scalar(v.strip())
    return result


def _scalar(v: str):
    if v in ("", "~", "null"):
        return None
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    low = v.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    try:
        return int(v)
    except ValueError:
        pass
    return v


def load_defaults() -> dict:
    """从技能自带 config.yaml 读默认值（唯一源）。"""
    return _load_yaml(FACTORY_CONFIG)


def validate(cfg: dict, defaults: dict) -> list[str]:
    errors: list[str] = []
    for key in cfg:
        if key in DEPRECATED:
            errors.append(f"废弃字段 {key}: {DEPRECATED[key]}")
        elif key not in defaults:
            errors.append(f"未知字段 {key}（手写 YAML 拼错字段名会被静默忽略，所以这里报错）")
    merged = dict(defaults)
    merged.update({k: cfg[k] for k in cfg if k in defaults})

    # models 深合并：只覆盖用户明确提供的角色，未提供的角色继承默认值
    if isinstance(cfg.get("models"), dict) and isinstance(defaults.get("models"), dict):
        deep = dict(defaults["models"])
        deep.update(cfg["models"])
        merged["models"] = deep

    # YAML 1.1 把 on/off 解析成布尔；还原成字符串供枚举校验
    for key, allowed in ENUMS.items():
        val = merged.get(key)
        if isinstance(val, bool) and {"on", "off"} & allowed:
            val = "on" if val else "off"
            merged[key] = val
        if val not in allowed:
            errors.append(f"{key}={merged[key]!r} 不是合法值，允许 {sorted(allowed)}")

    for key in POSITIVE_INTS:
        val = merged.get(key)
        if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
            errors.append(f"{key}={val!r} 必须是正整数")

    # models：必须是 mapping，键必须在角色白名单内，值必须是非空字符串
    models = merged.get("models")
    if not isinstance(models, dict):
        errors.append(f"models={models!r} 必须是 mapping（角色 -> 模型名或 inherit）")
    else:
        unknown_roles = set(models) - MODEL_ROLES
        if unknown_roles:
            errors.append(f"models 含未知角色 {sorted(unknown_roles)}，允许 {sorted(MODEL_ROLES)}")
        for role, val in models.items():
            if not isinstance(val, str) or not val.strip():
                errors.append(f"models.{role}={val!r} 必须是非空字符串（inherit 或型号名）")

    # workspace_dir：非空相对路径，不得是绝对路径或逃出仓库
    wd = merged.get("workspace_dir")
    if not isinstance(wd, str) or not wd.strip():
        errors.append(f"workspace_dir={wd!r} 必须是非空字符串")
    elif os.path.isabs(wd) or wd.startswith("/") or (len(wd) > 1 and wd[1] == ":"):
        errors.append(f"workspace_dir={wd!r} 必须相对仓库根，不得是绝对路径")
    elif ".." in wd.replace("\\", "/").split("/"):
        errors.append(f"workspace_dir={wd!r} 不得包含 ..（会逃出仓库）")

    # skills_setup=local 时 skills_source 必须存在且可读
    if merged.get("skills_setup") == "local":
        src = merged.get("skills_source")
        if not isinstance(src, str) or not src.strip():
            errors.append("skills_setup=local 时必须提供 skills_source")
        elif not os.path.isdir(os.path.expanduser(src)):
            errors.append(f"skills_source={src!r} 不是可读目录")

    return errors


def _normalize_bool(val):
    if isinstance(val, bool):
        return "on" if val else "off"
    return val


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", help="待校验的配置文件；不存在时用默认值并报告")
    ap.add_argument("--defaults", action="store_true", help="打印补齐默认值后的配置")
    args = ap.parse_args()

    try:
        defaults = load_defaults()
    except (OSError, ValueError) as exc:
        print(f"ERROR 无法读取技能默认配置 {FACTORY_CONFIG}: {exc}", file=sys.stderr)
        return 1

    if not os.path.exists(args.path):
        print(f"配置文件不存在：{args.path}（将使用出厂默认值）")
        if args.defaults:
            for key, val in defaults.items():
                print(f"{key}: {val}")
        return 0

    try:
        cfg = _load_yaml(args.path)
    except (OSError, ValueError) as exc:
        print(f"读取失败：{exc}", file=sys.stderr)
        return 1

    errors = validate(cfg, defaults)
    if errors:
        for err in errors:
            print(f"ERROR {err}")
        return 1
    print("配置合法")
    if args.defaults:
        merged = dict(defaults)
        merged.update(cfg)
        if isinstance(cfg.get("models"), dict) and isinstance(defaults.get("models"), dict):
            deep = dict(defaults["models"])
            deep.update(cfg["models"])
            merged["models"] = deep
        for key, val in merged.items():
            print(f"{key}: {_normalize_bool(val)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
