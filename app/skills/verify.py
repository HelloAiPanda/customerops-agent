"""Skill 7: evidence verifier / hallucination gate.

Rules enforced:
1. every quote must exist verbatim in the named source (whitespace-normalized);
2. every record reference must match the parsed ticket fields;
3. a risk with no surviving evidence is removed from the report;
4. key numeric metrics are recomputed from structured records.
"""
from __future__ import annotations

from ..models import SkillResult
from ..textutil import find_line, normalize_ws
from .base import Skill


class VerifySkill(Skill):
    name = "verify"
    title = "证据校验"
    description = "逐条校验引用是否逐字出现在原文、记录字段是否与解析结果一致，并剔除无证据风险。"
    timeout = 6
    input_schema = {"type": "object", "properties": {"risks": {"type": "array"}}}
    output_schema = {
        "type": "object",
        "properties": {
            "citation_coverage": {"type": "number"},
            "valid": {"type": "integer"},
            "rejected": {"type": "array"},
        },
    }

    def run(self, ctx) -> SkillResult:
        total = valid = 0
        rejected = []
        corrected = []
        kept = []
        tickets = {t.ticket_id: t for t in ctx.tickets}

        for risk in ctx.risks:
            fresh = []
            for ev in risk.evidence:
                total += 1
                src = ctx.source_by_name(ev.file)
                if not src or src.status != "ok":
                    rejected.append(self._reject(risk, ev, "来源文件不存在或未成功解析"))
                    continue
                if ev.kind == "record":
                    ok, reason = self._check_record(ev, tickets)
                else:
                    ok, reason = self._check_quote(src, ev)
                if not ok:
                    rejected.append(self._reject(risk, ev, reason))
                    continue
                # fix a wrong line number if the quote is present elsewhere
                if ev.kind == "quote" and ev.line and normalize_ws(ev.quote) not in normalize_ws(
                    ctx.source_line(src.id, ev.line)
                ):
                    real = find_line(src.text, ev.quote)
                    if real:
                        corrected.append({"file": ev.file, "from": ev.line, "to": real})
                        ev.line = real
                valid += 1
                fresh.append(ev)

            policy_fresh = []
            for ev in risk.policy_basis:
                total += 1
                src = ctx.source_by_name(ev.file)
                if src and src.status == "ok" and normalize_ws(ev.quote) in normalize_ws(src.text):
                    valid += 1
                    policy_fresh.append(ev)
                else:
                    rejected.append(self._reject(risk, ev, "政策引用未在原文中找到"))

            if not fresh:
                rejected.append({"risk": risk.id, "category": risk.category,
                                 "reason": "所有证据均未通过校验，风险已从报告剔除"})
                continue
            risk.evidence = fresh
            risk.policy_basis = policy_fresh
            if policy_fresh:
                risk.confidence = min(0.99, round(risk.confidence + 0.01, 2))
            kept.append(risk)

        dropped = len(ctx.risks) - len(kept)
        ctx.risks = kept
        ctx.finalize_risks()
        coverage = round(valid / total, 4) if total else (1.0 if not ctx.risks else 0.0)
        numeric = self._numeric_checks(ctx)
        numeric_ok = all(x["ok"] for x in numeric)
        ctx.verification = {
            "citation_coverage": coverage,
            "evidence_total": total,
            "evidence_valid": valid,
            "rejected": rejected[:20],
            "rejected_count": len(rejected),
            "dropped_risks": dropped,
            "line_corrections": corrected,
            "numeric_checks": numeric,
            "numeric_ok": numeric_ok,
        }
        ctx.needs_repair = coverage < 0.95 or dropped > 0 or not numeric_ok
        status = "通过" if not ctx.needs_repair else "需修复"
        return self.ok(
            f"证据覆盖率 {coverage * 100:.1f}%（{valid}/{total}），剔除风险 {dropped} 项，"
            f"数值校验 {sum(1 for x in numeric if x['ok'])}/{len(numeric)}，结论：{status}",
            citation_coverage=coverage, valid=valid, total=total,
            rejected=rejected[:20], dropped=dropped, numeric=numeric,
        )

    def _check_quote(self, src, ev) -> tuple[bool, str]:
        if not ev.quote:
            return False, "引用为空"
        if normalize_ws(ev.quote) in normalize_ws(src.text):
            return True, ""
        return False, "引用未逐字出现在原文中（可能是改写或编造）"

    def _check_record(self, ev, tickets) -> tuple[bool, str]:
        ref = ev.record_ref or {}
        tid = ref.get("ticket_id")
        ticket = tickets.get(tid)
        if not ticket:
            return False, f"记录引用的工单 {tid} 不存在"
        for field in ("level", "status", "first_response_min", "resolve_hours", "satisfaction"):
            if field in ref and ref[field] != getattr(ticket, field, None):
                return False, f"工单 {tid} 的 {field} 与解析结果不一致"
        return True, ""

    def _reject(self, risk, ev, reason: str) -> dict:
        return {"risk": risk.id, "category": risk.category, "file": ev.file,
                "line": ev.line, "quote": ev.quote[:120], "reason": reason}

    def _numeric_checks(self, ctx) -> list[dict]:
        checks = []
        m = ctx.insights.get("tickets") or {}
        if m:
            measured = [t for t in ctx.tickets if t.first_response_min is not None and t.created_at]
            ok_count = 0
            for t in measured:
                limit = {"黑金": 10, "白金": 30, "普通": 60}.get(t.level, 60)
                if (t.first_response_min or 0) <= limit:
                    ok_count += 1
            expected = round(100.0 * ok_count / len(measured), 1) if measured else 0.0
            checks.append({
                "name": "first_response_rate", "expected": expected,
                "actual": m.get("first_response_rate"), "ok": abs(expected - (m.get("first_response_rate") or 0)) < 0.05,
            })
        for risk in ctx.risks:
            if risk.category == "refund_delay":
                ids = risk.metrics.get("ticket_ids", [])
                exists = all(any(t.ticket_id == tid for t in ctx.tickets) for tid in ids)
                checks.append({"name": f"{risk.id}.refund_ticket_refs", "expected": True,
                               "actual": exists, "ok": exists})
            if risk.category == "product_safety":
                ids = risk.metrics.get("ticket_ids", [])
                exists = all(any(t.ticket_id == tid for t in ctx.tickets) for tid in ids)
                checks.append({"name": f"{risk.id}.safety_ticket_refs", "expected": True,
                               "actual": exists, "ok": exists})
        return checks
