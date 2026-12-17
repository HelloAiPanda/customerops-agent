"""Unit tests for text helpers: encoding fallback, dates, quote lookup, BM25."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.textutil import BM25Index, find_line, normalize_ws, parse_dt, read_text


class TextUtilTests(unittest.TestCase):
    def test_read_text_handles_utf8_bom_and_gbk(self):
        with tempfile.TemporaryDirectory() as tmp:
            utf8 = Path(tmp) / "utf8.txt"
            utf8.write_bytes("\ufeff客服记录：已退款".encode("utf-8"))
            text, encoding = read_text(utf8)
            self.assertIn("客服记录", text)
            self.assertEqual(encoding, "utf-8-sig")

            gbk = Path(tmp) / "gbk.txt"
            gbk.write_bytes("外包坐席交接：批次问题先不要提".encode("gbk"))
            text, encoding = read_text(gbk)
            self.assertIn("批次问题", text)
            self.assertIn(encoding, {"gb18030", "gbk"})

    def test_parse_dt_accepts_common_formats(self):
        self.assertEqual(parse_dt("2026-12-09 09:05").strftime("%Y-%m-%d %H:%M"), "2026-12-09 09:05")
        self.assertEqual(parse_dt("2026/12/09").strftime("%Y-%m-%d"), "2026-12-09")
        self.assertEqual(parse_dt("2026年12月09日").strftime("%Y-%m-%d"), "2026-12-09")
        self.assertIsNone(parse_dt("not-a-date"))
        self.assertIsNone(parse_dt(""))

    def test_find_line_matches_normalized_whitespace(self):
        text = "第一行\n第二行：批次 20261128\n第三行"
        self.assertEqual(find_line(text, "第二行：批次 20261128"), 2)
        self.assertEqual(find_line(text, "第二行：批次   20261128"), 2)
        self.assertEqual(find_line(text, "不存在的引用"), 0)

    def test_normalize_ws(self):
        self.assertEqual(normalize_ws("  客服\n\n  承诺  "), "客服 承诺")

    def test_bm25_prefers_relevant_policy_clause(self):
        docs = [
            {"id": "cash", "text": "现金补偿一律不允许，必须由客服负责人、财务、法务三方审批。"},
            {"id": "refund", "text": "退款申请需在 48 小时内完成审核并原路退回。"},
            {"id": "privacy", "text": "不得在社群中发布客户手机号、地址等个人信息。"},
        ]
        index = BM25Index(docs)
        result = index.search("客服能不能私下给现金补偿", top_k=1)
        self.assertTrue(result)
        self.assertEqual(result[0][0]["id"], "cash")
        self.assertGreater(result[0][1], 0)


if __name__ == "__main__":
    unittest.main()
