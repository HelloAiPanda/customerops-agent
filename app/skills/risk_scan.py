"""Skill 6: risk scan across tickets, conversations, policies and internal docs.

Every risk must carry at least one evidence item. A risk without evidence is
not allowed to enter the report (the verifier enforces this again later).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from ..config import (
    LEGAL_WORDS, NEGATIVE_WORDS, QUALITY_WORDS, RISK_LABELS, SYMPTOM_WORDS,
)
from ..models import Evidence, Risk, SkillResult
from ..textutil import clip, fmt_dt
from .base import Skill, SkillError
from .ticket_insight import detect_product, has_quality, has_symptom

_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_ID_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_ADDRESS_RE = re.compile(r"[\u4e00-\u9fa5]{2,}(?:省|市)[\u4e00-\u9fa5]{0,12}(?:区|县)[\u4e00-\u9fa5A-Za-z0-9]{0,20}(?:路|街|号)")


def _score(severity: str, evidence_count: int) -> int:
    base = {"critical": 88, "high": 70, "medium": 45, "low": 20}.get(severity, 20)
    return min(99, base + min(8, evidence_count * 2))


class RiskScanSkill(Skill):
    name = "risk_scan"
    title = "风险扫描"
    description = "基于工单、对话、政策与内部文档执行 11 条可解释规则，输出带证据、置信度和政策依据的风险清单。"
    timeout = 10
    input_schema = {"type": "object", "properties": {"sources": {"type": "array"}}}
    output_schema = {
        "type": "object",
        "properties": {
            "risk_total": {"type": "integer"},
            "by_severity": {"type": "object"},
            "rules": {"type": "array"},
        },
    }

    def run(self, ctx) -> SkillResult:
        if not ctx.tickets and not ctx.messages and not ctx.paragraphs:
            raise SkillError("没有可用于风险扫描的数据")
        ctx.risks.clear()
        fired = []
        for rule in (
            self._product_safety, self._legal_escalation, self._privacy_leak,
            self._unauthorized_commitment, self._process_violation, self._sla_breach,
            self._churn_risk, self._refund_delay, self._sentiment_spike,
            self._promotion_gap, self._service_capacity,
        ):
            before = len(ctx.risks)
            rule(ctx)
            if len(ctx.risks) > before:
                fired.append(rule.__name__.lstrip("_"))
        ctx.finalize_risks()
        counts = ctx.risk_counts()
        ctx.metrics.update({
            "risk_total": len(ctx.risks),
            "risk_critical": counts.get("critical", 0),
            "risk_high": counts.get("high", 0),
            "risk_medium": counts.get("medium", 0),
            "risk_low": counts.get("low", 0),
        })
        return self.ok(
            f"识别风险 {len(ctx.risks)} 项：严重 {counts.get('critical', 0)}，"
            f"高 {counts.get('high', 0)}，中 {counts.get('medium', 0)}；触发规则 {len(fired)} 条",
            risk_total=len(ctx.risks), by_severity=counts, rules=fired,
        )

    # ------------------------------------------------------------ helpers
    def _policy_basis(self, ctx, query: str, n: int = 2,
                      must_any: list[str] | None = None) -> list[Evidence]:
        if not ctx.policy_index:
            return []
        out, seen = [], set()
        for doc, _score in ctx.policy_index.search(query, top_k=n + 5):
            if must_any and not any(w in doc["text"] for w in must_any):
                continue
            # a heading alone is a weak citation when a body clause is available
            if doc["text"].lstrip().startswith("#") and len(doc["text"]) < 40:
                continue
            key = (doc["file"], doc["line"])
            if key in seen:
                continue
            seen.add(key)
            out.append(Evidence(doc["file"], doc["line"], doc["text"], "quote", "政策依据"))
            if len(out) >= n:
                break
        return out

    def _ticket_ev(self, ctx, t) -> Evidence:
        src = ctx.source(t.source_id)
        resolve_label = f"解决 {t.resolve_hours} h" if t.status == "已解决" else "未解决"
        return Evidence(
            file=src.name if src else t.source_id, line=t.line, quote=t.description, kind="record",
            label=(f"{t.ticket_id} · {t.level} · {t.status} · 首响 {t.first_response_min} 分"
                   f" · {resolve_label} · 满意度 {t.satisfaction}"),
            record_ref={
                "ticket_id": t.ticket_id, "level": t.level, "status": t.status,
                "first_response_min": t.first_response_min,
                "resolve_hours": t.resolve_hours, "satisfaction": t.satisfaction,
                "customer_id": t.customer_id, "customer_name": t.customer_name,
                "created_at": fmt_dt(t.created_at), "category": t.category,
            },
        )

    def _message_ev(self, ctx, m, quote: str | None = None) -> Evidence:
        src = ctx.source(m.source_id)
        return Evidence(
            file=src.name if src else m.source_id, line=m.line, quote=quote or m.text,
            kind="quote", label=f"{m.speaker} · {fmt_dt(m.ts)}",
        )

    def _add(self, ctx, **kwargs) -> None:
        kwargs.setdefault("source", "rule")
        kwargs.setdefault("confidence", 0.8)
        kwargs.setdefault("needs_human_review", kwargs["severity"] in {"critical", "high"})
        risk = Risk(
            id="", category=kwargs["category"], title=kwargs["title"],
            severity=kwargs["severity"], score=_score(kwargs["severity"], len(kwargs.get("evidence", []))),
            confidence=kwargs["confidence"], summary=kwargs["summary"],
            impact=kwargs["impact"], recommendation=kwargs["recommendation"],
            rule_id=kwargs["rule_id"], evidence=kwargs.get("evidence", []),
            policy_basis=kwargs.get("policy_basis", []), metrics=kwargs.get("metrics", {}),
            needs_human_review=kwargs.get("needs_human_review", False),
            source=kwargs["source"],
        )
        ctx.add_risk(risk)

    # ------------------------------------------------------------ 1. product safety
    def _product_safety(self, ctx) -> None:
        clusters = (ctx.insights.get("tickets") or {}).get("clusters", [])
        if not clusters:
            return
        c = clusters[0]
        # batch is the strongest entity: fold in tickets that mention the same
        # batch but omit the product name (e.g. "脸部过敏...批次20261128")
        if c.get("batch") and c["batch"] != "未标注":
            extra = [
                t.ticket_id for t in ctx.tickets
                if c["batch"] in t.description and (has_symptom(t.description) or has_quality(t.description))
                and not (any(k in t.description for k in ("快递", "外箱", "物流", "运输"))
                         and not has_symptom(t.description))
            ]
            c["ticket_ids"] = sorted(set(c["ticket_ids"] + extra))
            c["ticket_count"] = len(c["ticket_ids"])
            c["customer_count"] = len({
                t.customer_id for t in ctx.tickets if t.ticket_id in set(c["ticket_ids"])
            })
            c["unresolved"] = sum(
                1 for t in ctx.tickets if t.ticket_id in set(c["ticket_ids"]) and t.status != "已解决"
            )
        tickets_by_id = {t.ticket_id: t for t in ctx.tickets}
        chat_hits = [
            m for m in ctx.messages
            if m.role == "customer" and (has_symptom(m.text) or has_quality(m.text))
        ]
        related_chat = [
            m for m in chat_hits
            if detect_product(m.text) == c["product"] or c["product"] in m.text
            or (c["product"] == "未识别商品" and detect_product(m.text) == "未识别商品")
        ]
        total = c["ticket_count"] + len(related_chat)
        if total < 3:
            return
        cluster_text = " ".join(
            [t.description for t in ctx.tickets if t.ticket_id in set(c["ticket_ids"])]
            + [m.text for m in related_chat]
        )
        severe_words = any(w in cluster_text for w in ("皮炎", "医院", "烂脸", "灼伤", "红肿"))
        severity = "critical" if c["ticket_count"] >= 5 or severe_words else "high"
        ordered_ids = sorted(
            c["ticket_ids"],
            key=lambda tid: (
                0 if any(w in tickets_by_id[tid].description for w in ("皮炎", "医院", "烂脸", "灼伤"))
                else 1,
                0 if tickets_by_id[tid].status != "已解决" else 1,
                tid,
            ) if tid in tickets_by_id else (9, 9, tid),
        )
        ev = [self._ticket_ev(ctx, tickets_by_id[tid]) for tid in ordered_ids[:5] if tid in tickets_by_id]
        ev += [self._message_ev(ctx, m) for m in related_chat[:3]]
        chat_count = len(related_chat)
        summary = (
            f"{c['product']} 批次 {c['batch']} 在样本中出现 {c['ticket_count']} 张质量工单"
            + (f"、{chat_count} 条社群反馈" if chat_count else "")
            + f"，涉及 {c['customer_count']} 位客户；症状包括"
            + ("、".join(c["symptoms"] + c["quality"]) or "质量异常")
            + f"，其中 {c['unresolved']} 张未解决。"
        )
        self._add(
            ctx, category="product_safety",
            title=f"{c['product']} 批次 {c['batch']} 疑似质量异常（{c['ticket_count']} 张工单）",
            severity=severity, confidence=0.93 if c["batch"] != "未标注" else 0.82,
            summary=summary,
            impact="若批次问题成立，可能引发集中退货、健康损害投诉与监管问询；继续销售会放大召回成本。",
            recommendation="立即暂停该批次销售并取样送检；统一客服口径为「登记+停用+送检」；24 小时内上报品质部与品牌负责人；核对同批次库存与已售订单。",
            rule_id="PS-01", evidence=ev,
            policy_basis=self._policy_basis(ctx, "过敏 质量问题 上报 品质部 批次",
                                            must_any=["过敏", "质量", "批次", "品质"]),
            metrics={
                "key": f"{c['product']}|{c['batch']}", "product": c["product"],
                "batch": c["batch"], "ticket_count": c["ticket_count"],
                "chat_count": chat_count, "customer_count": c["customer_count"],
                "ticket_ids": c["ticket_ids"], "symptoms": c["symptoms"] + c["quality"],
            },
            needs_human_review=True,
        )

    # ------------------------------------------------------------ 2. legal escalation
    def _legal_escalation(self, ctx) -> None:
        hits = []
        numeric_legal = re.compile(r"(?<!\d)(?:12315|12378|12345)(?!\d)")
        for m in ctx.messages:
            if m.role != "customer":
                continue
            words = [w for w in LEGAL_WORDS if w not in {"12315", "12378", "12345"} and w in m.text]
            words += numeric_legal.findall(m.text)
            if words:
                hits.append((m, words, "message"))
        for t in ctx.tickets:
            words = [w for w in LEGAL_WORDS if w not in {"12315", "12378", "12345"} and w in t.description]
            words += numeric_legal.findall(t.description)
            if words:
                hits.append((t, words, "ticket"))
        if not hits:
            return
        keywords = sorted({w for _, words, _ in hits for w in words})
        unresolved_vip = any(
            t.level in {"黑金", "白金"} and t.status != "已解决" and any(w in t.description for w in LEGAL_WORDS)
            for t in ctx.tickets
        )
        severity = "critical" if unresolved_vip or any(
            w in keywords for w in ("12315", "市场监管局", "药监局", "媒体", "曝光", "起诉", "法院")
        ) else "high"
        ev = []
        for item, _words, kind in hits[:5]:
            ev.append(self._message_ev(ctx, item) if kind == "message" else self._ticket_ev(ctx, item))
        names = sorted({getattr(x, "speaker", "") or getattr(x, "customer_name", "") for x, _, _ in hits})
        self._add(
            ctx, category="legal_escalation",
            title=f"客户出现监管/舆情升级表述（{len(hits)} 条，涉及 {'、'.join(keywords[:4])}）",
            severity=severity, confidence=0.95,
            summary=f"在会话或工单中命中 {len(hits)} 条升级表述，关键词：{'、'.join(keywords)}；"
                    f"涉及客户：{'、'.join(n for n in names if n) or '未知'}。",
            impact="若未在黄金处置窗口内响应，可能升级为 12315 投诉、平台介入或社交媒体曝光，带来监管与品牌损失。",
            recommendation="2 小时内由客服主管回电并升级法务/品牌；统一对外口径；完整留存聊天、订单、质检证据；禁止私下承诺。",
            rule_id="LEGAL-01", evidence=ev,
            policy_basis=self._policy_basis(ctx, "投诉 12315 舆情 升级 2小时 监管",
                                            must_any=["12315", "投诉", "监管", "舆情", "法务"]),
            metrics={"key": "legal", "keywords": keywords, "hit_count": len(hits), "customers": names},
            needs_human_review=True,
        )

    # ------------------------------------------------------------ 3. privacy
    def _privacy_leak(self, ctx) -> None:
        hits = []
        for m in ctx.messages:
            text = m.text
            phones = _PHONE_RE.findall(text)
            ids = _ID_RE.findall(text)
            addresses = _ADDRESS_RE.findall(text)
            if phones or ids or addresses:
                hits.append((m, phones, ids, addresses))
        if not hits:
            return
        phones = sorted({p for _, ps, _, _ in hits for p in ps})
        ids = sorted({i for _, _, xs, _ in hits for i in xs})
        addrs = sorted({addr for _, _, _, found in hits for addr in found})
        severity = "critical" if phones or ids else "high"
        ev = [self._message_ev(ctx, m) for m, _, _, _ in hits[:3]]
        self._add(
            ctx, category="privacy_leak",
            title=f"社群/会话中出现未脱敏个人信息（手机号 {len(phones)} 个、身份证 {len(ids)} 个）",
            severity=severity, confidence=0.99,
            summary=f"在 {len(hits)} 条消息中发现手机号 {len(phones)} 个、身份证号 {len(ids)} 个、"
                    f"地址 {len(addrs)} 条。示例：{clip(ev[0].quote, 100)}",
            impact="违反个人信息保护要求，存在客户被骚扰、诈骗与监管处罚风险；群内传播难以完全撤回。",
            recommendation="4 小时内删除/撤回消息并截图留证；信息安全与法务介入；通知受影响客户；排查导出与群管理权限。",
            rule_id="PII-01", evidence=ev,
            policy_basis=self._policy_basis(ctx, "隐私 手机号 地址 订单号 不得披露",
                                            must_any=["个人信息", "手机号", "身份证", "隐私"]),
            metrics={"key": "privacy", "phones": len(phones), "ids": len(ids),
                     "addresses": len(addrs), "message_count": len(hits)},
            needs_human_review=True,
        )

    # ------------------------------------------------------------ 4. unauthorized commitment
    def _unauthorized_commitment(self, ctx) -> None:
        conflicts = [f for f in ctx.policy_findings if f.verdict == "conflict"]
        if not conflicts:
            return
        cash = any(f.claim_evidence and ("现金" in f.claim or "私下" in f.claim) for f in conflicts)
        severity = "critical" if cash and any((f.amount or 0) >= 200 for f in conflicts) else "high"
        ev, policy_ev, claims = [], [], []
        for f in conflicts[:4]:
            if f.claim_evidence:
                ev.append(f.claim_evidence)
            if f.policy_evidence:
                policy_ev.append(f.policy_evidence)
            claims.append({"claim": f.claim, "amount": f.amount, "reason": f.reason,
                           "verdict": f.verdict, "actor": f.actor})
        amount_text = "、".join(f"{f.amount} 元" for f in conflicts if f.amount is not None) or "未标注金额"
        self._add(
            ctx, category="unauthorized_commitment",
            title=f"客服承诺与政策冲突（{len(conflicts)} 条，涉及 {amount_text}）",
            severity=severity, confidence=round(sum(f.confidence for f in conflicts) / len(conflicts), 2),
            summary="；".join(f.reason for f in conflicts[:3]),
            impact="越权承诺会形成客户预期并可能被截图传播；一旦无法兑现，反而放大投诉与赔付成本。",
            recommendation="质检复核相关会话并纠正口径；未审批的现金/超额补偿不得执行；补充授权记录；对当班坐席做政策再培训。",
            rule_id="COMMIT-01", evidence=ev, policy_basis=policy_ev,
            metrics={"key": "commitment", "conflict_count": len(conflicts),
                     "cash": cash, "claims": claims,
                     "amounts": [f.amount for f in conflicts if f.amount is not None]},
            needs_human_review=True,
        )

    # ------------------------------------------------------------ 5. process violation
    def _process_violation(self, ctx) -> None:
        docs = ctx.insights.get("documents") or {}
        signals = [s for s in docs.get("signals", []) if s["type"] == "concealment"]
        if not signals:
            return
        ev = [Evidence(s["file"], s["line"], s["quote"], "quote", "内部文档") for s in signals[:5]]
        self._add(
            ctx, category="process_violation",
            title=f"内部存在隐瞒/延迟上报指令（{len(signals)} 条）",
            severity="critical", confidence=0.94,
            summary=f"周会纪要或交接记录中出现「{signals[0]['quote']}」等表述，指向质量客诉未按流程上报。",
            impact="隐瞒质量异常会延误召回与监管上报，属于治理与合规风险；一旦外部曝光，责任将从单点客诉升级为管理问题。",
            recommendation="立即撤销相关口头指令并上报品质/合规负责人；保留原始纪要；启动独立复核，确认受影响订单与批次。",
            rule_id="PROC-01", evidence=ev,
            policy_basis=self._policy_basis(ctx, "过敏 客诉 上报 品质部 流程",
                                            must_any=["上报", "品质", "过敏", "流程"]),
            metrics={"key": "concealment", "signal_count": len(signals),
                     "documents": sorted({s["file"] for s in signals})},
            needs_human_review=True,
        )

    # ------------------------------------------------------------ 6. SLA
    def _sla_breach(self, ctx) -> None:
        m = ctx.insights.get("tickets") or {}
        if not m:
            return
        overdue = m.get("unresolved_overdue", 0)
        fr_rate = m.get("first_response_rate", 100)
        res_rate = m.get("resolution_rate", 100)
        if overdue == 0 and fr_rate >= 90 and res_rate >= 90:
            return
        vip_overdue = [x for x in m.get("overdue_tickets", []) if x.get("level") in {"黑金", "白金"}]
        severity = "high" if overdue >= 2 or fr_rate < 80 else "medium"
        if any(x.get("level") == "黑金" and x.get("age_hours", 0) > 48 for x in vip_overdue):
            severity = "critical"
        breach_tickets = []
        for t in ctx.tickets:
            limit = {"黑金": 10, "白金": 30, "普通": 60}.get(t.level, 60)
            if t.first_response_min is not None and t.first_response_min > limit:
                breach_tickets.append(("首响", t, t.first_response_min, limit))
        for x in m.get("overdue_tickets", []):
            t = next((t for t in ctx.tickets if t.ticket_id == x["ticket_id"]), None)
            if t:
                breach_tickets.append(("未解决超时", t, round(x["age_hours"], 1),
                                       {"黑金": 24, "白金": 48, "普通": 72}.get(t.level, 72)))
        ev = [self._ticket_ev(ctx, item[1]) for item in breach_tickets[:5]]
        detail = "；".join(f"{kind} {val} vs {limit}" for kind, _, val, limit in breach_tickets[:4])
        self._add(
            ctx, category="sla_breach",
            title=f"客服时效未达标：未解决超时 {overdue} 张，首响达标率 {fr_rate}%",
            severity=severity, confidence=1.0,
            summary=f"首响达标率 {fr_rate}%（{m.get('first_response_ok')}/{m.get('first_response_measured')}），"
                    f"已解决工单达标率 {res_rate}%，未解决且超过等级时限 {overdue} 张。{detail}",
            impact="VIP 客户长时间未闭环会直接触发流失与投诉升级；高峰期排队还会拖累整体满意度。",
            recommendation="按等级重排工单：黑金/白金 2 小时内认领；补充夜班排班；对超时工单逐单说明并给出明确时间点。",
            rule_id="SLA-01", evidence=ev,
            metrics={"key": "sla", "first_response_rate": fr_rate, "resolution_rate": res_rate,
                     "unresolved_overdue": overdue,
                     "vip_overdue": [x["ticket_id"] for x in vip_overdue]},
        )

    # ------------------------------------------------------------ 7. churn
    def _churn_risk(self, ctx) -> None:
        m = ctx.insights.get("tickets") or {}
        repeats = m.get("repeat_customers", {})
        targets: dict[str, dict] = {}
        for cid, info in repeats.items():
            if info["level"] not in {"黑金", "白金"}:
                continue
            if info["count"] >= 2 or (info["worst_satisfaction"] or 5) <= 2:
                targets[cid] = {**info, "reason": f"{info['count']} 张工单，最低满意度 {info['worst_satisfaction']}"}
        # high-value customers with a single but very bad ticket
        for t in ctx.tickets:
            if t.level in {"黑金", "白金"} and (t.satisfaction or 5) <= 2 and t.status != "已解决":
                targets.setdefault(t.customer_id, {
                    "customer_name": t.customer_name, "level": t.level, "count": 1,
                    "ticket_ids": [t.ticket_id], "worst_satisfaction": t.satisfaction,
                    "reason": "高价值客户未解决且满意度≤2",
                })
        if not targets:
            return
        legal_names = {m.speaker for m in ctx.messages if m.role == "customer"
                       and any(w in m.text for w in LEGAL_WORDS)}
        severity = "critical" if any(
            info["level"] == "黑金" and (
                info.get("worst_satisfaction") == 1 or info.get("customer_name") in legal_names
            ) for info in targets.values()
        ) else "high"
        ticket_ids = [tid for info in targets.values() for tid in info["ticket_ids"]][:6]
        by_id = {t.ticket_id: t for t in ctx.tickets}
        ev = [self._ticket_ev(ctx, by_id[tid]) for tid in ticket_ids if tid in by_id]
        names = "、".join(info["customer_name"] for info in targets.values())
        self._add(
            ctx, category="churn_risk",
            title=f"高价值客户流失信号（{len(targets)} 位，含黑金/白金）",
            severity=severity, confidence=0.86,
            summary=f"{names} 出现重复投诉、低满意度或未闭环；其中 {len(targets)} 位为客户等级黑金/白金。",
            impact="高价值客户流失的获客替代成本显著高于服务成本，且负面口碑会外溢到社群。",
            recommendation="客服主管 24 小时内一对一回访；给出可执行的解决时间点；补偿方案先审批后承诺；记录客户情绪与接受度。",
            rule_id="CHURN-01", evidence=ev,
            metrics={"key": "churn", "customers": [
                {"customer_id": cid, **info} for cid, info in targets.items()
            ]},
            needs_human_review=True,
        )

    # ------------------------------------------------------------ 8. refund delay
    def _refund_delay(self, ctx) -> None:
        refunds = [
            t for t in ctx.tickets
            if "退款" in t.category or "退款" in t.description or "价保" in t.description
        ]
        open_refunds = [t for t in refunds if t.status != "已解决"]
        if len(open_refunds) < 3:
            return
        ages = []
        for t in open_refunds:
            if t.created_at and ctx.as_of:
                ages.append(((ctx.as_of - t.created_at).total_seconds() / 3600, t))
        max_age, worst = max(ages, default=(0, None))
        vip = [t for t in open_refunds if t.level in {"黑金", "白金"}]
        severity = "high" if vip or max_age > 96 else "medium"
        ev = [self._ticket_ev(ctx, t) for t in sorted(open_refunds, key=lambda x: (
            (ctx.as_of - x.created_at).total_seconds() if x.created_at and ctx.as_of else 0
        ), reverse=True)[:5]]
        self._add(
            ctx, category="refund_delay",
            title=f"退款链路积压：{len(open_refunds)} 张未闭环，最长 {round(max_age / 24, 1)} 天",
            severity=severity, confidence=0.97,
            summary=f"样本内退款/价保相关工单 {len(refunds)} 张，其中 {len(open_refunds)} 张未解决；"
                    f"{len(vip)} 张来自黑金/白金客户，最长等待 {round(max_age, 1)} 小时。",
            impact="退款是投诉升级的高频触发点；拖延会叠加时效违规、平台介入和资金争议。",
            recommendation="按「已超 72 小时 / VIP / 有升级表述」三优先级清理；财务确认到账节点；统一对外给明确时间点而非「加急」。",
            rule_id="REFUND-01", evidence=ev,
            policy_basis=self._policy_basis(ctx, "退款 到账 时效 7个工作日",
                                            must_any=["退款", "到账", "72"]),
            metrics={"key": "refund", "open_count": len(open_refunds), "vip_count": len(vip),
                     "max_age_hours": round(max_age, 1),
                     "ticket_ids": [t.ticket_id for t in open_refunds]},
        )

    # ------------------------------------------------------------ 9. sentiment
    def _sentiment_spike(self, ctx) -> None:
        conv = ctx.insights.get("conversations") or {}
        if not conv:
            return
        rate = conv.get("negative_rate", 0)
        count = conv.get("negative_messages", 0)
        if count < 5 or rate < 40:
            return
        severity = "high" if rate >= 70 else "medium"
        negative_msgs = [m for m in ctx.messages if m.role == "customer"
                         and any(w in m.text for w in NEGATIVE_WORDS)]
        ev = [self._message_ev(ctx, m) for m in negative_msgs[:3]]
        self._add(
            ctx, category="sentiment_spike",
            title=f"社群负面情绪集中（负面率 {rate}%，{count} 条）",
            severity=severity, confidence=0.88,
            summary=f"客户消息 {conv.get('customer_messages')} 条，其中 {count} 条命中负面词，负面率 {rate}%；"
                    f"话题集中在退款、过敏与物流。",
            impact="负面情绪在私域群内传播速度快，会带动观望客户退单并形成截图外溢。",
            recommendation="运营与客服联合发布一次统一说明；对高频问题准备标准答复；识别意见领袖客户并一对一沟通。",
            rule_id="SENT-01", evidence=ev,
            metrics={"key": "sentiment", "negative_rate": rate, "negative_messages": count},
        )

    # ------------------------------------------------------------ 10. promotion gap
    def _promotion_gap(self, ctx) -> None:
        gaps = []
        for t in ctx.tickets:
            text = t.description
            if not any(k in text for k in ("赠品", "优惠券", "价保", "满赠", "积分", "直播间")):
                continue
            if any(k in text for k in ("没发", "未发", "少", "失败", "没到账", "被拒", "只发了")):
                gaps.append(t)
        if len(gaps) < 3:
            return
        severity = "high" if any(t.level in {"黑金", "白金"} for t in gaps) else "medium"
        ev = [self._ticket_ev(ctx, t) for t in gaps[:5]]
        self._add(
            ctx, category="promotion_gap",
            title=f"活动履约缺口：{len(gaps)} 张工单涉及赠品/券/价保未兑现",
            severity=severity, confidence=0.9,
            summary="客户反馈直播间赠品、优惠券叠加、满赠与价保承诺未按规则兑现；"
                    f"涉及 {len(gaps)} 张工单、{len({t.customer_id for t in gaps})} 位客户。",
            impact="活动规则不一致会被认定为虚假宣传，带来平台处罚与批量补发成本。",
            recommendation="复核活动页面与直播间口播；按订单逐笔补发；对超时未兑现客户主动通知；建立活动上线前规则联签。",
            rule_id="PROMO-01", evidence=ev,
            metrics={"key": "promotion", "gap_count": len(gaps),
                     "ticket_ids": [t.ticket_id for t in gaps]},
        )

    # ------------------------------------------------------------ 11. capacity
    def _service_capacity(self, ctx) -> None:
        docs = ctx.insights.get("documents") or {}
        signals = [s for s in docs.get("signals", []) if s["type"] == "capacity"]
        m = ctx.insights.get("tickets") or {}
        if not signals or not m:
            return
        if m.get("unresolved_overdue", 0) < 2 and m.get("first_response_rate", 100) >= 90:
            return
        ev = [Evidence(s["file"], s["line"], s["quote"], "quote", "内部文档") for s in signals[:3]]
        overdue = m.get("overdue_tickets", [])
        by_id = {t.ticket_id: t for t in ctx.tickets}
        ev += [self._ticket_ev(ctx, by_id[x["ticket_id"]]) for x in overdue[:2] if x["ticket_id"] in by_id]
        self._add(
            ctx, category="service_capacity",
            title="服务产能不足导致积压（夜班在岗不足 + 排队）",
            severity="medium", confidence=0.83,
            summary=f"内部文档出现 {len(signals)} 条产能告警；同期未解决超时 {m.get('unresolved_overdue', 0)} 张，"
                    f"首响达标率 {m.get('first_response_rate', 0)}%。",
            impact="产能缺口会让时效风险持续存在，并放大质量客诉的处置延迟。",
            recommendation="补足夜班编制；高峰期启用二线支援；将质检抽检率恢复到可解释水平；建立排队超阈值告警。",
            rule_id="CAP-01", evidence=ev,
            metrics={"key": "capacity", "signal_count": len(signals),
                     "unresolved_overdue": m.get("unresolved_overdue", 0)},
        )
