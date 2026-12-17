"""Zero-dependency HTTP server and JSON API for the demo UI."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import sys
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from .agent import Agent, available_tools
from .config import (
    MAX_FILE_BYTES, MAX_FILES, ROOT, RUN_DIR, SAMPLES_DIR, UPLOAD_DIR,
    WEB_DIR, ensure_dirs, llm_enabled,
)
from .evaluator import run_eval

VERSION = "1.0.0"
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _json_bytes(data) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = f"CXSentinel/{VERSION}"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------ plumbing
    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"[{self.log_date_time_string()}] {fmt % args}\n")

    def _send(self, status: int, body: bytes, content_type: str,
              headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        self._send(status, _json_bytes(data), "application/json; charset=utf-8")

    def _error(self, status: int, message: str, detail: str = "") -> None:
        self._json({"error": message, "detail": detail}, status)

    def _read_body(self, limit: int = 32 * 1024 * 1024) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError(f"请求体超过 {limit // 1024 // 1024}MB 限制")
        return self.rfile.read(length) if length else b""

    def _read_json(self) -> dict:
        raw = self._read_body(2 * 1024 * 1024)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON 必须是对象")
        return data

    # ------------------------------------------------------------ GET
    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            if path in {"/", "/index.html"}:
                return self._static("index.html", "text/html; charset=utf-8")
            if path == "/app.js":
                return self._static("app.js", "application/javascript; charset=utf-8")
            if path == "/styles.css":
                return self._static("styles.css", "text/css; charset=utf-8")
            if path == "/favicon.svg":
                return self._static("favicon.svg", "image/svg+xml")
            if path == "/api/health":
                return self._json({
                    "ok": True, "version": VERSION, "mode": "llm" if llm_enabled() else "rule",
                    "llm_enabled": llm_enabled(), "python": sys.version.split()[0],
                    "tools": len(available_tools()), "samples": len(self._sample_files()),
                })
            if path == "/api/samples":
                return self._json({"samples": self._sample_files()})
            if path == "/api/tools":
                return self._json({"tools": available_tools()})
            if path.startswith("/api/runs/"):
                return self._run_get(path)
            if path == "/api/eval":
                return self._json(run_eval())
            return self._error(404, "接口不存在", path)
        except Exception as exc:
            traceback.print_exc()
            return self._error(500, "服务端异常", f"{type(exc).__name__}: {exc}")

    def _static(self, name: str, content_type: str) -> None:
        file = WEB_DIR / name
        if not file.exists():
            return self._error(404, "静态文件不存在", name)
        self._send(200, file.read_bytes(), content_type)

    def _sample_files(self) -> list[dict]:
        out = []
        for path in sorted(SAMPLES_DIR.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            rel = path.relative_to(ROOT).as_posix()
            group = "clean" if path.parent.name == "clean" else "demo"
            out.append({
                "path": rel, "name": path.name, "size": path.stat().st_size,
                "ext": path.suffix.lower().lstrip("."), "group": group,
            })
        return out

    def _run_get(self, path: str) -> None:
        parts = [p for p in path.split("/") if p]
        if len(parts) < 3:
            return self._error(400, "缺少运行 ID")
        run_id = parts[2]
        if not _SAFE_ID.match(run_id):
            return self._error(400, "非法运行 ID")
        run_dir = (RUN_DIR / run_id).resolve()
        if not _is_within(run_dir, RUN_DIR) or not run_dir.exists():
            return self._error(404, "运行结果不存在", run_id)
        if len(parts) == 3:
            payload = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
            return self._json(payload)
        name = parts[3]
        allowed = {"report.md": "text/markdown; charset=utf-8",
                   "todos.csv": "text/csv; charset=utf-8",
                   "trace.json": "application/json; charset=utf-8",
                   "manifest.json": "application/json; charset=utf-8"}
        if name not in allowed:
            return self._error(404, "文件不存在", name)
        body = (run_dir / name).read_bytes()
        if name.endswith(".md") or name.endswith(".csv"):
            filename = f"CXSentinel-{run_id}-{name}"
            disp = f"attachment; filename*=UTF-8''{quote(filename)}"
            return self._send(200, body, allowed[name], {"Content-Disposition": disp})
        return self._send(200, body, allowed[name])

    # ------------------------------------------------------------ POST
    def do_POST(self) -> None:
        try:
            path = urlparse(self.path).path
            if path == "/api/analyze":
                return self._analyze()
            if path == "/api/upload":
                return self._upload()
            if path == "/api/eval":
                return self._json(run_eval())
            return self._error(404, "接口不存在", path)
        except ValueError as exc:
            return self._error(400, str(exc))
        except Exception as exc:
            traceback.print_exc()
            return self._error(500, "服务端异常", f"{type(exc).__name__}: {exc}")

    def _analyze(self) -> None:
        body = self._read_json()
        files = body.get("files") or []
        if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
            raise ValueError("files 必须是字符串数组")
        paths = self._resolve_files(files, body.get("upload_id"))
        if not paths:
            raise ValueError("请选择示例资料或上传文件")
        if len(paths) > MAX_FILES:
            raise ValueError(f"文件数量超过上限 {MAX_FILES}")
        options = {
            "use_llm": bool(body.get("use_llm", True)),
            "fault_injection": body.get("fault_injection") or [],
        }
        if not isinstance(options["fault_injection"], list):
            raise ValueError("fault_injection 必须是数组")
        payload = Agent().run(paths, options)
        return self._json(payload)

    def _resolve_files(self, files: list[str], upload_id: str | None) -> list[str]:
        out: list[str] = []
        if upload_id:
            if not _SAFE_ID.match(str(upload_id)):
                raise ValueError("非法 upload_id")
            up_dir = (UPLOAD_DIR / upload_id).resolve()
            if not _is_within(up_dir, UPLOAD_DIR) or not up_dir.exists():
                raise ValueError("上传批次不存在")
            out.extend(str(p) for p in sorted(up_dir.iterdir()) if p.is_file())
        for value in files:
            if value.startswith("sample:"):
                rel = value.split(":", 1)[1].lstrip("/\\")
                path = (SAMPLES_DIR / rel).resolve()
                if not _is_within(path, SAMPLES_DIR):
                    raise ValueError(f"非法示例路径：{value}")
            elif value.startswith("upload:"):
                rest = value.split(":", 1)[1]
                if ":" not in rest:
                    raise ValueError(f"非法上传路径：{value}")
                uid, name = rest.split(":", 1)
                if not _SAFE_ID.match(uid):
                    raise ValueError("非法 upload_id")
                path = (UPLOAD_DIR / uid / Path(name).name).resolve()
                if not _is_within(path, UPLOAD_DIR):
                    raise ValueError(f"非法上传路径：{value}")
            elif value.startswith("samples/") or value.startswith("samples\\"):
                path = (ROOT / value).resolve()
                if not _is_within(path, SAMPLES_DIR):
                    raise ValueError(f"非法示例路径：{value}")
            else:
                path = Path(value).resolve()
                if not (_is_within(path, SAMPLES_DIR) or _is_within(path, UPLOAD_DIR)):
                    raise ValueError(f"只允许分析示例资料或本次上传文件：{value}")
            if path.is_file():
                out.append(str(path))
        return list(dict.fromkeys(out))

    def _upload(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise ValueError("请使用 multipart/form-data 上传")
        m = re.search(r"boundary=([^;]+)", content_type)
        if not m:
            raise ValueError("缺少 multipart boundary")
        boundary = m.group(1).strip().strip('"').encode("utf-8")
        body = self._read_body(32 * 1024 * 1024)
        chunks = body.split(b"--" + boundary)
        upload_id = uuid.uuid4().hex[:12]
        folder = UPLOAD_DIR / upload_id
        folder.mkdir(parents=True, exist_ok=True)
        saved = []
        for chunk in chunks:
            if chunk in (b"", b"--", b"--\r\n", b"\r\n"):
                continue
            chunk = chunk.lstrip(b"\r\n")
            head, sep, data = chunk.partition(b"\r\n\r\n")
            if not sep:
                continue
            if data.endswith(b"\r\n"):
                data = data[:-2]
            headers = head.decode("utf-8", "replace")
            fm = re.search(r'filename="?([^";\r\n]+)"?', headers)
            if not fm:
                continue
            original = Path(fm.group(1).replace("\\", "/")).name
            safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", original).strip() or "upload"
            stem, suffix = Path(safe).stem[:60], Path(safe).suffix[:12]
            safe = f"{stem}{suffix}"
            if len(data) > MAX_FILE_BYTES:
                raise ValueError(f"{safe} 超过单文件 {MAX_FILE_BYTES // 1024 // 1024}MB 限制")
            target = folder / safe
            n = 2
            while target.exists():
                target = folder / f"{stem}-{n}{suffix}"
                n += 1
            target.write_bytes(data)
            saved.append({"name": target.name, "size": len(data), "path": f"upload:{upload_id}:{target.name}"})
            if len(saved) >= MAX_FILES:
                break
        if not saved:
            raise ValueError("没有解析到上传文件")
        return self._json({"upload_id": upload_id, "files": saved})


class Server(ThreadingHTTPServer):
    """浏览器取消请求时不要打印连接重置的堆栈，保持演示控制台干净。"""

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def serve(host: str = "127.0.0.1", port: int = 8123, open_browser: bool = False) -> int:
    ensure_dirs()
    try:
        httpd = Server((host, port), Handler)
    except OSError as exc:
        print(f"无法监听 {host}:{port}：{exc}", file=sys.stderr)
        print("换一个端口：python -m app.cli serve --port 8124", file=sys.stderr)
        return 1
    url = f"http://{host}:{port}"
    mode = "LLM 增强" if llm_enabled() else "规则引擎（零依赖）"
    print("=" * 64)
    print("  CX Sentinel · 客服业务分析智能体")
    print(f"  地址：{url}")
    print(f"  模式：{mode} ｜ Skill：{len(available_tools())} 个 ｜ Python {sys.version.split()[0]}")
    print("  Ctrl+C 停止")
    print("=" * 64)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
    return 0
