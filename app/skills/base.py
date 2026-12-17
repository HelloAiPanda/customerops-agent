"""Skill contract and registry.

Each skill is an independent, testable unit with an explicit JSON schema.
The planner only knows skill names and schemas; it never reaches into internals.
"""
from __future__ import annotations

from typing import Any

from ..models import SkillResult


class SkillError(RuntimeError):
    """A non-retryable failure (bad input, impossible preconditions)."""


class TransientError(RuntimeError):
    """A retryable failure (timeout, temporary IO)."""


class Skill:
    name = "base"
    title = "基础能力"
    description = ""
    timeout = 8
    input_schema: dict[str, Any] = {}
    output_schema: dict[str, Any] = {}

    def run(self, ctx) -> SkillResult:
        raise NotImplementedError

    def ok(self, summary: str, **data) -> SkillResult:
        return SkillResult(ok=True, skill=self.name, summary=summary, data=data)

    def schema(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "timeout_seconds": self.timeout,
            "input": self.input_schema,
            "output": self.output_schema,
        }


class SkillRegistry:
    def __init__(self):
        self._skills: dict[str, Skill] = {}

    def register(self, skill: Skill) -> None:
        if skill.name in self._skills:
            raise ValueError(f"重复注册 skill: {skill.name}")
        self._skills[skill.name] = skill

    def get(self, name: str) -> Skill:
        if name not in self._skills:
            raise KeyError(f"未注册的 skill: {name}")
        return self._skills[name]

    def names(self) -> list[str]:
        return list(self._skills)

    def catalog(self) -> list[dict]:
        return [s.schema() for s in self._skills.values()]
