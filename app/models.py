"""Typed domain objects used by every skill.

The demo intentionally uses dataclasses instead of pydantic: zero install,
and the schemas are still published explicitly through /api/tools.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any


def _clean(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


@dataclass
class Evidence:
    file: str
    line: int
    quote: str = ""
    kind: str = "quote"            # quote | record
    label: str = ""
    record_ref: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return _clean(asdict(self))


@dataclass
class Risk:
    id: str
    category: str
    title: str
    severity: str
    score: int
    confidence: float
    summary: str
    impact: str
    recommendation: str
    rule_id: str
    evidence: list[Evidence] = field(default_factory=list)
    policy_basis: list[Evidence] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    needs_human_review: bool = False
    source: str = "rule"

    def to_dict(self) -> dict:
        data = _clean(asdict(self))
        data["evidence"] = [e.to_dict() for e in self.evidence]
        data["policy_basis"] = [e.to_dict() for e in self.policy_basis]
        return data


@dataclass
class Todo:
    id: str
    title: str
    owner: str
    priority: str
    due_at: str
    risk_ids: list[str]
    steps: list[str]
    acceptance: list[str]
    human_required: bool = False
    status: str = "待处理"

    def to_dict(self) -> dict:
        return _clean(asdict(self))


@dataclass
class Claim:
    id: str
    text: str
    actor: str                    # staff | customer | reported | unknown
    type: str                     # cash | coupon | refund | privacy | other
    amount: int | None
    source_id: str
    line: int
    quote: str
    confidence: float = 0.8

    def to_dict(self) -> dict:
        return _clean(asdict(self))


@dataclass
class PolicyFinding:
    id: str
    claim_id: str
    claim: str
    actor: str
    amount: int | None
    verdict: str                  # conflict | ok | unclear
    reason: str
    rule: str
    claim_evidence: Evidence | None = None
    policy_evidence: Evidence | None = None
    confidence: float = 0.8

    def to_dict(self) -> dict:
        data = _clean(asdict(self))
        data["claim_evidence"] = self.claim_evidence.to_dict() if self.claim_evidence else None
        data["policy_evidence"] = self.policy_evidence.to_dict() if self.policy_evidence else None
        return data


@dataclass
class Ticket:
    ticket_id: str
    created_at: datetime | None
    channel: str
    level: str
    customer_id: str
    customer_name: str
    category: str
    description: str
    status: str
    first_response_min: int | None
    resolve_hours: int | None
    satisfaction: int | None
    agent: str
    source_id: str
    line: int
    issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return _clean(asdict(self))


@dataclass
class Message:
    source_id: str
    line: int
    ts: datetime | None
    speaker: str
    role: str                     # staff | customer | system | unknown
    text: str

    def to_dict(self) -> dict:
        return _clean(asdict(self))


@dataclass
class Paragraph:
    source_id: str
    line: int
    text: str
    heading: str = ""

    def to_dict(self) -> dict:
        return _clean(asdict(self))


@dataclass
class SourceFile:
    id: str
    name: str
    path: str
    fmt: str
    kind: str                     # tickets | chat | policy | notes | qc | doc
    size: int
    sha256: str
    encoding: str = ""
    status: str = "ok"            # ok | skipped | error
    error: str = ""
    line_count: int = 0
    text: str = ""
    lines: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    paragraphs: list[Paragraph] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def to_dict(self, include_text: bool = False) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "fmt": self.fmt,
            "kind": self.kind,
            "size": self.size,
            "sha256": self.sha256[:12],
            "encoding": self.encoding,
            "status": self.status,
            "error": self.error,
            "line_count": self.line_count,
            "rows": len(self.rows),
            "messages": len(self.messages),
            "paragraphs": len(self.paragraphs),
            "meta": _clean(self.meta),
        }
        if include_text:
            data["text"] = self.text
            data["lines"] = self.lines
        return data


@dataclass
class SkillResult:
    ok: bool
    skill: str
    summary: str
    data: dict = field(default_factory=dict)
    error: str = ""
    duration_ms: int = 0
    attempts: int = 1
    degraded: bool = False

    def to_dict(self) -> dict:
        return _clean(asdict(self))


@dataclass
class TraceEvent:
    seq: int
    ts: str
    type: str
    step: str
    skill: str
    message: str
    duration_ms: int = 0
    attempt: int = 1
    data: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return _clean(asdict(self))
