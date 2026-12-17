"""Skill 3: conversation signals + grounded claim extraction.

Two extractors run side by side:
- deterministic regex (always available, explainable);
- optional LLM (candidate generation only, every quote must match the source).
Claims that fail the quote check are rejected and counted in the audit.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from ..config import NEGATIVE_WORDS
from ..llm import LLMError, get_llm
from ..models import Claim, SkillResult
from ..textutil import fmt_dt, normalize_ws, pct
from .base import Skill, SkillError

_MONEY_RE = re.compile(r"(?:赔|补偿|退款|退|返|给|补|送)[^。！？\n]{0,24}?(\d{2,5})\s*(?:元|块)")
_ANY_MONEY_RE = re.compile(r"(\d{2,5})\s*(?:元|块)")
_PROMISE_RE = re.compile(r"赔|补偿|退款|退全款|全额退|免单|补您|补你|送您|送你|私下|优惠券|代金券")
_REPORTED_RE = re.compile(r"(?:客服|官方|你们|销售)(?:曾|又)?(?:说|承诺|表示|答应|保证)")
_CASH_RE = re.compile(r"现金|私下|转账|红包")
_COUPON_RE = re.compile(r"券|代金券|优惠券|小样|赠品")


def _claim_type(text: str, amount: int | None) -> str:
    if _CASH_RE.search(text):
        return "cash"
    if _COUPON_RE.search(text):
        return "coupon"
    if "退" in text:
        return "refund"
    return "other"


def _extract_amount(text: str) -> int | None:
    m = _ANY_MONEY_RE.search(text)
    return int(m.group(1)) if m else None


class ConversationInsightSkill(Skill):
    name = "conversation_insight"
    title = "对话洞察"
    description = "解析私域/会话记录，区分客服与客户发言，统计负面率，抽取赔付承诺并做逐字引用校验。"
    timeout = 10
    input_schema = {"type": "object", "required": ["sources"], "properties": {"sources": {"type": "array"}}}
    output_schema = {
        "type": "object",
        "properties": {
            "message_total": {"type": "integer"},
            "negative_rate": {"type": "number"},
            "claims": {"type": "array"},
            "llm_audit": {"type": "object"},
        },
    }

    def run(self, ctx) -> SkillResult:
        if not ctx.messages:
            raise SkillError("没有可分析的会话记录")
        msgs = sorted(ctx.messages, key=lambda m: (m.ts or ctx.as_of or m.line, m.line))
        customer = [m for m in msgs if m.role == "customer"]
        staff = [m for m in msgs if m.role == "staff"]
        negative = [m for m in customer if any(w in m.text for w in NEGATIVE_WORDS)]
        numeric_legal = re.compile(r"(?<!\d)(?:12315|12378|12345)(?!\d)")
        legal_words = (
            "黑猫", "市场监管局", "药监局", "媒体", "曝光",
            "起诉", "法院", "律师", "记者",
        )
        legal = [
            m for m in customer
            if any(w in m.text for w in legal_words) or numeric_legal.search(m.text)
        ]

        claims: list[Claim] = []
        claims.extend(self._rule_claims(ctx, msgs))
        claims.extend(self._ticket_claims(ctx))
        claims, audit = self._llm_claims(ctx, msgs, claims)

        # exact-quote gate for every claim, before any downstream risk uses it
        verified: list[Claim] = []
        rejected: list[dict] = list(audit.get("rejected_examples", []))
        for c in claims:
            src = ctx.source(c.source_id)
            line_text = ctx.source_line(c.source_id, c.line)
            if src and c.quote and normalize_ws(c.quote) in normalize_ws(line_text):
                verified.append(c)
            else:
                rejected.append({"source": src.name if src else c.source_id,
                                 "line": c.line, "quote": c.quote,
                                 "reason": "quote not found in source line"})
        # de-duplicate identical source+quote
        deduped: list[Claim] = []
        seen = set()
        for c in verified:
            key = (c.source_id, c.line, normalize_ws(c.quote))
            if key in seen:
                continue
            seen.add(key)
            c.id = f"C-{len(deduped) + 1:03d}"
            deduped.append(c)
        ctx.claims = deduped
        audit.update({
            "candidates": len(claims),
            "accepted": len(deduped),
            "rejected": len(rejected),
            "rejected_examples": rejected[:5],
        })
        ctx.llm_audit = audit

        by_day: dict[str, dict] = defaultdict(lambda: {"total": 0, "negative": 0})
        for m in msgs:
            if not m.ts:
                continue
            day = m.ts.strftime("%Y-%m-%d")
            by_day[day]["total"] += 1
            if m.role == "customer" and any(w in m.text for w in NEGATIVE_WORDS):
                by_day[day]["negative"] += 1

        metrics = {
            "message_total": len(msgs),
            "customer_messages": len(customer),
            "staff_messages": len(staff),
            "system_messages": len([m for m in msgs if m.role == "system"]),
            "participants": sorted({m.speaker for m in customer}),
            "negative_messages": len(negative),
            "negative_rate": pct(len(negative), len(customer)),
            "legal_mentions": len(legal),
            "claim_count": len(deduped),
            "time_range": [fmt_dt(min((m.ts for m in msgs if m.ts), default=None)),
                           fmt_dt(max((m.ts for m in msgs if m.ts), default=None))],
            "daily": dict(sorted(by_day.items())),
        }
        ctx.insights["conversations"] = metrics
        ctx.metrics.update({
            "message_total": metrics["message_total"],
            "conversation_negative_rate": metrics["negative_rate"],
            "legal_mentions": metrics["legal_mentions"],
        })
        summary = (
            f"对话 {len(msgs)} 条（客户 {len(customer)} / 客服 {len(staff)}），"
            f"负面率 {metrics['negative_rate']}%，识别承诺 {len(deduped)} 条"
            + (f"，LLM 候选 {audit.get('candidates', 0)} 条" if audit.get("enabled") else "，规则模式")
        )
        return self.ok(summary, **metrics, claims=[c.to_dict() for c in deduped], llm_audit=audit)

    # ------------------------------------------------------------ regex
    def _rule_claims(self, ctx, msgs) -> list[Claim]:
        claims: list[Claim] = []
        for m in msgs:
            text = m.text.strip()
            if not text:
                continue
            if m.role == "staff":
                actor = "staff"
            elif m.role == "customer" and _REPORTED_RE.search(text):
                actor = "reported"
            else:
                continue
            if not (_PROMISE_RE.search(text) or _CASH_RE.search(text)):
                continue
            amount = _extract_amount(text)
            ctype = _claim_type(text, amount)
            # ignore generic "退款" words without a commitment shape
            if ctype == "refund" and not re.search(r"退全款|全额退|可以退|给您退|给您退款|承诺.*退", text):
                continue
            if ctype == "other" and amount is None:
                continue
            # generic "we will register it" is not a compensation commitment
            if amount is None and not re.search(
                r"送您|送你|补您|补你|赔您|赔你|退全款|全额退|可以退|优惠券|代金券|承诺", text
            ):
                continue
            claims.append(Claim("", text, actor, ctype, amount, m.source_id, m.line, text,
                                confidence=0.9 if actor == "staff" else 0.7))
        return claims

    def _ticket_claims(self, ctx) -> list[Claim]:
        claims: list[Claim] = []
        for t in ctx.tickets:
            if not _REPORTED_RE.search(t.description):
                continue
            if not _PROMISE_RE.search(t.description):
                continue
            amount = _extract_amount(t.description)
            claims.append(Claim(
                "", t.description, "reported", _claim_type(t.description, amount), amount,
                t.source_id, t.line, t.description, confidence=0.65,
            ))
        return claims

    # ------------------------------------------------------------ optional LLM
    def _llm_claims(self, ctx, msgs, current: list[Claim]) -> tuple[list[Claim], dict]:
        client = get_llm(ctx)
        audit = {
            "enabled": bool(client.enabled), "model": client.model if client.enabled else "",
            "attempted": 0, "accepted": 0, "rejected": 0, "fallback": "",
            "rejected_examples": [],
        }
        if not client.enabled or not ctx.options.get("use_llm", True):
            return current, audit
        candidates = [
            {"id": f"{m.source_id}:{m.line}", "speaker": m.speaker, "role": m.role, "text": m.text}
            for m in msgs if m.role in {"staff", "customer"} and len(m.text) <= 300
        ]
        if not candidates:
            return current, audit
        audit["attempted"] = len(candidates)
        try:
            data = client.extract_claims(candidates)
        except LLMError as exc:
            audit["fallback"] = str(exc)
            ctx.warnings.append("LLM 承诺抽取失败，已自动回退到规则抽取")
            ctx.add_trace("fallback", "insight", self.name, f"LLM 不可用，回退规则：{exc}")
            return current, audit

        by_id = {f"{m.source_id}:{m.line}": m for m in msgs}
        accepted = 0
        for item in data.get("claims", []):
            if not isinstance(item, dict):
                continue
            m = by_id.get(str(item.get("id", "")))
            quote = str(item.get("quote", "")).strip()
            if not m or not quote:
                audit["rejected"] += 1
                continue
            if normalize_ws(quote) not in normalize_ws(m.text):
                audit["rejected"] += 1
                if len(audit["rejected_examples"]) < 5:
                    audit["rejected_examples"].append({
                        "source": ctx.source(m.source_id).name if ctx.source(m.source_id) else m.source_id,
                        "line": m.line, "quote": quote,
                        "reason": "LLM 引用与原文不一致（疑似改写/编造）",
                    })
                continue
            amount = item.get("amount")
            try:
                amount = int(amount) if amount is not None else None
            except (TypeError, ValueError):
                amount = None
            if amount is None:
                amount = _extract_amount(quote)
            ctype = str(item.get("type") or _claim_type(quote, amount))
            if ctype not in {"cash", "coupon", "refund", "other"}:
                ctype = _claim_type(quote, amount)
            actor = str(item.get("actor") or ("staff" if m.role == "staff" else "customer"))
            if actor not in {"staff", "customer", "reported", "unknown"}:
                actor = "unknown"
            current.append(Claim("", quote, actor, ctype, amount, m.source_id, m.line, quote,
                                 confidence=0.85))
            accepted += 1
        audit["accepted"] = accepted
        return current, audit
