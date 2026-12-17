"""Skill executor: timeout, retry with backoff, fault injection, audit trace."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from .config import RETRY_BACKOFF_SECONDS, TOOL_RETRIES
from .context import AgentContext
from .models import SkillResult
from .skills.base import Skill, SkillError, TransientError


class Executor:
    def __init__(self, retries: int = TOOL_RETRIES):
        self.retries = retries
        self.failures: dict[str, int] = {}

    def run(self, skill: Skill, ctx: AgentContext) -> SkillResult:
        attempts = self.retries + 1
        last_error = ""
        for attempt in range(1, attempts + 1):
            ctx.add_trace("tool_start", self._step(ctx), skill.name,
                          f"调用 {skill.title}（第 {attempt} 次）", attempt=attempt)
            started = time.perf_counter()
            try:
                self._maybe_inject(skill.name, ctx, attempt)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(skill.run, ctx)
                    result = future.result(timeout=skill.timeout)
                result.duration_ms = int((time.perf_counter() - started) * 1000)
                result.attempts = attempt
                self.failures[skill.name] = 0
                ctx.add_trace(
                    "tool_end", self._step(ctx), skill.name, result.summary,
                    result.duration_ms, attempt=attempt,
                    data={"ok": result.ok, "keys": sorted(result.data.keys())[:12]},
                )
                return result
            except SkillError as exc:
                last_error = str(exc)
                ctx.add_trace("tool_error", self._step(ctx), skill.name,
                              f"不可重试错误：{last_error}", int((time.perf_counter() - started) * 1000),
                              attempt=attempt)
                return self._failed(skill, ctx, last_error, attempt, started)
            except (TransientError, TimeoutError, FutureTimeout, OSError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                retryable = True
            except Exception as exc:  # unknown bug: retry once, then degrade
                last_error = f"{type(exc).__name__}: {exc}"
                retryable = attempt < 2
            duration = int((time.perf_counter() - started) * 1000)
            if retryable and attempt < attempts:
                ctx.add_trace("tool_retry", self._step(ctx), skill.name,
                              f"第 {attempt} 次失败（{last_error}），{RETRY_BACKOFF_SECONDS:.2f}s 后重试",
                              duration, attempt=attempt)
                time.sleep(RETRY_BACKOFF_SECONDS * attempt)
                continue
            ctx.add_trace("tool_error", self._step(ctx), skill.name,
                          f"重试 {attempt - 1} 次后失败：{last_error}", duration, attempt=attempt)
            return self._failed(skill, ctx, last_error, attempt, started)
        return self._failed(skill, ctx, last_error or "未知错误", attempts, time.perf_counter())

    def _failed(self, skill, ctx, error, attempt, started) -> SkillResult:
        self.failures[skill.name] = self.failures.get(skill.name, 0) + 1
        ctx.degraded = True
        ctx.warnings.append(f"技能 {skill.name} 失败：{error}")
        return SkillResult(
            ok=False, skill=skill.name, summary=f"{skill.title}不可用：{error}",
            error=error, duration_ms=int((time.perf_counter() - started) * 1000),
            attempts=attempt, degraded=True,
        )

    def _step(self, ctx) -> str:
        return f"S{len(ctx.plan):02d}"

    def _maybe_inject(self, skill_name: str, ctx, attempt: int) -> None:
        faults = ctx.options.get("fault_injection") or []
        if isinstance(faults, str):
            faults = [faults]
        for fault in faults:
            name, _, action = str(fault).partition(":")
            if name != skill_name:
                continue
            if action == "timeout_once" and attempt == 1:
                raise TimeoutError(f"故障注入：{skill_name} 首次超时")
            if action == "error_once" and attempt == 1:
                raise TransientError(f"故障注入：{skill_name} 首次临时错误")
