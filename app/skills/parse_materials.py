"""Skill 1: parse scattered materials into a normalized corpus."""
from __future__ import annotations

from ..config import MAX_FILES
from ..ingest import ingest_paths
from ..models import SkillResult
from .base import Skill, SkillError


class ParseMaterialsSkill(Skill):
    name = "parse_materials"
    title = "资料解析"
    description = "解析 CSV/TSV/TXT/MD/JSON/XLSX/DOCX，识别文件类型、编码与结构；坏文件降级为数据质量项。"
    timeout = 15
    input_schema = {
        "type": "object",
        "required": ["paths"],
        "properties": {"paths": {"type": "array", "items": {"type": "string"}}},
    }
    output_schema = {
        "type": "object",
        "properties": {
            "sources": {"type": "array"},
            "tickets": {"type": "integer"},
            "messages": {"type": "integer"},
            "issues": {"type": "integer"},
        },
    }

    def run(self, ctx) -> SkillResult:
        paths = list(ctx.paths)
        if not paths:
            raise SkillError("没有收到任何资料，请上传至少一个文件")
        if len(paths) > MAX_FILES:
            raise SkillError(f"文件数量 {len(paths)} 超过上限 {MAX_FILES}，请分批分析")
        sources, issues = ingest_paths(paths, ctx)
        ctx.sources = sources
        ctx.data_issues.extend(issues)
        for src in sources:
            if src.status != "ok":
                continue
            ctx.paragraphs.extend(src.paragraphs)
            if src.messages:
                ctx.messages.extend(src.messages)

        ok_sources = [s for s in sources if s.status == "ok"]
        if not ok_sources:
            detail = "；".join(f"{s.name}: {s.error}" for s in sources[:3]) or "无文件"
            raise SkillError(f"全部资料解析失败：{detail}")

        tickets = sum(len(s.rows) for s in ok_sources if s.kind == "tickets")
        messages = len(ctx.messages)
        failed = [s for s in sources if s.status == "error"]
        summary = (
            f"解析 {len(sources)} 个文件，成功 {len(ok_sources)} 个；"
            f"工单 {tickets} 行，对话 {messages} 条，数据问题 {len(issues)} 项"
        )
        return self.ok(
            summary,
            sources=[s.to_dict() for s in sources],
            tickets=tickets,
            messages=messages,
            issues=len(issues),
            failed=len(failed),
        )
