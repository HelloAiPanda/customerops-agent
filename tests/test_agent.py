"""Agent orchestration tests: planning convergence, degradation and eval gate."""
from __future__ import annotations

import unittest
from pathlib import Path

from app.agent import Agent, available_tools
from app.config import RUN_DIR
from app.context import AgentContext
from app.evaluator import run_eval
from app.executor import Executor
from app.models import SkillResult
from app.skills.base import Skill, SkillError, TransientError

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"

FULL_FILES = [
    "samples/客服工单_20261208-1214.csv",
    "samples/工单导出_系统异常.csv",
    "samples/私域社群聊天_摘录.txt",
    "samples/退款与补偿政策_V3.2.md",
    "samples/退款政策_副本.md",
    "samples/客服中心周会纪要_20261212.md",
    "samples/外包坐席交接记录_20261213.txt",
    "samples/客诉录音_20261213.pdf",
    "samples/质检抽检记录_202612.xlsx",
    "samples/客服话术与升级规范_V2.docx",
]
FULL_SKILLS = [
    "parse_materials", "ticket_insight", "conversation_insight",
    "document_insight", "policy_check", "risk_scan", "verify",
    "action_plan", "report_compose",
]


def _paths(names: list[str]) -> list[str]:
    return [str(ROOT / name) for name in names]


class PlanningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.full = Agent().run(_paths(FULL_FILES), {"no_persist": True, "use_llm": False})

    def test_full_corpus_converges_in_expected_order(self):
        plan = [p["skill"] for p in self.full["plan"]]
        self.assertEqual(plan, FULL_SKILLS)
        self.assertEqual(self.full["metrics"]["step_count"], len(plan))
        self.assertLessEqual(self.full["metrics"]["step_count"], 16)
        self.assertFalse(self.full["degraded"])
        self.assertEqual(self.full["warnings"], [])
        self.assertTrue(all(p["reason"] for p in self.full["plan"]))
        self.assertEqual(self.full["trace"][0]["type"], "run_start")
        self.assertEqual(self.full["trace"][-1]["type"], "run_end")

    def test_tickets_only_skips_conversation_policy_documents(self):
        payload = Agent().run(_paths([
            "samples/客服工单_20261208-1214.csv",
            "samples/工单导出_系统异常.csv",
        ]), {"no_persist": True, "use_llm": False})
        plan = {p["skill"] for p in payload["plan"]}
        for skipped in ("conversation_insight", "policy_check", "document_insight"):
            self.assertNotIn(skipped, plan)
        for required in ("ticket_insight", "risk_scan", "verify", "action_plan"):
            self.assertIn(required, plan)
        categories = {r["category"] for r in payload["risks"]}
        self.assertFalse(categories & {
            "unauthorized_commitment", "legal_escalation", "privacy_leak",
            "process_violation", "service_capacity",
        })
        self.assertGreaterEqual(len(payload["risks"]), 3)

    def test_chat_policy_only_skips_ticket_insight(self):
        payload = Agent().run(_paths([
            "samples/私域社群聊天_摘录.txt",
            "samples/退款与补偿政策_V3.2.md",
            "samples/客服话术与升级规范_V2.docx",
            "samples/客服中心周会纪要_20261212.md",
            "samples/外包坐席交接记录_20261213.txt",
        ]), {"no_persist": True, "use_llm": False})
        plan = {p["skill"] for p in payload["plan"]}
        self.assertNotIn("ticket_insight", plan)
        self.assertIn("conversation_insight", plan)
        self.assertIn("policy_check", plan)
        categories = {r["category"] for r in payload["risks"]}
        self.assertIn("unauthorized_commitment", categories)
        self.assertIn("privacy_leak", categories)
        self.assertFalse(categories & {"sla_breach", "refund_delay", "churn_risk"})

    def test_clean_corpus_ends_before_action_plan(self):
        payload = Agent().run(_paths([
            "samples/clean/工单_正常样本.csv",
            "samples/clean/社群_好评摘录.txt",
            "samples/clean/客服服务规范.md",
        ]), {"no_persist": True, "use_llm": False})
        plan = [p["skill"] for p in payload["plan"]]
        self.assertEqual(plan, [
            "parse_materials", "ticket_insight", "conversation_insight",
            "policy_check", "risk_scan", "verify", "report_compose",
        ])
        self.assertEqual(payload["risks"], [])
        self.assertEqual(payload["todos"], [])
        self.assertEqual(payload["verification"]["citation_coverage"], 1.0)
        self.assertFalse(payload["degraded"])

    def test_fault_injection_retries_and_recovers(self):
        payload = Agent().run(
            _paths(FULL_FILES[:3]),
            {"no_persist": True, "use_llm": False,
             "fault_injection": ["conversation_insight:timeout_once"]},
        )
        retries = [t for t in payload["trace"]
                   if t["type"] == "tool_retry" and t["skill"] == "conversation_insight"]
        self.assertEqual(len(retries), 1)
        self.assertIn("超时", retries[0]["message"])
        self.assertFalse(payload["degraded"])
        self.assertTrue(payload["claims"])
        self.assertEqual(payload["warnings"], [])

    def test_unrecoverable_parse_failure_returns_failure_report(self):
        payload = Agent().run(_paths(["samples/客诉录音_20261213.pdf"]),
                              {"no_persist": True, "use_llm": False})
        self.assertEqual(payload["risks"], [])
        self.assertTrue(payload["degraded"])
        self.assertIn("本次未能完成分析", payload["report_markdown"])
        self.assertIn("pdf", payload["report_markdown"].lower())
        self.assertEqual(payload["plan"][0]["skill"], "parse_materials")

    def test_no_input_does_not_crash(self):
        payload = Agent().run([], {"no_persist": True})
        self.assertIn("本次未能完成分析", payload["report_markdown"])
        self.assertEqual(payload["sources"], [])
        self.assertTrue(payload["degraded"])

    def test_no_persist_leaves_no_run_directory(self):
        payload = Agent().run(_paths(FULL_FILES[:2]), {"no_persist": True, "use_llm": False})
        self.assertNotIn("artifacts_dir", payload["metrics"])
        self.assertFalse((RUN_DIR / payload["run_id"]).exists())

    def test_tool_catalog_matches_registry(self):
        tools = available_tools()
        self.assertEqual(len(tools), 10)
        names = [t["name"] for t in tools]
        self.assertEqual(set(names), set(FULL_SKILLS) | {"risk_repair"})
        for tool in tools:
            self.assertTrue(tool["description"])
            self.assertGreater(tool["timeout_seconds"], 0)
            self.assertIn("input", tool)
            self.assertIn("output", tool)


