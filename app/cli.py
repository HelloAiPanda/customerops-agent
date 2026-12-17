"""Command line entry point.

    python -m app.cli serve --port 8123
    python -m app.cli analyze samples
    python -m app.cli eval
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .agent import Agent, available_tools
from .config import ROOT, SAMPLES_DIR, SUPPORTED_EXTENSIONS
from .evaluator import format_eval, run_eval


def _utf8_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def expand_paths(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        path = Path(value)
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                    out.append(str(child))
        elif path.exists():
            out.append(str(path))
        else:
            print(f"[warn] 路径不存在：{value}", file=sys.stderr)
    return out


def print_summary(payload: dict) -> None:
    m = payload["metrics"]
    print("=" * 72)
    print(f"运行 {payload['run_id']} ｜ 模式 {payload['mode']} ｜ 降级 {'是' if payload['degraded'] else '否'}")
    print(f"资料 {len([s for s in payload['sources'] if s['status'] == 'ok'])}/{len(payload['sources'])} ｜ "
          f"工单 {m.get('ticket_total', 0)} ｜ 消息 {m.get('message_total', 0)} ｜ "
          f"风险 {len(payload['risks'])} ｜ 待办 {len(payload['todos'])} ｜ "
          f"引用覆盖率 {round(payload['verification'].get('citation_coverage', 0) * 100, 1)}%")
    print(f"耗时 {m.get('duration_ms', 0)}ms ｜ 结果目录 {m.get('artifacts_dir', '-')}")
    if payload["risks"]:
        print("\n风险：")
        for r in payload["risks"]:
            print(f"  {r['id']} [{r['severity']}] {r['title']}")
    if payload["todos"]:
        print("\n待办：")
        for t in payload["todos"][:8]:
            print(f"  {t['id']} {t['priority']} {t['owner']} {t['due_at']} {t['title']}")
        if len(payload["todos"]) > 8:
            print(f"  ... 共 {len(payload['todos'])} 项")
    if payload["warnings"]:
        print("\n告警：")
        for w in payload["warnings"]:
            print("  -", w)
    print("=" * 72)


def main(argv: list[str] | None = None) -> int:
    _utf8_stdout()
    parser = argparse.ArgumentParser(description="CX Sentinel 客服业务分析智能体")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="启动 Web 演示环境")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8123)
    p_serve.add_argument("--open", action="store_true", help="启动后打开浏览器")

    p_analyze = sub.add_parser("analyze", help="命令行分析一组资料")
    p_analyze.add_argument("paths", nargs="*", help="文件或目录")
    p_analyze.add_argument("--json", action="store_true", help="输出完整 JSON")
    p_analyze.add_argument("--fault", action="append", default=[],
                           help="故障注入，如 policy_check:timeout_once")
    p_analyze.add_argument("--no-llm", action="store_true")

    p_eval = sub.add_parser("eval", help="跑回归评测集")
    p_eval.add_argument("--json", action="store_true")

    p_tools = sub.add_parser("tools", help="列出 Skill 目录")

    args = parser.parse_args(argv)
    if args.command == "serve":
        from .server import serve
        return serve(args.host, args.port, open_browser=args.open)

    if args.command == "eval":
        result = run_eval()
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else format_eval(result))
        return 0 if result["passed"] == result["total_cases"] else 1

    if args.command == "tools":
        print(json.dumps(available_tools(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "analyze":
        paths = expand_paths(args.paths or [str(SAMPLES_DIR)])
        if not paths:
            print("没有可分析的文件。", file=sys.stderr)
            return 2
        options = {"use_llm": not args.no_llm}
        if args.fault:
            options["fault_injection"] = args.fault
        payload = Agent().run(paths, options)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print_summary(payload)
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
