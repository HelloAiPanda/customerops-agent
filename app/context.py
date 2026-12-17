"""Shared execution context passed between skills."""
from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import RISK_LABELS, SEVERITY_ORDER
from .models import (
    Claim, Message, Paragraph, PolicyFinding, Risk, SourceFile, Ticket,
    Todo, TraceEvent,
)
from .textutil import fmt_dt, normalize_ws


@dataclass
class AgentContext:
    paths: list[str]
    options: dict = field(default_factory=dict)
    run_id: str = field(default_factory=lambda: datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    sources: list[SourceFile] = field(default_factory=list)
    tickets: list[Ticket] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    paragraphs: list[Paragraph] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    policy_findings: list[PolicyFinding] = field(default_factory=list)
    risks: list[Risk] = field(default_factory=list)
    todos: list[Todo] = field(default_factory=list)
    insights: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    data_issues: list[dict] = field(default_factory=list)
    trace: list[TraceEvent] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    llm_audit: dict = field(default_factory=dict)
    verification: dict = field(default_factory=dict)
    plan: list[dict] = field(default_factory=list)
    policy_index: Any = None
    policy_clauses: list[dict] = field(default_factory=list)
    as_of: datetime | None = None
    mode: str = "rule"
    degraded: bool = False
    repair_done: bool = False
    needs_repair: bool = False
    started_at: datetime = field(default_factory=datetime.now)
    finished_at: datetime | None = None
    report_markdown: str = ""
    _seq: itertools.count = field(default_factory=lambda: itertools.count(1))

    # ---------------------------------------------------------------- trace
    def add_trace(self, type_: str, step: str, skill: str, message: str,
                  duration_ms: int = 0, attempt: int = 1, data: dict | None = None) -> None:
        self.trace.append(TraceEvent(
            seq=next(self._seq), ts=datetime.now().strftime("%H:%M:%S.%f")[:-3],
            type=type_, step=step, skill=skill, message=message,
            duration_ms=duration_ms, attempt=attempt, data=data or {},
        ))

    def add_plan(self, step: str, skill: str, reason: str) -> None:
        self.plan.append({"step": step, "skill": skill, "reason": reason})

    def add_issue(self, file: str, line: int, level: str, message: str, detail: str = "") -> None:
        self.data_issues.append({
            "file": file, "line": line, "level": level,
            "message": message, "detail": detail,
        })

    # ---------------------------------------------------------------- lookups
    def source(self, source_id: str) -> SourceFile | None:
        return next((s for s in self.sources if s.id == source_id), None)

    def source_by_name(self, name: str) -> SourceFile | None:
        return next((s for s in self.sources if s.name == name), None)

    def policy_sources(self) -> list[SourceFile]:
        return [s for s in self.sources if s.kind == "policy" and s.status == "ok"]

    def note_sources(self) -> list[SourceFile]:
        return [s for s in self.sources if s.kind in {"notes", "doc"} and s.status != "error"]

    def source_text(self, source_id: str) -> str:
        src = self.source(source_id)
        return src.text if src else ""

    def source_line(self, source_id: str, line: int) -> str:
        src = self.source(source_id)
        if src and 1 <= line <= len(src.lines):
            return src.lines[line - 1]
        return ""

    def all_evidence_text(self) -> str:
        parts = []
        for src in self.sources:
            if src.status == "ok":
                parts.append(f"\n### {src.name}\n{src.text}")
        return "\n".join(parts)

    # ---------------------------------------------------------------- risks
    def add_risk(self, risk: Risk) -> Risk:
        # de-duplicate by category + a stable key when provided in metrics
        key = (risk.category, risk.metrics.get("key", ""))
        existing = next(
            (r for r in self.risks if (r.category, r.metrics.get("key", "")) == key),
            None,
        )
        if existing and key[1]:
            existing.evidence.extend(
                e for e in risk.evidence
                if all((e.file, e.line, e.quote) != (x.file, x.line, x.quote) for x in existing.evidence)
            )
            return existing
        risk.id = f"R-{len(self.risks) + 1:03d}"
        self.risks.append(risk)
        return risk

    def finalize_risks(self) -> None:
        self.risks.sort(key=lambda r: (SEVERITY_ORDER.get(r.severity, 9), -r.score))
        for i, risk in enumerate(self.risks, start=1):
            risk.id = f"R-{i:03d}"
            risk.metrics["label"] = RISK_LABELS.get(risk.category, risk.category)

    def risk_counts(self) -> dict:
        counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "total": len(self.risks)}
        for r in self.risks:
            counts[r.severity] = counts.get(r.severity, 0) + 1
        return counts

    # ---------------------------------------------------------------- payload
    def compute_as_of(self) -> datetime | None:
        candidates = [t.created_at for t in self.tickets if t.created_at]
        candidates += [m.ts for m in self.messages if m.ts]
        return max(candidates) if candidates else None

    def to_payload(self) -> dict:
        counts = self.risk_counts()
        safe_options = {
            k: v for k, v in self.options.items()
            if isinstance(v, (str, int, float, bool, list, dict, type(None)))
        }
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "degraded": self.degraded,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "finished_at": self.finished_at.isoformat(timespec="seconds") if self.finished_at else "",
            "as_of": fmt_dt(self.as_of),
            "options": safe_options,
            "sources": [s.to_dict() for s in self.sources],
            "metrics": self.metrics,
            "risk_counts": counts,
            "risks": [r.to_dict() for r in self.risks],
            "todos": [t.to_dict() for t in self.todos],
            "data_issues": self.data_issues,
            "warnings": self.warnings,
            "plan": self.plan,
            "trace": [t.to_dict() for t in self.trace],
            "verification": self.verification,
            "llm_audit": self.llm_audit,
            "insights": self.insights,
            "policy_findings": [f.to_dict() for f in self.policy_findings],
            "claims": [c.to_dict() for c in self.claims],
            "report_markdown": self.report_markdown,
        }
