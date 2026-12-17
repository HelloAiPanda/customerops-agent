"""Skill 9: turn risks into an owner / deadline / acceptance-criteria todo list."""
from __future__ import annotations

from datetime import timedelta

from ..models import SkillResult, Todo
from ..textutil import fmt_dt
from .base import Skill, SkillError

_PLAYBOOK = {
    "product_safety": [
        ("暂停涉事批次销售并取样送检", "品质部", 4,
         ["冻结批次库存与在途订单", "取样送第三方实验室", "出具初步结论前不恢复销售"],
         ["批次冻结截图", "送检单号", "4 小时内完成"]),
        ("统一过敏客诉口径并回访受影响客户", "客服主管", 24,
         ["停用+登记+协助就医", "逐单确认退货/退款", "不承诺现金补偿"],
         ["受影响客户 100% 触达", "统一话术已下发", "回访记录归档"]),
    ],
    "legal_escalation": [
        ("升级监管/舆情投诉并保全证据", "客服主管 + 法务", 2,
         ["主管回电并记录诉求", "导出完整会话与订单证据", "确定唯一对外发言人"],
         ["2 小时内完成回电", "证据包归档", "法务知会记录"]),
    ],
    "privacy_leak": [
        ("撤回个人信息并启动隐私事件流程", "信息安全 + 法务", 4,
         ["删除/撤回群内消息并截图", "排查导出与群权限", "评估是否通知受影响客户"],
         ["消息已撤回", "事件单已建立", "影响范围说明"]),
    ],
    "process_violation": [
        ("撤销隐瞒指令并启动独立复核", "合规负责人", 4,
         ["收回口头指令并留痕", "核对批次与已售订单", "确认监管上报义务"],
         ["复核报告签字", "上报记录", "责任人访谈记录"]),
    ],
    "unauthorized_commitment": [
        ("质检复核承诺并纠正执行口径", "质检专员", 24,
         ["调取相关会话", "核对审批记录", "未审批承诺不得执行并书面告知客户"],
         ["复核结论", "坐席培训签到", "客户告知记录"]),
    ],
    "sla_breach": [
        ("超时工单逐单清零", "客服主管", 24,
         ["按等级重排优先级", "每单给出明确完成时间", "超 48 小时工单升级"],
         ["未解决超时工单为 0", "首响达标率≥90%", "逐单回访记录"]),
    ],
    "churn_risk": [
        ("高价值客户一对一回访", "客户成功", 24,
         ["主管亲自回访", "给出可执行时间点", "补偿方案先审批后承诺"],
         ["客户接受方案或明确后续", "回访记录归档", "二次投诉为 0"]),
    ],
    "refund_delay": [
        ("退款积压专项清理", "售后主管 + 财务", 48,
         ["按超时/VIP/升级风险排序", "核对支付渠道到账", "对外给明确时间点"],
         ["积压退款清零", "到账凭证", "客诉二次升级为 0"]),
    ],
    "sentiment_spike": [
        ("社群统一说明并建立舆情监测", "私域运营", 24,
         ["发布统一说明", "高频问题标准答复", "识别意见领袖一对一沟通"],
         ["群内说明已发布", "负面话题回落", "监测日报"]),
    ],
    "promotion_gap": [
        ("活动履约核对与补发", "电商运营", 48,
         ["核对活动页与直播口播", "按订单补发", "主动通知受影响客户"],
         ["补发完成率 100%", "规则差异说明", "平台投诉为 0"]),
    ],
    "service_capacity": [
        ("补充夜班排班与峰值预案", "客服负责人", 72,
         ["补足夜班编制", "启用二线支援", "排队超阈值告警"],
         ["夜班在岗达标", "排队时长下降", "排班表生效"]),
    ],
}
_PRIORITY = {"critical": "P0", "high": "P1", "medium": "P2", "low": "P3"}
_HOURS = {"critical": 2, "high": 24, "medium": 72, "low": 168}


class ActionPlanSkill(Skill):
    name = "action_plan"
    title = "待办生成"
    description = "按风险类别匹配处置预案，生成责任人、截止时间、执行步骤与验收标准；高危项强制人工复核。"
    timeout = 5
    input_schema = {"type": "object", "properties": {"risks": {"type": "array"}}}
    output_schema = {
        "type": "object",
        "properties": {
            "todo_total": {"type": "integer"},
            "p0": {"type": "integer"},
            "human_review": {"type": "integer"},
        },
    }

    def run(self, ctx) -> SkillResult:
        if not ctx.risks and not ctx.data_issues:
            raise SkillError("没有风险或数据问题，无需生成待办")
        base = max(ctx.as_of or __import__("datetime").datetime.now(), __import__("datetime").datetime.now())
        todos: list[Todo] = []
        for risk in ctx.risks:
            playbooks = _PLAYBOOK.get(risk.category, [])
            for idx, (title, owner, hours, steps, acceptance) in enumerate(playbooks):
                # critical gets the full playbook; others get the first action only
                if idx > 0 and risk.severity not in {"critical", "high"}:
                    continue
                due = base + timedelta(hours=hours)
                todos.append(Todo(
                    id="", title=title, owner=owner, priority=_PRIORITY.get(risk.severity, "P2"),
                    due_at=fmt_dt(due), risk_ids=[risk.id], steps=steps, acceptance=acceptance,
                    human_required=risk.severity in {"critical", "high"} or risk.needs_human_review,
                ))
        # data quality is a first-class action, not an afterthought
        bad = [i for i in ctx.data_issues if i["level"] in {"error", "warn"}]
        if bad:
            due = base + timedelta(hours=48)
            todos.append(Todo(
                id="", title=f"修复资料接入与导出问题（{len(bad)} 项）", owner="数据工程",
                priority="P1", due_at=fmt_dt(due), risk_ids=[],
                steps=["修复导出任务字段与类型", "补齐缺失工单数据", "将坏行加入自动校验"],
                acceptance=["重新导出无坏行", "字段完整率≥99%", "质检抽检通过"],
                human_required=False,
            ))
        if ctx.data_issues and ctx.verification.get("citation_coverage", 1) < 1:
            due = base + timedelta(hours=24)
            todos.append(Todo(
                id="", title="人工复核未通过自动校验的引用", owner="质检专员",
                priority="P1", due_at=fmt_dt(due), risk_ids=[],
                steps=["打开校验明细", "逐条核对原文", "确认删除或补充来源"],
                acceptance=["复核记录归档", "报告引用覆盖率 100%"],
                human_required=True,
            ))
        todos.sort(key=lambda t: (t.priority, t.due_at))
        for i, todo in enumerate(todos, start=1):
            todo.id = f"T-{i:03d}"
        ctx.todos = todos
        p0 = sum(1 for t in todos if t.priority == "P0")
        human = sum(1 for t in todos if t.human_required)
        ctx.metrics.update({"todo_total": len(todos), "todo_p0": p0, "human_review": human})
        return self.ok(
            f"生成待办 {len(todos)} 项：P0 {p0} 项，需人工复核 {human} 项",
            todo_total=len(todos), p0=p0, human_review=human,
            todos=[t.to_dict() for t in todos],
        )
