"""Dynamic planner.

The planner re-evaluates the context after every skill. It chooses the next
capability from what is actually present, records why, and inserts repair /
human-review steps when verification is weak. This is intentionally not a
fixed prompt chain.
"""
from __future__ import annotations

from .context import AgentContext


class Planner:
    def __init__(self):
        self.done: set[str] = set()
        self.verify_count = 0
        self.step_no = 0

    def next_action(self, ctx: AgentContext) -> tuple[str, str] | None:
        if "parse_materials" not in self.done:
            return "parse_materials", "接入资料先做格式/编码/结构解析，后续能力依赖解析结果"

        ok_sources = [s for s in ctx.sources if s.status == "ok"]
        if not ok_sources:
            return None

        has_tickets = any(s.kind == "tickets" and s.rows for s in ok_sources)
        has_chat = bool(ctx.messages)
        has_docs = any(s.kind in {"notes", "qc", "doc"} and (s.lines or s.rows) for s in ok_sources)
        has_policy = bool(ctx.policy_sources())

        if has_tickets and "ticket_insight" not in self.done:
            return "ticket_insight", f"检测到 {sum(len(s.rows) for s in ok_sources if s.kind == 'tickets')} 行工单，先计算时效/满意度/批次聚类"
        if has_chat and "conversation_insight" not in self.done:
            return "conversation_insight", f"检测到 {len(ctx.messages)} 条会话，抽取承诺并统计负面情绪"
        if has_docs and "document_insight" not in self.done:
            return "document_insight", "检测到周会/交接/质检类文档，扫描流程违规与产能信号"
        if has_policy and "policy_check" not in self.done:
            extra = f"，已有 {len(ctx.claims)} 条承诺待核对" if ctx.claims else "，先建立条款索引供后续引用"
            return "policy_check", "检测到政策/制度文档" + extra
        if (has_tickets or has_chat or has_docs) and "risk_scan" not in self.done:
            return "risk_scan", "可用信号已就绪，执行跨资料风险聚合（承诺/安全/时效/隐私/流程）"
        if "verify" not in self.done and self.verify_count == 0:
            reason = (
                f"已识别 {len(ctx.risks)} 项风险，进入证据逐字校验与数值复核"
                if ctx.risks else "未识别到风险，仍校验引用口径并记录覆盖率为 0"
            )
            return "verify", reason
        if ctx.needs_repair and not ctx.repair_done:
            return "risk_repair", "证据覆盖率不足或数值校验失败，执行保守修复后再次校验"
        if ctx.repair_done and self.verify_count < 2:
            return "verify", "修复后二次校验，确认只保留可自证的风险"
        if ("risk_scan" in self.done or "verify" in self.done) and "action_plan" not in self.done:
            if ctx.risks:
                return "action_plan", f"按 {len(ctx.risks)} 项风险生成责任人/截止时间/验收标准，高危项强制人工复核"
            if any(i["level"] in {"error", "warn"} for i in ctx.data_issues):
                return "action_plan", "无业务风险，但存在数据质量问题，生成数据修复待办"
        if "report_compose" not in self.done:
            return "report_compose", "风险、证据与待办均已就绪，生成结构化报告并标注人工复核边界"
        return None

    def record(self, ctx: AgentContext, skill: str, reason: str) -> None:
        self.step_no += 1
        ctx.add_plan(f"S{self.step_no:02d}", skill, reason)
        ctx.add_trace("decision", f"S{self.step_no:02d}", skill, f"规划：{reason}")

    def mark_done(self, skill: str) -> None:
        self.done.add(skill)
        if skill == "verify":
            self.verify_count += 1
