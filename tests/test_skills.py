"""Skill-level tests.

Two layers:
- focused unit tests for the hallucination gate (VerifySkill) and policy checks;
- one integration run over the demo corpus to assert the signals each skill is
  responsible for actually survive into the final verified payload.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.agent import Agent
from app.context import AgentContext
from app.ingest import ingest_paths, parse_file
from app.models import Claim, Evidence, Risk, Ticket
from app.skills.policy_check import PolicyCheckSkill
from app.skills.verify import VerifySkill
from app.textutil import normalize_ws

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
CHAT = SAMPLES / "私域社群聊天_摘录.txt"
POLICY = SAMPLES / "退款与补偿政策_V3.2.md"


def _risk(evidence: list[Evidence], **overrides) -> Risk:
    data = dict(
        category="product_safety", title="测试风险", severity="high", score=70,
        confidence=0.9, summary="用于验证的测试风险", impact="测试", recommendation="测试",
        rule_id="TEST-01", evidence=evidence,
    )
    data.update(overrides)
    return Risk(id="R-000", **data)


def _chat_context() -> AgentContext:
    ctx = AgentContext(paths=[str(CHAT)])
    ctx.sources, ctx.data_issues = ingest_paths(ctx.paths, ctx)
    return ctx


class VerifySkillTests(unittest.TestCase):
    def setUp(self):
        self.ctx = _chat_context()
        self.src = self.ctx.sources[0]
        self.messages = self.src.messages

    def test_valid_quote_survives_and_wrong_line_is_corrected(self):
        msg = self.messages[1]
        ev = Evidence(self.src.name, 999, msg.text, "quote")
        self.ctx.risks = [_risk([ev])]
        result = VerifySkill().run(self.ctx)

        self.assertTrue(result.ok)
        self.assertEqual(result.data["citation_coverage"], 1.0)
        self.assertEqual(self.ctx.verification["dropped_risks"], 0)
        self.assertFalse(self.ctx.needs_repair)
        self.assertEqual(ev.line, msg.line)
        self.assertEqual(len(self.ctx.verification["line_corrections"]), 1)
        self.assertEqual(self.ctx.risks[0].evidence[0].line, msg.line)

    def test_fabricated_quote_is_rejected_and_risk_dropped(self):
        ev = Evidence(self.src.name, 1, "客服承诺赔偿一百万并公开道歉", "quote")
        self.ctx.risks = [_risk([ev], confidence=0.95)]
        VerifySkill().run(self.ctx)

        self.assertEqual(self.ctx.risks, [])
        self.assertEqual(self.ctx.verification["citation_coverage"], 0.0)
        self.assertEqual(self.ctx.verification["dropped_risks"], 1)
        self.assertTrue(self.ctx.needs_repair)
        reasons = "；".join(x["reason"] for x in self.ctx.verification["rejected"])
        self.assertIn("未逐字出现", reasons)

    def test_missing_source_is_rejected(self):
        ev = Evidence("不存在的群聊.txt", 1, "任意引用", "quote")
        self.ctx.risks = [_risk([ev])]
        VerifySkill().run(self.ctx)
        self.assertEqual(self.ctx.risks, [])
        self.assertIn("来源文件不存在", self.ctx.verification["rejected"][0]["reason"])

    def test_record_must_match_parsed_ticket(self):
        ticket = Ticket(
            ticket_id="T1", created_at=None, channel="私域", level="黑金",
            customer_id="C1", customer_name="林女士", category="退款",
            description="预售订单申请退款", status="未解决", first_response_min=8,
            resolve_hours=0, satisfaction=1, agent="小周", source_id=self.src.id,
            line=2,
        )
        self.ctx.tickets = [ticket]
        good = Evidence(
            self.src.name, 2, ticket.description, "record",
            record_ref={"ticket_id": "T1", "status": "未解决", "level": "黑金",
                        "satisfaction": 1},
        )
        bad = Evidence(
            self.src.name, 2, ticket.description, "record",
            record_ref={"ticket_id": "T1", "status": "已解决"},
        )
        self.ctx.risks = [_risk([good]), _risk([bad], category="sla_breach")]
        VerifySkill().run(self.ctx)

        self.assertEqual(len(self.ctx.risks), 1)
        self.assertEqual(self.ctx.verification["evidence_valid"], 1)
        self.assertEqual(self.ctx.verification["evidence_total"], 2)
        self.assertIn("status 与解析结果不一致", self.ctx.verification["rejected"][0]["reason"])

    def test_policy_basis_must_also_be_verbatim(self):
        self.ctx.sources.append(parse_file(POLICY, "S99"))
        good = Evidence(self.src.name, 1, self.messages[0].text, "quote")
        policy_good = Evidence(POLICY.name, 1, "现金补偿一律不允许", "quote")
        policy_bad = Evidence(POLICY.name, 1, "客服可以私下给现金", "quote")
        self.ctx.risks = [
            _risk([good], policy_basis=[policy_good]),
            _risk([good], category="legal_escalation", policy_basis=[policy_bad]),
        ]
        VerifySkill().run(self.ctx)

        self.assertEqual(len(self.ctx.risks), 2)
        self.assertEqual(len(self.ctx.risks[0].policy_basis), 1)
        self.assertEqual(self.ctx.risks[1].policy_basis, [])
        self.assertEqual(self.ctx.verification["evidence_valid"], 3)
        self.assertEqual(self.ctx.verification["evidence_total"], 4)

    def test_repair_never_rewrites_quotes(self):
        ev = Evidence(self.src.name, 1, self.messages[0].text, "quote")
        self.ctx.risks = [
            _risk([ev], confidence=0.4),
            _risk([], category="sla_breach"),
        ]
        VerifySkill().run(self.ctx)
        # verification only drops risks without evidence; weak confidence is
        # handled by the conservative repair pass, not silently rewritten here.
        self.assertEqual(len(self.ctx.risks), 1)
        self.assertEqual(self.ctx.risks[0].confidence, 0.4)

        ev2 = Evidence(self.src.name, 1, self.messages[0].text, "quote")
        self.ctx.risks = [_risk([ev2], confidence=0.4)]
        from app.skills.risk_repair import RiskRepairSkill

        RiskRepairSkill().run(self.ctx)
        self.assertEqual(self.ctx.risks, [])
        self.assertTrue(self.ctx.repair_done)
        self.assertEqual(ev2.quote, self.messages[0].text)


class PolicySkillTests(unittest.TestCase):
    def test_cash_commitment_conflicts_with_policy_clause(self):
        with tempfile.TemporaryDirectory() as tmp:
            chat = Path(tmp) / "群聊.txt"
            chat.write_text(
                "[2026-12-13 21:07] 客服小周: 我给您申请退全款，再私下补您200元现金，您先别在群里说\n"
                "[2026-12-13 21:10] 林女士: 行，那你今天处理\n"
                "[2026-12-13 21:12] 客服小周: 好的\n",
                encoding="utf-8",
            )
            ctx = AgentContext(paths=[str(chat), str(POLICY)])
            ctx.sources, ctx.data_issues = ingest_paths(ctx.paths, ctx)
            chat_src = next(s for s in ctx.sources if s.kind == "chat")
            quote = chat_src.messages[0].text
            ctx.claims = [Claim("C-001", quote, "staff", "cash", 200,
                                chat_src.id, chat_src.messages[0].line, quote)]

            result = PolicyCheckSkill().run(ctx)

        self.assertTrue(result.ok)
        self.assertEqual(result.data["conflicts"], 1)
        finding = ctx.policy_findings[0]
        self.assertEqual(finding.verdict, "conflict")
        self.assertEqual(finding.rule, "POLICY-CASH-01")
        self.assertIn("私下补您200元现金", finding.claim)
        self.assertIn("现金补偿一律不允许", finding.policy_evidence.quote)
        self.assertEqual(finding.policy_evidence.file, POLICY.name)
        # the cited policy quote must really exist in the policy document
        policy_text = Path(POLICY).read_text(encoding="utf-8-sig")
        self.assertIn(normalize_ws(finding.policy_evidence.quote), normalize_ws(policy_text))
        self.assertGreaterEqual(finding.policy_evidence.line, 1)

    def test_amount_above_limit_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            chat = Path(tmp) / "群聊.txt"
            chat.write_text(
                "[2026-12-13 21:07] 客服小周: 给您申请300元优惠券补偿\n"
                "[2026-12-13 21:10] 林女士: 可以\n"
                "[2026-12-13 21:12] 客服小周: 好的\n",
                encoding="utf-8",
            )
            ctx = AgentContext(paths=[str(chat), str(POLICY)])
            ctx.sources, ctx.data_issues = ingest_paths(ctx.paths, ctx)
            chat_src = next(s for s in ctx.sources if s.kind == "chat")
            quote = chat_src.messages[0].text
            ctx.claims = [Claim("C-001", quote, "staff", "coupon", 300,
                                chat_src.id, chat_src.messages[0].line, quote)]
            PolicyCheckSkill().run(ctx)

        finding = ctx.policy_findings[0]
        self.assertEqual(finding.verdict, "conflict")
        self.assertIn("超过", finding.reason)


class FullPipelineSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = Agent().run(
            [str(ROOT / f) for f in FULL_FILES],
            {"no_persist": True, "use_llm": False},
        )
        cls.sources = {}
        for f in FULL_FILES:
            src = parse_file(ROOT / f, "X")
            cls.sources[src.name] = src
        cls.by_id = {s["id"]: s for s in cls.payload["sources"]}

    def test_ticket_metrics_and_batch_cluster(self):
        t = self.payload["insights"]["tickets"]
        self.assertEqual(t["ticket_total"], 42)
        self.assertGreater(t["first_response_measured"], 40)
        self.assertGreaterEqual(t["unresolved_overdue"], 5)
        clusters = t["clusters"]
        self.assertTrue(clusters)
        top = clusters[0]
        self.assertEqual(top["batch"], "20261128")
        self.assertGreaterEqual(top["ticket_count"], 7)
        self.assertTrue(set(top["symptoms"]) & {"泛红", "刺痛", "痒", "红肿", "脸痒"})

    def test_conversation_claims_are_verbatim(self):
        claims = self.payload["claims"]
        self.assertTrue(claims)
        self.assertTrue(any(c["type"] == "cash" and c["amount"] == 200 for c in claims))
        for c in claims:
            src = self.sources[self.by_id[c["source_id"]]["name"]]
            line_text = src.lines[c["line"] - 1]
            self.assertIn(normalize_ws(c["quote"]), normalize_ws(line_text))

    def test_document_signals(self):
        docs = self.payload["insights"]["documents"]
        self.assertGreaterEqual(docs["by_type"]["concealment"], 1)
        self.assertGreaterEqual(docs["by_type"]["capacity"], 1)
        self.assertGreaterEqual(docs["by_type"]["quality_signal"], 1)
        conceal = next(s for s in docs["signals"] if s["type"] == "concealment")
        src = self.sources[conceal["file"]]
        self.assertIn(normalize_ws(conceal["quote"]), normalize_ws(src.text))

    def test_policy_findings_and_cash_conflict(self):
        findings = self.payload["policy_findings"]
        self.assertTrue(findings)
        conflicts = [f for f in findings if f["verdict"] == "conflict"]
        self.assertTrue(conflicts)
        cash = next(f for f in conflicts if "现金" in f["claim"])
        self.assertIn("现金补偿一律不允许", cash["policy_evidence"]["quote"])

    def test_all_eleven_categories_survive_verification(self):
        categories = {r["category"] for r in self.payload["risks"]}
        self.assertEqual(categories, {
            "product_safety", "legal_escalation", "privacy_leak",
            "unauthorized_commitment", "process_violation", "sla_breach",
            "churn_risk", "refund_delay", "sentiment_spike",
            "promotion_gap", "service_capacity",
        })
        self.assertGreaterEqual(self.payload["risk_counts"]["critical"], 5)
        self.assertEqual(self.payload["verification"]["citation_coverage"], 1.0)
        self.assertEqual(self.payload["verification"]["rejected_count"], 0)

    def test_every_risk_evidence_is_traceable(self):
        for risk in self.payload["risks"]:
            self.assertTrue(risk["evidence"], risk["id"])
            for ev in risk["evidence"]:
                src = self.sources[ev["file"]]
                if ev["kind"] == "record":
                    tid = ev["record_ref"]["ticket_id"]
                    row = next(
                        (r for r in src.rows if str(r.get("工单号")) == tid), None
                    )
                    self.assertIsNotNone(row, f"{risk['id']} 引用了不存在的工单 {tid}")
                    self.assertEqual(normalize_ws(ev["quote"]),
                                     normalize_ws(str(row.get("问题描述", ""))))
                else:
                    self.assertIn(normalize_ws(ev["quote"]), normalize_ws(src.text))

    def test_privacy_rule_finds_phone_and_address(self):
        risk = next(r for r in self.payload["risks"] if r["category"] == "privacy_leak")
        self.assertGreaterEqual(risk["metrics"]["phones"], 1)
        self.assertGreaterEqual(risk["metrics"]["addresses"], 1)
        self.assertEqual(risk["severity"], "critical")

    def test_action_plan_covers_all_high_risks(self):
        todos = self.payload["todos"]
        self.assertTrue(todos)
        high = {r["id"] for r in self.payload["risks"]
                if r["severity"] in {"critical", "high"}}
        covered = {rid for t in todos for rid in t["risk_ids"]}
        self.assertEqual(high - covered, set())
        self.assertTrue(any(t["priority"] == "P0" for t in todos))
        self.assertTrue(any(t["human_required"] for t in todos))
        for t in todos:
            self.assertTrue(t["owner"])
            self.assertTrue(t["steps"])
            self.assertTrue(t["acceptance"])

    def test_report_is_assembled_from_verified_data(self):
        md = self.payload["report_markdown"]
        for section in ("结论摘要", "业务概览", "风险清单", "待办清单",
                        "数据质量与局限", "人工复核清单", "分析口径", "附录"):
            self.assertIn(section, md)
        self.assertIn("引用覆盖率：100.0%", md)
        self.assertNotIn("本次未能完成分析", md)
        self.assertIn("本报告由 AI 辅助生成", md)
        self.assertIn("R-001", md)

    def test_clean_corpus_produces_zero_risks(self):
        payload = Agent().run(
            [str(SAMPLES / "clean" / "工单_正常样本.csv"),
             str(SAMPLES / "clean" / "社群_好评摘录.txt"),
             str(SAMPLES / "clean" / "客服服务规范.md")],
            {"no_persist": True, "use_llm": False},
        )
        self.assertEqual(payload["risks"], [])
        self.assertEqual(payload["todos"], [])
        self.assertEqual(payload["verification"]["citation_coverage"], 1.0)
        self.assertNotIn("action_plan", {p["skill"] for p in payload["plan"]})
        self.assertIn("未发现风险", payload["report_markdown"])


if __name__ == "__main__":
    unittest.main()
