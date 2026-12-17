"""Skill 4: internal documents & QC records -> process signals."""
from __future__ import annotations

import re

from ..models import SkillResult
from ..textutil import clip
from .base import Skill, SkillError

_CONCEAL = [
    "不要提", "不要对外", "别声张", "不上报", "暂未上报", "压下来", "压着", "先按普通",
    "等她删", "私下", "不要告诉", "控制舆情", "冷处理",
]
_CAPACITY = ["积压", "缺人", "在岗", "排队", "抽检率", "人手", "排班", "超时", "压单"]
_QUALITY = ["过敏反馈", "客诉上升", "不合格", "同一批次", "建议上报", "未升级"]


class DocumentInsightSkill(Skill):
    name = "document_insight"
    title = "内部文档洞察"
    description = "从周会纪要、交接记录、质检表中提取流程违规、产能缺口与质量异常信号。"
    timeout = 6
    input_schema = {"type": "object", "required": ["sources"], "properties": {"sources": {"type": "array"}}}
    output_schema = {"type": "object", "properties": {"signals": {"type": "array"}}}

    def run(self, ctx) -> SkillResult:
        sources = [s for s in ctx.sources if s.kind in {"notes", "doc", "qc"} and s.status == "ok"]
        if not sources:
            raise SkillError("没有内部文档或质检记录")
        signals: list[dict] = []
        for src in sources:
            if src.kind == "qc" and src.rows:
                for row in src.rows:
                    text = " ".join(str(v) for k, v in row.items() if k != "__line__" and v)
                    line = int(row.get("__line__", 0) or 0)
                    hits = [w for w in _QUALITY if w in text]
                    if hits:
                        signals.append({
                            "type": "quality_signal", "source_id": src.id, "file": src.name,
                            "line": line, "quote": text, "keywords": hits,
                        })
                continue
            for i, line in enumerate(src.lines, start=1):
                text = line.strip()
                if not text:
                    continue
                conceal = [w for w in _CONCEAL if w in text]
                capacity = [w for w in _CAPACITY if w in text]
                quality = [w for w in _QUALITY if w in text]
                if conceal:
                    signals.append({"type": "concealment", "source_id": src.id, "file": src.name,
                                    "line": i, "quote": text, "keywords": conceal})
                elif capacity:
                    signals.append({"type": "capacity", "source_id": src.id, "file": src.name,
                                    "line": i, "quote": text, "keywords": capacity})
                elif quality:
                    signals.append({"type": "quality_signal", "source_id": src.id, "file": src.name,
                                    "line": i, "quote": text, "keywords": quality})
        counts = {
            "concealment": sum(1 for s in signals if s["type"] == "concealment"),
            "capacity": sum(1 for s in signals if s["type"] == "capacity"),
            "quality_signal": sum(1 for s in signals if s["type"] == "quality_signal"),
        }
        # de-duplicate exact quotes (meeting minutes can repeat in handover notes)
        unique, seen = [], set()
        for s in signals:
            key = (s["source_id"], s["line"], s["quote"])
            if key in seen:
                continue
            seen.add(key)
            unique.append(s)
        ctx.insights["documents"] = {
            "signal_count": len(unique), "by_type": counts,
            "signals": [{**s, "quote": clip(s["quote"], 180)} for s in unique],
        }
        ctx.metrics["process_signals"] = len(unique)
        return self.ok(
            f"内部文档 {len(sources)} 份：流程违规信号 {counts['concealment']} 条，"
            f"产能信号 {counts['capacity']} 条，质量信号 {counts['quality_signal']} 条",
            signals=unique, counts=counts,
        )
