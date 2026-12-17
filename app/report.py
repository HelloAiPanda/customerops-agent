"""Deterministic report renderer.

The narrative is template-generated from structured metrics and verified
risks. We deliberately do not ask an LLM to write the final report: every
number and every claim in it can be traced back to a record or a quote.
"""
from __future__ import annotations

import csv
import io
import json

from .config import (
    DEFAULT_SLA, RISK_LABELS, SEVERITY_LABELS, SLA_MINUTES,
)
from .textutil import clip, escape_md_cell, fmt_dt, md_link_label


def _sev(risk) -> str:
    return SEVERITY_LABELS.get(risk.severity, risk.severity)


def _ev_ref(ev) -> str:
    if ev.kind == "record":
        return f"`{ev.file}:{ev.line}`（工单记录）"
    return f"`{ev.file}:{ev.line}`"


def _metric_table(ctx) -> list[str]:
    m = ctx.metrics
    t = ctx.insights.get("tickets") or {}
    rows = [
        ("接入文件", f"{len([s for s in ctx.sources if s.status == 'ok'])} 个成功 / {len(ctx.sources)} 个"),
        ("工单量", str(m.get("ticket_total", 0))),
        ("会话消息", str(m.get("message_total", 0))),
        ("首响达标率", f"{t.get('first_response_rate', 0)}%（{t.get('first_response_ok', 0)}/{t.get('first_response_measured', 0)}）"),
        ("解决达标率", f"{t.get('resolution_rate', 0)}%（{t.get('resolution_ok', 0)}/{t.get('resolved_measured', 0)}）"),
        ("未解决超时", f"{t.get('unresolved_overdue', 0)} 张"),
        ("平均满意度", f"{t.get('avg_satisfaction', 0)} / 5"),
        ("低满意度", f"{t.get('low_satisfaction', 0)} 张"),
        ("对话负面率", f"{m.get('conversation_negative_rate', 0)}%"),
        ("风险数量", f"{m.get('risk_total', len(ctx.risks))}（严重 {m.get('risk_critical', 0)} / 高 {m.get('risk_high', 0)} / 中 {m.get('risk_medium', 0)}）"),
        ("待办数量", f"{m.get('todo_total', len(ctx.todos))}（P0 {m.get('todo_p0', 0)}）"),
        ("引用覆盖率", f"{round((ctx.verification.get('citation_coverage') or 0) * 100, 1)}%"),
    ]
    out = ["| 指标 | 结果 |", "|---|---|"]
    out += [f"| {escape_md_cell(k)} | {escape_md_cell(v)} |" for k, v in rows]
    return out


