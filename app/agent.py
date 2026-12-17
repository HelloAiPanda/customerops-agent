"""Agent orchestrator: plan -> execute -> verify -> re-plan -> report."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from .config import RUN_DIR, ensure_dirs, llm_enabled
from .context import AgentContext
from .executor import Executor
from .models import SourceFile
from .planner import Planner
from .report import render_todos_csv
from .skills.action_plan import ActionPlanSkill
from .skills.base import SkillRegistry
from .skills.conversation_insight import ConversationInsightSkill
from .skills.document_insight import DocumentInsightSkill
from .skills.parse_materials import ParseMaterialsSkill
from .skills.policy_check import PolicyCheckSkill
from .skills.report_compose import ReportComposeSkill
from .skills.risk_repair import RiskRepairSkill
from .skills.risk_scan import RiskScanSkill
from .skills.ticket_insight import TicketInsightSkill
from .skills.verify import VerifySkill
from .config import MAX_STEPS


def build_registry() -> SkillRegistry:
    reg = SkillRegistry()
    for skill in (
        ParseMaterialsSkill(), TicketInsightSkill(), ConversationInsightSkill(),
        DocumentInsightSkill(), PolicyCheckSkill(), RiskScanSkill(), VerifySkill(),
        RiskRepairSkill(), ActionPlanSkill(), ReportComposeSkill(),
    ):
        reg.register(skill)
    return reg


REGISTRY = build_registry()


class Agent:
    def __init__(self, registry: SkillRegistry | None = None):
        self.registry = registry or REGISTRY

    def run(self, paths: list[str], options: dict | None = None) -> dict:
        ensure_dirs()
        options = dict(options or {})
        ctx = AgentContext(paths=[str(p) for p in paths], options=options)
        ctx.mode = "llm" if llm_enabled() and options.get("use_llm", True) else "rule"
        planner = Planner()
        executor = Executor()
        ctx.add_trace("run_start", "S00", "agent", f"开始分析 {len(paths)} 份资料，模式 {ctx.mode}")

        steps = 0
        while steps < MAX_STEPS:
            nxt = planner.next_action(ctx)
            if not nxt:
                break
            skill_name, reason = nxt
            planner.record(ctx, skill_name, reason)
            try:
                skill = self.registry.get(skill_name)
            except KeyError as exc:
                ctx.add_trace("tool_error", f"S{steps + 1:02d}", skill_name, str(exc))
                planner.mark_done(skill_name)
                steps += 1
                continue
            result = executor.run(skill, ctx)
            planner.mark_done(skill_name)
            steps += 1
            if not result.ok and skill_name == "parse_materials":
                break
            if not result.ok and skill_name == "verify":
                ctx.verification = {
                    "citation_coverage": 0.0, "evidence_total": 0, "evidence_valid": 0,
                    "rejected": [], "rejected_count": 0, "dropped_risks": 0,
                    "numeric_checks": [], "numeric_ok": False,
                }
            if not result.ok:
                ctx.warnings.append(f"规划中的 {skill_name} 未能完成，后续按可用数据继续")

        ctx.as_of = ctx.as_of or ctx.compute_as_of() or datetime.now()
        ctx.finished_at = datetime.now()
        ctx.metrics["duration_ms"] = int((ctx.finished_at - ctx.started_at).total_seconds() * 1000)
        ctx.metrics["step_count"] = len(ctx.plan)
        if not ctx.report_markdown:
            ctx.report_markdown = self._failure_report(ctx)

        ctx.add_trace("run_end", "S99", "agent", "分析结束")
        payload = ctx.to_payload()
        self._persist(ctx, payload)
        return payload

    # ------------------------------------------------------------ persistence
    def _persist(self, ctx, payload: dict) -> None:
        if ctx.options.get("no_persist"):
            return
        try:
            out = RUN_DIR / ctx.run_id
            out.mkdir(parents=True, exist_ok=True)
            ctx.metrics["artifacts_dir"] = str(out)
            payload["metrics"]["artifacts_dir"] = str(out)
            (out / "report.md").write_text(ctx.report_markdown, encoding="utf-8")
            (out / "report.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            (out / "todos.csv").write_text(render_todos_csv(ctx), encoding="utf-8-sig")
            (out / "trace.json").write_text(
                json.dumps([t.to_dict() for t in ctx.trace], ensure_ascii=False, indent=2),
                encoding="utf-8")
            manifest = {
                "run_id": ctx.run_id, "mode": ctx.mode, "as_of": payload.get("as_of"),
                "generated_at": ctx.finished_at.isoformat(timespec="seconds") if ctx.finished_at else "",
                "files": [
                    {"name": s.name, "sha256": s.sha256, "kind": s.kind, "status": s.status}
                    for s in ctx.sources
                ],
            }
            (out / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            ctx.warnings.append(f"结果落盘失败：{exc}")

    # ------------------------------------------------------------ failure report
    def _failure_report(self, ctx) -> str:
        lines = [
            "# 客服业务风险分析报告", "",
            "> **本次未能完成分析。** 系统保留了失败原因和运行轨迹，便于修复后重跑。", "",
            "## 处理结果", "",
            f"- 接入资料：{len(ctx.paths)} 个；成功解析：{len([s for s in ctx.sources if s.status == 'ok'])} 个。",
            f"- 运行模式：{ctx.mode}；降级：{'是' if ctx.degraded else '否'}。",
            "",
            "## 数据质量与错误", "",
        ]
        if ctx.data_issues:
            lines += ["| 文件 | 行 | 级别 | 问题 | 说明 |", "|---|---|---|---|---|"]
            for i in ctx.data_issues:
                lines.append(f"| {i['file']} | {i['line'] or '—'} | {i['level']} | {i['message']} | {i.get('detail', '')} |")
        else:
            lines.append("- 无结构化错误；请检查文件是否为空或格式是否受支持。")
        lines += ["", "## 建议", "",
                  "1. 确认文件为 CSV/TSV/TXT/MD/JSON/XLSX/DOCX，且编码为 UTF-8 或 GBK。",
                  "2. 至少提供一类业务资料（工单、会话、政策、纪要中的任意一种）。",
                  "3. 修复后重新运行；本次运行的 trace 已保留在 `runtime/runs/` 下。", ""]
        return "\n".join(lines)


def available_tools() -> list[dict]:
    return REGISTRY.catalog()