class FlakySkill(Skill):
    name = "flaky"
    title = "不稳定技能"
    timeout = 3

    def __init__(self):
        self.calls = 0

    def run(self, ctx) -> SkillResult:
        self.calls += 1
        if self.calls == 1:
            raise TransientError("模拟临时故障")
        return self.ok("第二次成功", calls=self.calls)


class BrokenSkill(Skill):
    name = "broken"
    title = "持续故障技能"
    timeout = 3

    def run(self, ctx) -> SkillResult:
        raise TransientError("模拟持续故障")


class FatalSkill(Skill):
    name = "fatal"
    title = "不可恢复技能"
    timeout = 3

    def run(self, ctx) -> SkillResult:
        raise SkillError("前置条件不满足")


class ExecutorTests(unittest.TestCase):
    def test_retry_then_success(self):
        ctx = AgentContext(paths=[])
        skill = FlakySkill()
        result = Executor(retries=2).run(skill, ctx)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(skill.calls, 2)
        self.assertFalse(ctx.degraded)
        self.assertEqual([t.type for t in ctx.trace],
                         ["tool_start", "tool_retry", "tool_start", "tool_end"])

    def test_retry_exhaustion_degrades(self):
        ctx = AgentContext(paths=[])
        result = Executor(retries=2).run(BrokenSkill(), ctx)
        self.assertFalse(result.ok)
        self.assertTrue(result.degraded)
        self.assertEqual(result.attempts, 3)
        self.assertTrue(ctx.degraded)
        self.assertEqual(len([t for t in ctx.trace if t.type == "tool_retry"]), 2)
        self.assertEqual(ctx.warnings, ["技能 broken 失败：TransientError: 模拟持续故障"])

    def test_fatal_error_is_not_retried(self):
        ctx = AgentContext(paths=[])
        result = Executor(retries=2).run(FatalSkill(), ctx)
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts, 1)
        self.assertIn("前置条件不满足", result.error)
        self.assertEqual(len(ctx.trace), 2)  # tool_start + tool_error


class EvaluationTests(unittest.TestCase):
    def test_regression_suite_passes(self):
        result = run_eval()
        self.assertEqual(result["total_cases"], 4)
        self.assertEqual(result["passed"], 4)
        self.assertEqual(result["average_score"], 100.0)
        for case in result["cases"]:
            self.assertTrue(case["passed"], case["violations"])
            self.assertEqual(case["citation_coverage"], 1.0, case["id"])
            self.assertTrue(case["plan_skills"], case["id"])


if __name__ == "__main__":
    unittest.main()
