"""Skill 5: retrieve policy clauses and judge commitments against them.

Retrieval is BM25 over character bigrams; judgement is explicit code, not a
free-form LLM opinion. A finding always carries both the claim quote and the
policy quote so a human can re-check it.
"""
from __future__ import annotations

import re

from ..models import Evidence, PolicyFinding, SkillResult
from ..textutil import BM25Index
from .base import Skill, SkillError

_CASH_FORBID = re.compile(r"现金[^。；\n]{0,30}(?:不允许|不得|禁止|一律不)|(?:不允许|不得|禁止)[^。；\n]{0,20}现金")
_LIMIT_RE = re.compile(r"(?:不超过|上限|最多|≤|<=)\s*(\d{2,5})\s*元")
_REFUND_RE = re.compile(r"退全款|全额退|全款退|可以退|给您退")


class PolicyCheckSkill(Skill):
    name = "policy_check"
    title = "政策核对"
    description = "建立政策条款索引，把客服承诺逐条对照退款/补偿/隐私条款，输出冲突、合规或待确认。"
    timeout = 8
    input_schema = {"type": "object", "required": ["sources"], "properties": {"sources": {"type": "array"}}}
    output_schema = {
        "type": "object",
        "properties": {
            "clauses": {"type": "integer"},
            "findings": {"type": "array"},
            "conflicts": {"type": "integer"},
        },
    }

    def run(self, ctx) -> SkillResult:
        policy_sources = ctx.policy_sources()
        if not policy_sources:
            raise SkillError("没有政策/制度类文档，无法做条款核对")
        clauses: list[dict] = []
        for src in policy_sources:
            paras = src.paragraphs or []
            if not paras:
                for i, line in enumerate(src.lines, start=1):
                    if line.strip():
                        paras.append(type("P", (), {"text": line.strip(), "line": i, "heading": ""})())
            for p in paras:
                text = p.text.strip()
                if len(text) < 6:
                    continue
                clauses.append({
                    "source_id": src.id, "file": src.name, "line": p.line,
                    "heading": getattr(p, "heading", ""), "text": text,
                })
        if not clauses:
            raise SkillError("政策文档中没有可用条款")
        index = BM25Index(clauses)
        ctx.policy_index = index
        ctx.policy_clauses = clauses
        ctx.insights["policy"] = {
            "files": [s.name for s in policy_sources],
            "clauses": len(clauses),
            "version_hint": self._version_hint(policy_sources),
        }

        findings: list[PolicyFinding] = []
        for claim in ctx.claims:
            finding = self._judge(ctx, index, claim)
            findings.append(finding)
        ctx.policy_findings = findings
        conflicts = sum(1 for f in findings if f.verdict == "conflict")
        unclear = sum(1 for f in findings if f.verdict == "unclear")
        return self.ok(
            f"政策条款 {len(clauses)} 条，核对承诺 {len(findings)} 条：冲突 {conflicts}，"
            f"待确认 {unclear}，合规 {len(findings) - conflicts - unclear}",
            clauses=len(clauses), findings=[f.to_dict() for f in findings],
            conflicts=conflicts, unclear=unclear,
        )

    def _version_hint(self, sources) -> str:
        for src in sources:
            m = re.search(r"V?\d+\.\d+|20\d{2}[-年]\d{1,2}[-月]\d{1,2}日?生效", src.name + " " + src.text[:500])
            if m:
                return m.group(0)
        return "未标注版本"

    def _best_clause(self, index: BM25Index, claim, query_extra: str = "") -> tuple[dict | None, float]:
        query = claim.text + " " + claim.type + " " + query_extra
        hits = index.search(query, top_k=5)
        if not hits:
            return None, 0.0
        # prefer clauses containing the strongest signal words
        priority = ["现金", "补偿", "退款", "拆封", "隐私", "手机号", "上报", "过敏"]
        for word in priority:
            for doc, score in hits:
                if word in doc["text"]:
                    return doc, score
        return hits[0][0], hits[0][1]

    def _judge(self, ctx, index: BM25Index, claim) -> PolicyFinding:
        clause, score = self._best_clause(index, claim)
        actor = claim.actor
        quote = claim.quote
        if not clause:
            return PolicyFinding(
                id="", claim_id=claim.id, claim=quote, actor=actor, amount=claim.amount,
                verdict="unclear", reason="政策库未检索到相关条款", rule="POLICY-NOMATCH",
                claim_evidence=self._claim_ev(ctx, claim), confidence=0.4,
            )
        if claim.type == "refund" or _REFUND_RE.search(quote):
            hits = index.search(quote + " 拆封 七天无理由 质量问题 退款 到账", top_k=10)
            if "到账" in quote:
                timing = next((doc for doc, _ in hits
                               if "到账" in doc["text"] or "退款审核" in doc["text"]), None)
                if timing:
                    clause = timing
            elif "拆封" in quote:
                unpacked = next((doc for doc, _ in hits if "拆封" in doc["text"]), None)
                if unpacked:
                    clause = unpacked
        policy_ev = Evidence(
            file=clause["file"], line=clause["line"], quote=clause["text"],
            kind="quote", label="政策条款",
        )
        claim_ev = self._claim_ev(ctx, claim)
        text = clause["text"]
        lower = text.replace(" ", "")

        if claim.type == "cash" or "现金" in quote:
            if _CASH_FORBID.search(text):
                return PolicyFinding(
                    "", claim.id, quote, actor, claim.amount, "conflict",
                    "政策明确禁止现金补偿；该承诺超出客服权限", "POLICY-CASH-01",
                    claim_ev, policy_ev, 0.92,
                )
            return PolicyFinding(
                "", claim.id, quote, actor, claim.amount, "unclear",
                "涉及现金补偿，需核对授权审批记录", "POLICY-CASH-02",
                claim_ev, policy_ev, 0.6,
            )

        if claim.amount is not None:
            limits = [int(x) for x in _LIMIT_RE.findall(text)]
            if limits:
                limit = min(limits)
                if claim.amount > limit:
                    return PolicyFinding(
                        "", claim.id, quote, actor, claim.amount, "conflict",
                        f"承诺金额 {claim.amount} 元超过条款上限 {limit} 元", "POLICY-LIMIT-01",
                        claim_ev, policy_ev, 0.88,
                    )
                return PolicyFinding(
                    "", claim.id, quote, actor, claim.amount, "ok",
                    f"承诺金额 {claim.amount} 元未超过条款上限 {limit} 元", "POLICY-LIMIT-02",
                    claim_ev, policy_ev, 0.82,
                )

        if claim.type == "refund" or _REFUND_RE.search(quote):
            if "到账" in quote:
                return PolicyFinding(
                    "", claim.id, quote, actor, claim.amount, "unclear",
                    "承诺的是到账时效，需与财务/支付渠道核对；政策只约定审核与到账区间", "POLICY-REFUND-ETA",
                    claim_ev, policy_ev, 0.55,
                )
            if "拆封" in quote and "未拆封" in text and (
                "不满意" in quote or "质量" not in quote
            ):
                return PolicyFinding(
                    "", claim.id, quote, actor, claim.amount, "conflict",
                    "拆封后不满意不属于「七天无理由」范围；除非质检确认为质量问题", "POLICY-REFUND-01",
                    claim_ev, policy_ev, 0.78,
                )
            if "质量" in text and "质检" in text:
                return PolicyFinding(
                    "", claim.id, quote, actor, claim.amount, "unclear",
                    "退款成立需先完成质量质检，当前资料不足以确认", "POLICY-REFUND-02",
                    claim_ev, policy_ev, 0.62,
                )
            return PolicyFinding(
                "", claim.id, quote, actor, claim.amount, "unclear",
                "需结合签收时间与商品状态判断是否符合退款条件", "POLICY-REFUND-03",
                claim_ev, policy_ev, 0.55,
            )

        if claim.type == "coupon":
            limits = [int(x) for x in _LIMIT_RE.findall(text)]
            if limits and claim.amount and claim.amount > min(limits):
                return PolicyFinding(
                    "", claim.id, quote, actor, claim.amount, "conflict",
                    f"券/赠品价值 {claim.amount} 元超过一线权限 {min(limits)} 元", "POLICY-COUPON-01",
                    claim_ev, policy_ev, 0.8,
                )
            return PolicyFinding(
                "", claim.id, quote, actor, claim.amount, "ok",
                "券类补偿在客服权限范围内", "POLICY-COUPON-02",
                claim_ev, policy_ev, 0.7,
            )

        return PolicyFinding(
            "", claim.id, quote, actor, claim.amount, "unclear",
            "承诺内容与条款相关，但需要业务确认", "POLICY-OTHER-01",
            claim_ev, policy_ev, 0.5,
        )

    def _claim_ev(self, ctx, claim) -> Evidence:
        src = ctx.source(claim.source_id)
        return Evidence(
            file=src.name if src else claim.source_id, line=claim.line,
            quote=claim.quote, kind="quote", label="原始表述",
        )
