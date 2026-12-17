"""Skill 2: turn ticket rows into computable service metrics.

All numbers in the final report originate here, not from the LLM.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime

from ..config import DEFAULT_SLA, NEGATIVE_WORDS, QUALITY_WORDS, SLA_MINUTES, SYMPTOM_WORDS
from ..models import SkillResult, Ticket
from ..textutil import clip, fmt_dt, pct, to_float, to_int
from .base import Skill, SkillError

_ALIASES = {
    "ticket_id": ["工单号", "工单编号", "工单ID", "工单id", "ticket_id", "id"],
    "created_at": ["创建时间", "创建日期", "提交时间", "时间", "created_at"],
    "channel": ["渠道", "来源", "渠道来源"],
    "level": ["客户等级", "会员等级", "等级", "客户级别"],
    "customer_id": ["客户ID", "客户id", "客户编号", "用户ID", "会员ID", "客户"],
    "customer_name": ["客户昵称", "客户名称", "昵称", "客户姓名"],
    "category": ["问题类型", "问题分类", "分类", "类型"],
    "description": ["问题描述", "描述", "内容", "诉求", "问题"],
    "status": ["处理状态", "状态", "工单状态"],
    "first_response_min": ["首次响应分钟", "首响(分钟)", "首响", "首次响应时长"],
    "resolve_hours": ["解决时长小时", "解决时长(小时)", "解决时长", "处理时长"],
    "satisfaction": ["满意度", "评分", "满意度评分"],
    "agent": ["处理坐席", "坐席", "客服", "处理人"],
}

_PRODUCTS = [
    ("云杉修护面霜", ["云杉修护面霜", "云杉面霜", "面霜"]),
    ("山茶花精华油", ["山茶花精华油", "精华油"]),
    ("氨基酸洁面乳", ["氨基酸洁面", "洁面乳", "洁面"]),
    ("雪松身体乳", ["雪松身体乳", "身体乳"]),
    ("双12礼盒", ["礼盒", "套装"]),
]
_LEVEL_MAP = {
    "黑金": "黑金", "黑金会员": "黑金", "钻石": "黑金", "钻石会员": "黑金",
    "白金": "白金", "白金会员": "白金", "金卡": "白金", "VIP": "白金", "vip": "白金",
    "普通": "普通", "普通会员": "普通", "银卡": "普通", "注册会员": "普通",
}
_STATUS_MAP = {
    "已解决": "已解决", "已完成": "已解决", "完成": "已解决", "关闭": "已解决",
    "处理中": "处理中", "跟进中": "处理中", "待处理": "未解决", "未解决": "未解决",
    "待跟进": "未解决", "超时": "未解决",
}
_BATCH_RE = re.compile(r"(?:批次|批号)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9-]{5,})|(?<!\d)(20\d{6})(?!\d)")


def pick(row: dict, field: str) -> str:
    for alias in _ALIASES[field]:
        if alias in row and str(row[alias]).strip() != "":
            return str(row[alias]).strip()
    return ""


def detect_product(text: str) -> str:
    for name, keys in _PRODUCTS:
        if any(k in text for k in keys):
            return name
    return "未识别商品"


def detect_batch(text: str) -> str:
    m = _BATCH_RE.search(text)
    if not m:
        return ""
    return m.group(1) or m.group(2) or ""


def has_symptom(text: str) -> bool:
    return any(w in text for w in SYMPTOM_WORDS)


def has_quality(text: str) -> bool:
    return any(w in text for w in QUALITY_WORDS)


class TicketInsightSkill(Skill):
    name = "ticket_insight"
    title = "工单指标"
    description = "标准化工单字段，计算首响/解决达标率、未解决超时、满意度、重复客户与商品批次聚类。"
    timeout = 8
    input_schema = {"type": "object", "required": ["sources"], "properties": {"sources": {"type": "array"}}}
    output_schema = {
        "type": "object",
        "properties": {
            "ticket_total": {"type": "integer"},
            "first_response_rate": {"type": "number"},
            "resolution_rate": {"type": "number"},
            "unresolved_overdue": {"type": "integer"},
            "clusters": {"type": "array"},
        },
    }

    def run(self, ctx) -> SkillResult:
        ticket_sources = [s for s in ctx.sources if s.kind == "tickets" and s.status == "ok"]
        if not ticket_sources:
            raise SkillError("没有可分析的工单表")
        tickets: list[Ticket] = []
        seen: dict[str, str] = {}
        for src in ticket_sources:
            for row in src.rows:
                t = self._to_ticket(row, src, ctx)
                if t is None:
                    continue
                if t.ticket_id in seen:
                    ctx.add_issue(src.name, t.line, "warn", f"工单号 {t.ticket_id} 重复，重复行已跳过",
                                  f"首次出现在 {seen[t.ticket_id]}")
                    continue
                seen[t.ticket_id] = src.name
                tickets.append(t)

        if not tickets:
            raise SkillError("工单表中没有可用数据行")

        ctx.tickets = tickets
        as_of = ctx.compute_as_of() or datetime.now()
        ctx.as_of = as_of
        metrics = self._metrics(tickets, as_of)
        ctx.insights["tickets"] = metrics
        ctx.metrics.update({k: metrics[k] for k in (
            "ticket_total", "ticket_resolved", "ticket_unresolved", "first_response_rate",
            "resolution_rate", "unresolved_overdue", "avg_satisfaction",
            "low_satisfaction", "negative_ticket_rate",
        ) if k in metrics})
        return self.ok(
            f"工单 {len(tickets)} 张：首响达标 {metrics['first_response_rate']}%，"
            f"解决达标 {metrics['resolution_rate']}%，未解决超时 {metrics['unresolved_overdue']} 张",
            **metrics,
        )

    # ------------------------------------------------------------ row mapping
    def _to_ticket(self, row: dict, src, ctx) -> Ticket | None:
        line = int(row.get("__line__", 0) or 0)
        desc = pick(row, "description")
        if not desc:
            ctx.add_issue(src.name, line, "warn", "缺少问题描述，该行未纳入分析", "")
            return None
        ticket_id = pick(row, "ticket_id") or f"{src.id}-L{line}"
        created = None
        created_raw = pick(row, "created_at")
        if created_raw:
            from ..textutil import parse_dt
            created = parse_dt(created_raw)
            if created is None:
                ctx.add_issue(src.name, line, "warn", f"创建时间无法解析：{created_raw}", "该工单不计入时效统计")
        else:
            ctx.add_issue(src.name, line, "warn", "缺少创建时间", "该工单不计入时效统计")

        level_raw = pick(row, "level")
        level = _LEVEL_MAP.get(level_raw, "普通")
        if level_raw and level_raw not in _LEVEL_MAP:
            ctx.add_issue(src.name, line, "info", f"未知客户等级「{level_raw}」，按普通处理", "")
        status_raw = pick(row, "status")
        status = _STATUS_MAP.get(status_raw, status_raw or "未解决")

        fr = to_int(pick(row, "first_response_min"))
        rh = to_float(pick(row, "resolve_hours"))
        sat = to_int(pick(row, "satisfaction"))
        if pick(row, "first_response_min") and fr is None:
            ctx.add_issue(src.name, line, "warn", "首次响应分钟不是数字", pick(row, "first_response_min"))
        if pick(row, "resolve_hours") and rh is None:
            ctx.add_issue(src.name, line, "warn", "解决时长不是数字", pick(row, "resolve_hours"))

        return Ticket(
            ticket_id=ticket_id,
            created_at=created,
            channel=pick(row, "channel") or "未知渠道",
            level=level,
            customer_id=pick(row, "customer_id") or f"UNKNOWN-{ticket_id}",
            customer_name=pick(row, "customer_name") or "匿名客户",
            category=pick(row, "category") or "未分类",
            description=desc,
            status=status,
            first_response_min=fr,
            resolve_hours=rh,
            satisfaction=sat,
            agent=pick(row, "agent") or "未分配",
            source_id=src.id,
            line=line,
        )

    # ------------------------------------------------------------ metrics
    def _metrics(self, tickets: list[Ticket], as_of: datetime) -> dict:
        by_level = Counter(t.level for t in tickets)
        by_channel = Counter(t.channel for t in tickets)
        by_category = Counter(t.category for t in tickets)
        by_status = Counter(t.status for t in tickets)
        resolved = [t for t in tickets if t.status == "已解决" and t.resolve_hours is not None]
        measured_fr = [t for t in tickets if t.first_response_min is not None and t.created_at]
        fr_ok = []
        for t in measured_fr:
            limit = SLA_MINUTES.get(t.level, DEFAULT_SLA)["first_response"]
            if t.first_response_min <= limit:
                fr_ok.append(t)
        resolution_ok = []
        for t in resolved:
            limit = SLA_MINUTES.get(t.level, DEFAULT_SLA)["resolve_hours"]
            if (t.resolve_hours or 0) <= limit:
                resolution_ok.append(t)

        overdue = []
        for t in tickets:
            if t.status == "已解决" or not t.created_at:
                continue
            limit = SLA_MINUTES.get(t.level, DEFAULT_SLA)["resolve_hours"]
            age = (as_of - t.created_at).total_seconds() / 3600
            if age > limit:
                overdue.append((t, age))

        sats = [t.satisfaction for t in tickets if t.satisfaction is not None]
        low_sat = [t for t in tickets if t.satisfaction is not None and t.satisfaction <= 2]
        negatives = [t for t in tickets if any(w in t.description for w in NEGATIVE_WORDS)]

        by_customer: dict[str, list[Ticket]] = defaultdict(list)
        for t in tickets:
            by_customer[t.customer_id].append(t)
        repeats = {
            cid: {
                "customer_name": items[0].customer_name,
                "level": items[0].level,
                "count": len(items),
                "ticket_ids": [t.ticket_id for t in items],
                "worst_satisfaction": min(
                    [t.satisfaction for t in items if t.satisfaction is not None], default=None
                ),
            }
            for cid, items in by_customer.items() if len(items) >= 2
        }

        clusters: dict[tuple[str, str], list[Ticket]] = defaultdict(list)
        for t in tickets:
            if not (has_symptom(t.description) or has_quality(t.description)):
                continue
            # courier damage is a logistics issue, not a product-quality signal
            if any(k in t.description for k in ("快递", "外箱", "物流", "运输")) and not has_symptom(t.description):
                continue
            product = detect_product(t.description)
            batch = detect_batch(t.description) or "未标注"
            clusters[(product, batch)].append(t)
        cluster_payload = []
        for (product, batch), items in clusters.items():
            batches = Counter(detect_batch(t.description) for t in items if detect_batch(t.description))
            cluster_payload.append({
                "product": product,
                "ticket_count": len(items),
                "customer_count": len({t.customer_id for t in items}),
                "ticket_ids": [t.ticket_id for t in items],
                "customers": sorted({t.customer_name for t in items}),
                "batches": dict(batches),
                "batch": batch if batch != "未标注" else (batches.most_common(1)[0][0] if batches else "未标注"),
                "symptoms": sorted({w for t in items for w in SYMPTOM_WORDS if w in t.description}),
                "quality": sorted({w for t in items for w in QUALITY_WORDS if w in t.description}),
                "unresolved": sum(1 for t in items if t.status != "已解决"),
            })
        cluster_payload.sort(key=lambda x: x["ticket_count"], reverse=True)

        daily: dict[str, dict] = defaultdict(lambda: {"total": 0, "negative": 0})
        for t in tickets:
            if not t.created_at:
                continue
            day = t.created_at.strftime("%Y-%m-%d")
            daily[day]["total"] += 1
            if any(w in t.description for w in NEGATIVE_WORDS):
                daily[day]["negative"] += 1

        return {
            "ticket_total": len(tickets),
            "ticket_resolved": len([t for t in tickets if t.status == "已解决"]),
            "ticket_processing": len([t for t in tickets if t.status == "处理中"]),
            "ticket_unresolved": len([t for t in tickets if t.status == "未解决"]),
            "by_level": dict(by_level),
            "by_channel": dict(by_channel),
            "by_category": dict(by_category),
            "by_status": dict(by_status),
            "first_response_measured": len(measured_fr),
            "first_response_ok": len(fr_ok),
            "first_response_rate": pct(len(fr_ok), len(measured_fr)),
            "resolved_measured": len(resolved),
            "resolution_ok": len(resolution_ok),
            "resolution_rate": pct(len(resolution_ok), len(resolved)),
            "unresolved_overdue": len(overdue),
            "overdue_tickets": [
                {"ticket_id": t.ticket_id, "level": t.level, "age_hours": round(age, 1),
                 "ticket": t.ticket_id, "customer": t.customer_name}
                for t, age in sorted(overdue, key=lambda x: x[1], reverse=True)[:8]
            ],
            "avg_satisfaction": round(sum(sats) / len(sats), 2) if sats else 0.0,
            "low_satisfaction": len(low_sat),
            "negative_tickets": len(negatives),
            "negative_ticket_rate": pct(len(negatives), len(tickets)),
            "repeat_customers": repeats,
            "clusters": cluster_payload,
            "daily": dict(sorted(daily.items())),
            "as_of": fmt_dt(as_of),
        }
