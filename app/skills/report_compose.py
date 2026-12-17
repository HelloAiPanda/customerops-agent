"""Skill 10: compose the final structured report."""
from __future__ import annotations

from ..models import SkillResult
from ..report import render_markdown, render_todos_csv
from .base import Skill, SkillError


class ReportComposeSkill(Skill):
    name = "report_compose"
    title = "报告生成"
    description = "把已校验的风险、指标与待办渲染为可下载的 Markdown/JSON/CSV，并标注人工复核边界。"
    timeout = 5
    input_schema = {"type": "object", "properties": {"risks": {"type": "array"}, "todos": {"type": "array"}}}
    output_schema = {
        "type": "object",
        "properties": {"report_chars": {"type": "integer"}, "sections": {"type": "integer"}},
    }

    def run(self, ctx) -> SkillResult:
        if not ctx.sources:
            raise SkillError("缺少解析结果，无法生成报告")
        markdown = render_markdown(ctx)
        ctx.report_markdown = markdown
        ctx.metrics["report_chars"] = len(markdown)
        ctx.metrics["citation_coverage"] = ctx.verification.get("citation_coverage", 0)
        ctx.metrics["report_sections"] = markdown.count("\n## ")
        return self.ok(
            f"报告已生成：{len(markdown)} 字符，{ctx.metrics['report_sections']} 个章节，"
            f"待办 {len(ctx.todos)} 项，引用覆盖率 "
            f"{round((ctx.verification.get('citation_coverage') or 0) * 100, 1)}%",
            report_chars=len(markdown), sections=ctx.metrics["report_sections"],
            todos_csv=render_todos_csv(ctx),
        )
