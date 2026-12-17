"""Small evaluation harness: planned coverage + risk recall + citation quality.

This is deliberately modest. It is not a benchmark; it is a regression gate
that catches "agent got quieter" or "agent got noisier" after a rule change.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .agent import Agent
from .config import EVAL_DIR, ROOT


def load_cases() -> list[dict]:
    data = json.loads((EVAL_DIR / "cases.json").read_text(encoding="utf-8"))
    return data.get("cases", [])


def _todo_coverage(payload: dict) -> float:
    high = [r for r in payload["risks"] if r["severity"] in {"critical", "high"}]
    if not high:
        return 1.0
    covered = {rid for t in payload["todos"] for rid in t["risk_ids"]}
    return round(sum(1 for r in high if r["id"] in covered) / len(high), 4)


def run_case(case: dict) -> dict:
    files = [str(ROOT / f) for f in case["files"]]
    started = time.perf_counter()
    payload = Agent().run(files, {"no_persist": True, "eval_case": case["id"]})
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    expect = case.get("expect", {})
    found = {r["category"] for r in payload["risks"]}
    expected = set(expect.get("categories", []))
    forbidden = set(expect.get("forbidden", []))
    matched = sorted(expected & found)
    missing = sorted(expected - found)
    forbidden_hits = sorted(forbidden & found)
    plan_skills = {p["skill"] for p in payload["plan"]}
    skills_missing = sorted(set(expect.get("skills_include", [])) - plan_skills)
    skills_unexpected = sorted(set(expect.get("skills_exclude", [])) & plan_skills)
    high = [r for r in payload["risks"] if r["severity"] in {"critical", "high"}]
    critical = sum(1 for r in payload["risks"] if r["severity"] == "critical")
    total = len(payload["risks"])
    citation = payload["verification"].get("citation_coverage", 0.0)
    todo_cov = _todo_coverage(payload)
    data_issues = len([i for i in payload["data_issues"] if i["level"] in {"error", "warn"}])

    violations = []
    if missing:
        violations.append(f"缺少风险类别：{', '.join(missing)}")
    if forbidden_hits:
        violations.append(f"出现不该有的风险：{', '.join(forbidden_hits)}")
    if expect.get("min_critical") and critical < expect["min_critical"]:
        violations.append(f"严重风险 {critical} 少于期望 {expect['min_critical']}")
    if expect.get("max_critical") is not None and critical > expect["max_critical"]:
        violations.append(f"严重风险 {critical} 超过上限 {expect['max_critical']}")
    if expect.get("max_total") is not None and total > expect["max_total"]:
        violations.append(f"风险总数 {total} 超过上限 {expect['max_total']}")
    if citation < expect.get("citation_min", 0):
        violations.append(f"引用覆盖率 {citation} 低于 {expect['citation_min']}")
    if skills_missing:
        violations.append(f"缺少规划能力：{', '.join(skills_missing)}")
    if skills_unexpected:
        violations.append(f"多规划了能力：{', '.join(skills_unexpected)}")
    if data_issues < expect.get("data_issue_min", 0):
        violations.append(f"数据问题 {data_issues} 少于期望 {expect['data_issue_min']}")

    recall = 1.0 if not expected else len(matched) / len(expected)
    precision = 1.0 if not forbidden_hits else max(0.0, 1 - 0.5 * len(forbidden_hits))
    plan_score = 1.0 if not skills_missing and not skills_unexpected else 0.0
    score = round(100 * (
        0.35 * recall + 0.20 * precision + 0.20 * min(1.0, citation)
        + 0.15 * todo_cov + 0.10 * plan_score
    ), 1)
    if violations:
        score = min(score, 79.0)
    return {
        "id": case["id"], "name": case["name"], "score": score,
        "passed": not violations, "violations": violations,
        "found": sorted(found), "expected": sorted(expected),
        "matched": matched, "missing": missing, "forbidden_hits": forbidden_hits,
        "critical": critical, "high": len(high), "risk_total": total,
        "citation_coverage": citation, "todo_coverage": todo_cov,
        "plan_skills": sorted(plan_skills), "data_issues": data_issues,
        "duration_ms": elapsed_ms,
        "steps": payload["metrics"].get("step_count", 0),
        "todos": len(payload["todos"]),
    }


def run_eval() -> dict:
    cases = [run_case(c) for c in load_cases()]
    avg = round(sum(c["score"] for c in cases) / len(cases), 1) if cases else 0.0
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "average_score": avg,
        "passed": sum(1 for c in cases if c["passed"]),
        "total_cases": len(cases),
        "cases": cases,
    }


def format_eval(result: dict) -> str:
    lines = [
        f"评测：{result['passed']}/{result['total_cases']} 通过，平均分 {result['average_score']}",
        "",
        f"{'用例':<24} {'分数':>6} {'风险':>4} {'严重':>4} {'引用':>6} {'待办覆盖':>8} {'耗时':>7}  结论",
        "-" * 92,
    ]
    for c in result["cases"]:
        lines.append(
            f"{c['name'][:22]:<24} {c['score']:>6} {c['risk_total']:>4} {c['critical']:>4} "
            f"{c['citation_coverage'] * 100:>5.1f}% {c['todo_coverage'] * 100:>7.1f}% "
            f"{c['duration_ms']:>5}ms  {'通过' if c['passed'] else '失败'}"
        )
        for v in c["violations"]:
            lines.append(f"    ! {v}")
    return "\n".join(lines)
