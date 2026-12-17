"""Skill 8: self-repair after a failed verification pass.

The repair is intentionally conservative: it drops weak/ungrounded items and
keeps the audit trail. It never "rewrites" a quote to make it pass.
"""
from __future__ import annotations

from ..models import SkillResult
from .base import Skill


class RiskRepairSkill(Skill):
    name = "risk_repair"
    title = "证据修复"
    description = "当证据覆盖率不足时，降级低置信度风险、剔除无法自证的内容，然后重新校验。"
    timeout = 5
    input_schema = {"type": "object", "properties": {"risks": {"type": "array"}}}
    output_schema = {"type": "object", "properties": {"removed": {"type": "integer"}}}

    def run(self, ctx) -> SkillResult:
        before = len(ctx.risks)
        removed = []
        kept = []
        for r in ctx.risks:
            if not r.evidence:
                removed.append({"risk": r.id, "reason": "无有效证据"})
                continue
            if r.confidence < 0.55:
                removed.append({"risk": r.id, "reason": f"置信度过低（{r.confidence}）"})
                continue
            if r.source == "llm" and not r.policy_basis and r.category == "unauthorized_commitment":
                removed.append({"risk": r.id, "reason": "LLM 推断且无政策依据"})
                continue
            if len(r.evidence) == 1 and r.confidence < 0.7:
                r.confidence = round(max(0.55, r.confidence - 0.05), 2)
            kept.append(r)
        ctx.risks = kept
        ctx.finalize_risks()
        ctx.repair_done = True
        ctx.warnings.append("证据校验未完全通过，已执行一次保守修复（保留审计记录）")
        return self.ok(
            f"修复完成：剔除 {len(removed)} 项风险，保留 {len(kept)} 项；原始证据未被改写",
            removed=len(removed), details=removed,
        )