def render_markdown(ctx) -> str:
    m = ctx.metrics
    counts = ctx.risk_counts()
    t = ctx.insights.get("tickets") or {}
    conv = ctx.insights.get("conversations") or {}
    docs = ctx.insights.get("documents") or {}
    lines: list[str] = []
    lines.append("# 客服业务风险分析报告")
    lines.append("")
    lines.append(
        f"> 运行 ID：`{ctx.run_id}` ｜ 数据基准：{fmt_dt(ctx.as_of) or '无时间字段'} ｜ "
        f"模式：{'LLM 增强 + 规则校验' if ctx.mode == 'llm' else '规则引擎（零依赖）'} ｜ "
        f"引用覆盖率：{round((ctx.verification.get('citation_coverage') or 0) * 100, 1)}%"
    )
    lines.append(">")
    lines.append("> 本报告由 AI 辅助生成。所有风险均附原始来源；标注「需人工复核」的结论不得直接对外执行。")
    lines.append("")

    # ---------------------------------------------------------------- summary
    lines.append("## 一、结论摘要")
    lines.append("")
    lines.append(
        f"- 本次共接入 **{len([s for s in ctx.sources if s.status == 'ok'])}** 份有效资料，"
        f"覆盖 **{m.get('ticket_total', 0)}** 张工单、**{m.get('message_total', 0)}** 条会话消息、"
        f"**{len(ctx.policy_clauses)}** 条政策条款。"
    )
    lines.append(
        f"- 共识别 **{len(ctx.risks)}** 项风险：严重 **{counts.get('critical', 0)}**、高 **{counts.get('high', 0)}**、"
        f"中 **{counts.get('medium', 0)}**；生成 **{len(ctx.todos)}** 项待办，其中 P0 **{m.get('todo_p0', 0)}** 项。"
    )
    top = ctx.risks[:3]
    if top:
        lines.append("- 优先处理：")
        for r in top:
            lines.append(f"  - **[{_sev(r)}] {r.title}**（{r.id}）— {clip(r.summary, 150)}")
    else:
        lines.append("- 未发现达到规则阈值的业务风险；仍建议抽查低置信度样本。")
    if t:
        lines.append(
            f"- 服务面：首响达标率 **{t.get('first_response_rate', 0)}%**，解决达标率 **{t.get('resolution_rate', 0)}%**，"
            f"未解决超时 **{t.get('unresolved_overdue', 0)}** 张，平均满意度 **{t.get('avg_satisfaction', 0)}**。"
        )
    if conv:
        lines.append(
            f"- 舆情面：客户消息 **{conv.get('customer_messages', 0)}** 条，负面率 **{conv.get('negative_rate', 0)}%**，"
            f"监管关键词出现 **{conv.get('legal_mentions', 0)}** 次。"
        )
    if docs:
        lines.append(
            f"- 流程面：内部文档出现流程违规信号 **{docs.get('by_type', {}).get('concealment', 0)}** 条，"
            f"产能告警 **{docs.get('by_type', {}).get('capacity', 0)}** 条。"
        )
    lines.append("")

    # ---------------------------------------------------------------- overview
    lines.append("## 二、业务概览")
    lines.append("")
    lines.extend(_metric_table(ctx))
    lines.append("")
    if t:
        lines.append("**按客户等级**：" + "，".join(f"{k} {v} 张" for k, v in t.get("by_level", {}).items()))
        lines.append("")
        lines.append("**按问题类型**：" + "，".join(f"{k} {v} 张" for k, v in t.get("by_category", {}).items()))
        lines.append("")

    # ---------------------------------------------------------------- risks
    lines.append("## 三、风险清单")
    lines.append("")
    if not ctx.risks:
        lines.append("未发现风险。")
        lines.append("")
    for r in ctx.risks:
        lines.append(f"### {r.id} [{_sev(r)}] {r.title}")
        lines.append("")
        lines.append(
            f"- 类别：{RISK_LABELS.get(r.category, r.category)} ｜ 风险分：{r.score}/99 ｜ "
            f"置信度：{r.confidence} ｜ 规则：`{r.rule_id}` ｜ "
            f"人工复核：{'是' if r.needs_human_review else '否'}"
        )
        lines.append(f"- 事实：{r.summary}")
        lines.append(f"- 影响：{r.impact}")
        lines.append("- 证据：")
        for ev in r.evidence:
            label = f"（{ev.label}）" if ev.label else ""
            lines.append(f"  - {_ev_ref(ev)}{label}：{clip(ev.quote, 180)}")
        if r.policy_basis:
            lines.append("- 政策/制度依据：")
            for ev in r.policy_basis:
                lines.append(f"  - `{ev.file}:{ev.line}`：{clip(ev.quote, 180)}")
        lines.append(f"- 建议：{r.recommendation}")
        lines.append("")

    # ---------------------------------------------------------------- todos
    lines.append("## 四、待办清单")
    lines.append("")
    if ctx.todos:
        lines.append("| 编号 | 优先级 | 事项 | 责任人 | 截止 | 关联风险 |")
        lines.append("|---|---|---|---|---|---|")
        for todo in ctx.todos:
            lines.append(
                f"| {todo.id} | {todo.priority} | {escape_md_cell(todo.title)} | "
                f"{escape_md_cell(todo.owner)} | {todo.due_at} | {', '.join(todo.risk_ids) or '—'} |"
            )
        lines.append("")
        for todo in ctx.todos:
            lines.append(f"**{todo.id} · {todo.title}**")
            lines.append("")
            lines.append("- 步骤：" + "；".join(todo.steps))
            lines.append("- 验收：" + "；".join(todo.acceptance))
            if todo.human_required:
                lines.append("- 人工复核：必须")
            lines.append("")
    else:
        lines.append("无待办。")
        lines.append("")

    # ---------------------------------------------------------------- data quality
    lines.append("## 五、数据质量与局限")
    lines.append("")
    bad = [i for i in ctx.data_issues if i["level"] in {"error", "warn"}]
    if ctx.data_issues:
        lines.append("| 文件 | 行 | 级别 | 问题 | 说明 |")
        lines.append("|---|---|---|---|---|")
        for i in ctx.data_issues:
            lines.append(
                f"| {escape_md_cell(i['file'])} | {i['line'] or '—'} | {i['level']} | "
                f"{escape_md_cell(i['message'])} | {escape_md_cell(i.get('detail', ''))} |"
            )
        lines.append("")
    else:
        lines.append("- 资料结构完整，未发现解析问题。")
        lines.append("")
    lines.append(f"- 有效文件 {len([s for s in ctx.sources if s.status == 'ok'])} / {len(ctx.sources)}；"
                 f"失败 {len([s for s in ctx.sources if s.status == 'error'])} 个。")
    if not ctx.policy_clauses:
        lines.append("- **未提供政策/制度文档**：承诺类结论只能按通用规则提示，不能判定是否越权。")
    if ctx.llm_audit:
        audit = ctx.llm_audit
        lines.append(f"- LLM 抽取：启用 {audit.get('enabled')}；候选 {audit.get('candidates', 0)} 条，"
                     f"通过逐字校验 {audit.get('accepted', 0)} 条，驳回 {audit.get('rejected', 0)} 条。")
        if audit.get("fallback"):
            lines.append(f"- LLM 降级原因：{audit['fallback']}")
    if ctx.degraded:
        lines.append("- **本次运行存在工具降级**：部分能力未返回结果，详见运行轨迹。")
    lines.append("")

    # ---------------------------------------------------------------- human review
    lines.append("## 六、人工复核清单")
    lines.append("")
    review = [r for r in ctx.risks if r.needs_human_review or r.severity in {"critical", "high"}]
    if review:
        for r in review:
            lines.append(f"- [ ] {r.id} {r.title}：{r.recommendation}")
    else:
        lines.append("- 无强制人工复核项。")
    if ctx.verification.get("rejected"):
        lines.append("- 自动校验驳回记录：")
        for x in ctx.verification["rejected"][:5]:
            lines.append(f"  - {x.get('risk', '')} `{x.get('file', '')}:{x.get('line', '')}`：{x.get('reason', '')}")
    lines.append("")

    # ---------------------------------------------------------------- method
    lines.append("## 七、分析口径")
    lines.append("")
    lines.append("- 首响/解决 SLA：" + "；".join(
        f"{level} 首响≤{v['first_response']} 分钟、解决≤{v['resolve_hours']} 小时"
        for level, v in SLA_MINUTES.items()
    ) + f"（未识别等级按 {DEFAULT_SLA['first_response']} 分钟 / {DEFAULT_SLA['resolve_hours']} 小时）。")
    lines.append("- 风险规则：产品安全（同商品/批次症状聚类≥3）、监管舆情（关键词+未闭环）、隐私（手机号/身份证/地址）、"
                 "越权承诺（承诺与政策条款冲突）、流程违规（内部隐瞒/延迟上报）、时效（SLA 计算）、"
                 "高价值流失（黑金/白金+低满意度/重复）、退款积压、负面情绪、活动履约、服务产能。")
    lines.append("- 事实与数字均由 Python 从结构化记录计算；文本引用必须逐字出现在原文。")
    lines.append("- 报告结论只使用通过校验的证据；无证据的风险在生成前被剔除。")
    lines.append("")

    # ---------------------------------------------------------------- appendix
    lines.append("## 八、附录")
    lines.append("")
    lines.append("**资料清单**")
    lines.append("")
    lines.append("| 文件 | 类型 | 格式 | 编码 | 行/记录 | 状态 |")
    lines.append("|---|---|---|---|---|---|")
    for s in ctx.sources:
        lines.append(
            f"| {escape_md_cell(s.name)} | {s.kind} | {s.fmt} | {s.encoding or '—'} | "
            f"{s.line_count or len(s.rows)} | {s.status}{(' · ' + escape_md_cell(s.error)) if s.error else ''} |"
        )
    lines.append("")
    lines.append("**Agent 执行计划**")
    lines.append("")
    for i, step in enumerate(ctx.plan, start=1):
        lines.append(f"{i}. `{step['skill']}` — {step['reason']}")
    lines.append("")
    lines.append(f"---")
    lines.append(f"生成时间：{fmt_dt(ctx.finished_at) or fmt_dt(__import__('datetime').datetime.now())} ｜ "
                 f"运行模式：{ctx.mode} ｜ 报告校验：引用覆盖率 "
                 f"{round((ctx.verification.get('citation_coverage') or 0) * 100, 1)}%，"
                 f"驳回 {ctx.verification.get('rejected_count', 0)} 条。")
    return "\n".join(lines)


def render_todos_csv(ctx) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["待办编号", "优先级", "事项", "责任人", "截止时间", "关联风险", "步骤", "验收标准", "人工复核"])
    for t in ctx.todos:
        writer.writerow([
            t.id, t.priority, t.title, t.owner, t.due_at, "、".join(t.risk_ids),
            "；".join(t.steps), "；".join(t.acceptance), "是" if t.human_required else "否",
        ])
    return "\ufeff" + buf.getvalue()


def render_json(ctx) -> str:
    return json.dumps(ctx.to_payload(), ensure_ascii=False, indent=2)
