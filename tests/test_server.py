"""HTTP API tests against a real in-process server (stdlib http.client)."""
from __future__ import annotations

import json
import shutil
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.config import RUN_DIR, UPLOAD_DIR, ensure_dirs
from app.server import Handler

ROOT = Path(__file__).resolve().parents[1]


class QuietHandler(Handler):
    def log_message(self, fmt: str, *args) -> None:  # keep test output readable
        pass


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_dirs()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        cls.httpd.daemon_threads = True
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    # ------------------------------------------------------------ helpers
    def request(self, method: str, path: str, body: bytes | None = None,
                headers: dict | None = None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=20)
        merged = {"Connection": "close"}
        merged.update(headers or {})
        conn.request(method, path, body=body, headers=merged)
        resp = conn.getresponse()
        data = resp.read()
        meta = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status
        conn.close()
        return status, meta, data

    def get_json(self, path: str):
        status, headers, data = self.request("GET", path)
        return status, json.loads(data.decode("utf-8"))

    def post_json(self, path: str, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, headers, data = self.request(
            "POST", path, body, {"Content-Type": "application/json; charset=utf-8"}
        )
        return status, json.loads(data.decode("utf-8"))

    # ------------------------------------------------------------ static + meta
    def test_index_and_assets(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        text = body.decode("utf-8")
        self.assertIn("CX Sentinel", text)
        self.assertIn("app.js", text)
        self.assertIn("styles.css", text)

        for path, expected in (("/styles.css", "text/css"),
                               ("/app.js", "application/javascript"),
                               ("/favicon.svg", "image/svg+xml")):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(expected, headers["content-type"])
            self.assertTrue(body)

    def test_health(self):
        status, data = self.get_json("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["tools"], 10)
        self.assertEqual(data["samples"], 13)
        self.assertIn(data["mode"], {"rule", "llm"})
        self.assertFalse(data["llm_enabled"])

    def test_samples_are_listed_with_safe_relative_paths(self):
        status, data = self.get_json("/api/samples")
        self.assertEqual(status, 200)
        samples = data["samples"]
        self.assertEqual(len(samples), 13)
        groups = {s["group"] for s in samples}
        self.assertEqual(groups, {"demo", "clean"})
        for sample in samples:
            self.assertTrue(sample["path"].startswith("samples/"))
            self.assertEqual(sample["path"], Path(sample["path"]).as_posix())
            self.assertGreater(sample["size"], 0)
            self.assertNotIn("..", sample["path"])

    def test_tools_catalog(self):
        status, data = self.get_json("/api/tools")
        self.assertEqual(status, 200)
        tools = data["tools"]
        self.assertEqual(len(tools), 10)
        names = {t["name"] for t in tools}
        self.assertIn("parse_materials", names)
        self.assertIn("verify", names)
        self.assertIn("risk_repair", names)
        by_name = {t["name"]: t for t in tools}
        self.assertIn("证据", by_name["verify"]["description"])
        self.assertGreater(by_name["risk_scan"]["timeout_seconds"], 0)

    def test_unknown_route_returns_404_json(self):
        status, headers, data = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        self.assertIn("application/json", headers["content-type"])
        self.assertIn("error", json.loads(data.decode("utf-8")))
        status, _, _ = self.request("POST", "/api/nope", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 404)

    # ------------------------------------------------------------ analyze + artifacts
    def test_analyze_persists_run_and_downloads_exist(self):
        status, data = self.post_json("/api/analyze", {
            "files": ["samples/客服工单_20261208-1214.csv",
                      "samples/私域社群聊天_摘录.txt",
                      "samples/退款与补偿政策_V3.2.md",
                      "samples/外包坐席交接记录_20261213.txt"],
            "use_llm": False,
        })
        self.assertEqual(status, 200, data)
        run_id = data["run_id"]
        self.assertRegex(run_id, r"^[A-Za-z0-9_.-]{1,80}$")
        self.assertGreater(len(data["risks"]), 3)
        self.assertEqual(data["verification"]["citation_coverage"], 1.0)
        run_dir = RUN_DIR / run_id
        try:
            self.assertTrue(run_dir.exists())

            status, persisted = self.get_json(f"/api/runs/{run_id}")
            self.assertEqual(status, 200)
            self.assertEqual(persisted["run_id"], run_id)
            self.assertEqual(len(persisted["risks"]), len(data["risks"]))

            status, headers, body = self.request("GET", f"/api/runs/{run_id}/report.md")
            self.assertEqual(status, 200)
            self.assertIn("text/markdown", headers["content-type"])
            self.assertIn("attachment", headers["content-disposition"])
            self.assertIn("客服业务风险分析报告", body.decode("utf-8"))

            status, headers, body = self.request("GET", f"/api/runs/{run_id}/todos.csv")
            self.assertEqual(status, 200)
            self.assertIn("text/csv", headers["content-type"])
            self.assertIn("attachment", headers["content-disposition"])
            self.assertIn("待办编号", body.decode("utf-8-sig"))

            status, _, _ = self.request("GET", f"/api/runs/{run_id}/trace.json")
            self.assertEqual(status, 200)
            status, _, _ = self.request("GET", f"/api/runs/{run_id}/manifest.json")
            self.assertEqual(status, 200)
            status, _, _ = self.request("GET", f"/api/runs/{run_id}/report.json")
            self.assertEqual(status, 404)

            status, _, _ = self.request("GET", f"/api/runs/{run_id}/secret.txt")
            self.assertEqual(status, 404)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_analyze_validation_and_path_traversal_are_rejected(self):
        cases = [
            {"files": []},
            {"files": "samples/客服工单_20261208-1214.csv"},
            {"files": [123]},
            {"files": ["samples/../../README.md"]},
            {"files": ["sample:../../secret.txt"]},
            {"files": ["C:/Windows/win.ini"]},
            {"files": ["samples/客服工单_20261208-1214.csv"], "fault_injection": "x"},
        ]
        for payload in cases:
            status, data = self.post_json("/api/analyze", payload)
            self.assertEqual(status, 400, payload)
            self.assertIn("error", data)

        status, _, data = self.request(
            "POST", "/api/analyze", b"{not json", {"Content-Type": "application/json"}
        )
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(data.decode("utf-8")))

    def test_run_id_validation(self):
        status, data = self.get_json("/api/runs/does-not-exist")
        self.assertEqual(status, 404)
        self.assertIn("error", data)
        status, _, _ = self.request("GET", "/api/runs/..%2F..")
        self.assertEqual(status, 400)

    # ------------------------------------------------------------ upload
    def test_upload_then_analyze(self):
        boundary = "----CXSentinelTestBoundary"
        content = "客服上传测试：客户反馈面霜过敏，已登记并引导停用。"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="files"; filename="上传测试.txt"\r\n'
            "Content-Type: text/plain; charset=utf-8\r\n\r\n"
            f"{content}\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        status, _, data = self.request(
            "POST", "/api/upload", body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(status, 200)
        upload = json.loads(data.decode("utf-8"))
        upload_id = upload["upload_id"]
        folder = UPLOAD_DIR / upload_id
        try:
            self.assertRegex(upload_id, r"^[0-9a-f]{12}$")
            self.assertEqual(len(upload["files"]), 1)
            self.assertEqual(upload["files"][0]["path"], f"upload:{upload_id}:上传测试.txt")
            self.assertTrue(folder.exists())

            status, payload = self.post_json("/api/analyze", {
                "upload_id": upload_id, "files": [], "use_llm": False,
            })
            self.assertEqual(status, 200, payload)
            self.assertEqual(len(payload["sources"]), 1)
            self.assertEqual(payload["sources"][0]["name"], "上传测试.txt")
            self.assertEqual(payload["sources"][0]["status"], "ok")
            shutil.rmtree(RUN_DIR / payload["run_id"], ignore_errors=True)

            status, data = self.post_json("/api/analyze", {"upload_id": "../etc"})
            self.assertEqual(status, 400)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_upload_requires_multipart(self):
        status, _, data = self.request(
            "POST", "/api/upload", b"plain", {"Content-Type": "text/plain"}
        )
        self.assertEqual(status, 400)
        self.assertIn("multipart", json.loads(data.decode("utf-8"))["error"])

    # ------------------------------------------------------------ eval
    def test_eval_endpoint(self):
        status, data = self.get_json("/api/eval")
        self.assertEqual(status, 200)
        self.assertEqual(data["total_cases"], 4)
        self.assertEqual(data["passed"], 4)
        status, data = self.post_json("/api/eval", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["total_cases"], 4)


if __name__ == "__main__":
    unittest.main()
