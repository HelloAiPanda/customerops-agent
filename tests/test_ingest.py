"""Ingestion tests: formats, encodings, duplicates and bad files.

The demo promises "a bad file never aborts the run", so these tests focus on
failure edges as much as on the happy path.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.context import AgentContext
from app.ingest import ingest_paths, parse_file

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"

TICKETS = SAMPLES / "客服工单_20261208-1214.csv"
CHAT = SAMPLES / "私域社群聊天_摘录.txt"
POLICY = SAMPLES / "退款与补偿政策_V3.2.md"
POLICY_COPY = SAMPLES / "退款政策_副本.md"
NOTES_GBK = SAMPLES / "外包坐席交接记录_20261213.txt"
DOCX = SAMPLES / "客服话术与升级规范_V2.docx"
XLSX = SAMPLES / "质检抽检记录_202612.xlsx"
BROKEN_PDF = SAMPLES / "客诉录音_20261213.pdf"


class IngestTests(unittest.TestCase):
    def test_ticket_csv_is_normalized(self):
        src = parse_file(TICKETS, "S01")
        self.assertEqual(src.status, "ok")
        self.assertEqual(src.kind, "tickets")
        self.assertEqual(len(src.rows), 38)
        self.assertIn("工单号", src.meta["columns"])
        first = src.rows[0]
        self.assertEqual(first["工单号"], "T20261208001")
        self.assertEqual(first["__line__"], 2)

    def test_chat_messages_and_roles(self):
        src = parse_file(CHAT, "S02")
        self.assertEqual(src.kind, "chat")
        self.assertEqual(len(src.messages), 29)
        roles = {m.role for m in src.messages}
        self.assertEqual(roles, {"system", "staff", "customer"})
        first = src.messages[0]
        self.assertEqual(first.speaker, "系统")
        self.assertEqual(first.ts.strftime("%Y-%m-%d %H:%M"), "2026-12-12 20:05")
        self.assertIn("预售订单", src.messages[1].text)

    def test_policy_markdown_and_docx(self):
        md = parse_file(POLICY, "S03")
        self.assertEqual(md.kind, "policy")
        self.assertGreaterEqual(len(md.paragraphs), 10)
        self.assertTrue(any("现金补偿一律不允许" in p.text for p in md.paragraphs))

        docx = parse_file(DOCX, "S04")
        self.assertEqual(docx.status, "ok")
        self.assertEqual(docx.kind, "policy")
        self.assertIn("现金补偿一律不允许", docx.text)
        self.assertGreaterEqual(docx.meta.get("docx_paragraphs", 0), 5)

    def test_xlsx_quality_records(self):
        src = parse_file(XLSX, "S05")
        self.assertEqual(src.status, "ok")
        self.assertEqual(src.kind, "qc")
        self.assertEqual(len(src.rows), 3)
        self.assertIn("不合格数", src.rows[0])
        self.assertEqual(src.rows[2]["__line__"], 4)

    def test_gbk_file_is_transcoded(self):
        src = parse_file(NOTES_GBK, "S06")
        self.assertEqual(src.status, "ok")
        self.assertEqual(src.kind, "notes")
        self.assertTrue(src.encoding.startswith("gb"))
        self.assertIn("不要提批次 20261128", src.text)
        self.assertIn("只有 2 个人", src.text)

    def test_unsupported_pdf_becomes_data_issue(self):
        src = parse_file(BROKEN_PDF, "S07")
        self.assertEqual(src.status, "error")
        self.assertIn("pdf", src.error.lower())
        self.assertEqual(src.kind, "doc")

    def test_duplicate_files_are_skipped_by_sha256(self):
        ctx = AgentContext(paths=[str(POLICY), str(POLICY_COPY)])
        sources, issues = ingest_paths(ctx.paths, ctx)
        self.assertEqual(len(sources), 2)
        self.assertEqual(sources[0].status, "ok")
        self.assertEqual(sources[1].status, "skipped")
        self.assertIn("sha256", sources[1].error)
        self.assertTrue(any(i["message"] == "重复文件已跳过" for i in issues))

    def test_missing_path_and_directory_are_reported(self):
        ctx = AgentContext(paths=[])
        sources, issues = ingest_paths(
            [str(SAMPLES / "不存在的文件.csv"), str(SAMPLES)], ctx
        )
        self.assertEqual(sources, [])
        self.assertEqual(len(issues), 2)
        self.assertTrue(all(i["level"] == "error" for i in issues))

    def test_corrupt_office_file_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_xlsx = Path(tmp) / "坏表.xlsx"
            bad_xlsx.write_bytes(b"not a zip file")
            bad_docx = Path(tmp) / "坏文档.docx"
            bad_docx.write_bytes(b"PK\x03\x04broken")
            for path in (bad_xlsx, bad_docx):
                src = parse_file(path, "S09")
                self.assertEqual(src.status, "error")
                self.assertTrue(src.error)

    def test_bad_rows_are_kept_and_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad_rows.csv"
            path.write_text(
                "工单号,问题描述,处理状态\n"
                "A1,正常一行,已解决\n"
                "A2,多了一列,处理中,多余\n"
                "A3,少了一列\n",
                encoding="utf-8",
            )
            src = parse_file(path, "S10")
            self.assertEqual(src.status, "ok")
            self.assertEqual(len(src.rows), 3)
            self.assertEqual(src.meta["bad_rows"], [3, 4])
            self.assertEqual(src.rows[1]["工单号"], "A2")

    def test_kind_detection_prefers_structure_over_filename(self):
        src = parse_file(TICKETS, "S11")
        self.assertEqual(src.kind, "tickets")
        # the filename says "记录", but chat structure wins
        self.assertEqual(parse_file(CHAT, "S12").kind, "chat")
        # internal minutes are notes, policies are policy
        self.assertEqual(parse_file(SAMPLES / "客服中心周会纪要_20261212.md", "S13").kind, "notes")


if __name__ == "__main__":
    unittest.main()
