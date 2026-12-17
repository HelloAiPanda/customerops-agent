"""File ingestion: CSV/TSV, TXT/MD/LOG, JSON, XLSX, DOCX.

Design choices
- Encoding fallback instead of assuming UTF-8. Real CS call centres export GBK.
- Excel/Word are parsed with stdlib zipfile + XML, so the demo has no install step.
- A bad file never aborts the run: it becomes a SourceFile(status=error) and a
  data-quality note. The agent continues with the remaining material.
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from .config import MAX_FILE_BYTES, MAX_PARSE_CHARS, SUPPORTED_EXTENSIONS
from .context import AgentContext
from .models import Message, Paragraph, SourceFile
from .textutil import parse_dt, read_text, sha256_file

_NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

_CHAT_RE = re.compile(
    r"^\s*(?:\[(?P<ts1>[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}[ T][0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)\]\s*)?"
    r"(?P<speaker>[^:：\[\]]{1,20}?)\s*(?:[:：])\s*(?P<text>.+)$"
)
_TS_ONLY_RE = re.compile(
    r"^\s*(?:\[)?(?P<ts>[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}[ T][0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)(?:\])?\s*$"
)


def _stem(path: Path) -> str:
    return path.stem.lower()


def detect_kind(name: str, fmt: str, text: str, rows: list[dict]) -> str:
    lower = name.lower()
    if fmt in {"csv", "tsv", "xlsx"}:
        headers = " ".join(rows[0].keys()) if rows else ""
        if any(k in headers for k in ("工单", "问题描述", "客户等级", "处理状态")):
            return "tickets"
        if any(k in headers for k in ("抽检", "质检", "不合格")):
            return "qc"
        return "doc"
    if fmt == "json":
        return "doc"
    if _looks_like_chat(text):
        return "chat"
    if any(k in lower for k in ("政策", "制度", "规范", "规则", "补偿", "退款", "话术")):
        return "policy"
    if any(k in lower for k in ("纪要", "会议", "交接", "周报", "日报", "排班")):
        return "notes"
    if re.search(r"第[一二三四五六七八九十0-9]+条", text) and any(
        k in text for k in ("退款", "补偿", "客服", "隐私", "投诉")
    ):
        return "policy"
    return "doc"


def _looks_like_chat(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 3:
        return False
    hits = 0
    for ln in lines[:80]:
        m = _CHAT_RE.match(ln)
        if m and (m.group("ts1") or re.search(r"[0-9]{1,2}:[0-9]{2}", ln)):
            hits += 1
    return hits / max(1, min(len(lines), 80)) >= 0.35


def _paragraphs(src: SourceFile) -> list[Paragraph]:
    paras: list[Paragraph] = []
    buf: list[str] = []
    start = 1
    heading = ""
    for i, line in enumerate(src.lines, start=1):
        stripped = line.strip()
        if not stripped:
            if buf:
                text = "\n".join(buf).strip()
                if text:
                    paras.append(Paragraph(src.id, start, text, heading))
                buf = []
            continue
        if not buf:
            start = i
        if stripped.startswith("#") or (len(stripped) <= 40 and stripped.endswith(("：", ":"))):
            heading = stripped.lstrip("# ").rstrip("：:")
        buf.append(line)
    if buf:
        text = "\n".join(buf).strip()
        if text:
            paras.append(Paragraph(src.id, start, text, heading))
    return paras


def _parse_chat(src: SourceFile) -> None:
    current: Message | None = None
    for i, line in enumerate(src.lines, start=1):
        raw = line.strip()
        if not raw:
            continue
        m = _CHAT_RE.match(raw)
        ts = parse_dt(m.group("ts1")) if m and m.group("ts1") else None
        if not m or (not m.group("ts1") and not re.search(r"[0-9]{1,2}:[0-9]{2}", raw)):
            # continuation of the previous message
            if current:
                current.text = (current.text + " " + raw).strip()
            continue
        speaker = m.group("speaker").strip()
        text = m.group("text").strip()
        if not speaker or len(speaker) > 20:
            continue
        if any(k in speaker for k in ("系统", "机器人", "公告")):
            role = "system"
        elif any(k in speaker for k in ("客服", "小周", "小林", "小陈", "主管", "店长", "售后", "官方", "运营", "质检")):
            role = "staff"
        else:
            role = "customer"
        current = Message(src.id, i, ts, speaker, role, text)
        src.messages.append(current)


def _parse_docx(path: Path, src: SourceFile) -> None:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    lines: list[str] = []
    for p in root.iter(f"{_NS_W}p"):
        parts = [t.text or "" for t in p.iter(f"{_NS_W}t")]
        text = "".join(parts).strip()
        if text:
            lines.append(text)
    src.text = "\n".join(lines)
    src.lines = src.text.splitlines()
    src.meta["docx_paragraphs"] = len(lines)


def _xlsx_cell_value(cell: ET.Element, shared: list[str]) -> str:
    kind = cell.get("t")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in cell.iter(f"{_NS_S}t"))
    v = cell.find(f"{_NS_S}v")
    if v is None or v.text is None:
        return ""
    if kind == "s":
        try:
            return shared[int(v.text)]
        except (ValueError, IndexError):
            return v.text
    return v.text


def _col_index(ref: str) -> int:
    letters = re.match(r"([A-Z]+)", ref or "")
    if not letters:
        return -1
    value = 0
    for ch in letters.group(1):
        value = value * 26 + (ord(ch) - ord("A") + 1)
    return value - 1


def _parse_xlsx(path: Path, src: SourceFile) -> None:
    with zipfile.ZipFile(path) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter(f"{_NS_S}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{_NS_S}t")))
        sheets = [n for n in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
        if not sheets:
            raise ValueError("xlsx 中没有工作表")
        root = ET.fromstring(zf.read(sorted(sheets)[0]))
    matrix: list[list[str]] = []
    for row in root.iter(f"{_NS_S}row"):
        values: dict[int, str] = {}
        for cell in row.iter(f"{_NS_S}c"):
            idx = _col_index(cell.get("r", ""))
            if idx >= 0:
                values[idx] = _xlsx_cell_value(cell, shared)
        if values:
            width = max(values) + 1
            matrix.append([values.get(i, "") for i in range(width)])
    if not matrix:
        raise ValueError("xlsx 工作表为空")
    header = [h.strip() or f"列{i + 1}" for i, h in enumerate(matrix[0])]
    for row_no, row in enumerate(matrix[1:], start=2):
        if not any(str(v).strip() for v in row):
            continue
        record = {header[i] if i < len(header) else f"列{i + 1}": (row[i] if i < len(row) else "")
                  for i in range(max(len(header), len(row)))}
        record["__line__"] = row_no
        src.rows.append(record)
    src.text = "\n".join("\t".join(r) for r in matrix)
    src.lines = src.text.splitlines()
    src.meta["sheet"] = Path(sheets[0]).stem


def _parse_csv(path: Path, src: SourceFile, fmt: str) -> None:
    text, enc = read_text(path)
    src.encoding = enc
    src.text = text[:MAX_PARSE_CHARS]
    src.lines = src.text.splitlines()
    src.line_count = len(src.lines)
    sample = "\n".join(src.lines[:10])
    delimiter = "\t" if fmt == "tsv" else ","
    if fmt == "csv":
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(src.text), delimiter=delimiter)
    rows = list(reader)
    if not rows:
        raise ValueError("CSV 为空")
    header = [h.strip().lstrip("\ufeff") for h in rows[0]]
    if not any(header):
        raise ValueError("CSV 表头为空")
    for offset, row in enumerate(rows[1:], start=2):
        if not any(str(c).strip() for c in row):
            continue
        record: dict = {}
        for i, col in enumerate(header):
            record[col or f"列{i + 1}"] = row[i] if i < len(row) else ""
        record["__line__"] = offset
        if len(row) != len(header):
            src.meta.setdefault("bad_rows", []).append(offset)
        src.rows.append(record)
    src.meta["delimiter"] = "TAB" if delimiter == "\t" else delimiter
    src.meta["columns"] = header


def _parse_json(path: Path, src: SourceFile) -> None:
    text, enc = read_text(path)
    src.encoding = enc
    data = json.loads(text)
    if isinstance(data, dict):
        for key in ("records", "rows", "data", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if isinstance(data, list) and data and isinstance(data[0], dict):
        for i, item in enumerate(data, start=1):
            record = {str(k): v for k, v in item.items()}
            record["__line__"] = i
            src.rows.append(record)
    src.text = json.dumps(data, ensure_ascii=False, indent=2)[:MAX_PARSE_CHARS]
    src.lines = src.text.splitlines()
    src.encoding = enc


def parse_file(path: Path, source_id: str) -> SourceFile:
    fmt = path.suffix.lower().lstrip(".")
    size = path.stat().st_size
    src = SourceFile(
        id=source_id, name=path.name, path=str(path), fmt=fmt, kind="doc",
        size=size, sha256=sha256_file(path),
    )
    if size > MAX_FILE_BYTES:
        src.status, src.error = "error", f"文件超过 {MAX_FILE_BYTES // 1024 // 1024}MB 上限"
        return src
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        src.status, src.error = "error", f"暂不解析 {fmt or '未知'} 格式，请转成 CSV/TXT/DOCX"
        return src
    try:
        if fmt in {"csv", "tsv"}:
            _parse_csv(path, src, fmt)
        elif fmt in {"txt", "md", "markdown", "log"}:
            text, enc = read_text(path)
            src.encoding = enc
            src.text = text[:MAX_PARSE_CHARS]
            src.lines = src.text.splitlines()
            src.line_count = len(src.lines)
        elif fmt == "json":
            _parse_json(path, src)
        elif fmt == "xlsx":
            _parse_xlsx(path, src)
        elif fmt == "docx":
            _parse_docx(path, src)
        else:
            raise ValueError(f"未实现的格式：{fmt}")
        if not src.text.strip() and not src.rows:
            raise ValueError("文件内容为空")
        src.kind = detect_kind(src.name, fmt, src.text, src.rows)
        if src.kind in {"notes", "policy", "doc"}:
            src.paragraphs = _paragraphs(src)
        if src.kind == "chat":
            _parse_chat(src)
        src.line_count = src.line_count or len(src.lines)
        return src
    except Exception as exc:  # a bad file must not kill the run
        src.status = "error"
        src.error = f"{type(exc).__name__}: {exc}"
        return src


def ingest_paths(paths: list[str], ctx: AgentContext) -> tuple[list[SourceFile], list[dict]]:
    """Parse paths, de-duplicate by sha256, and record concrete data issues."""
    sources: list[SourceFile] = []
    issues: list[dict] = []
    seen: dict[str, str] = {}
    for i, raw in enumerate(paths, start=1):
        path = Path(raw)
        if not path.exists():
            issues.append({"file": str(raw), "line": 0, "level": "error",
                           "message": "文件不存在，已跳过", "detail": ""})
            continue
        if path.is_dir():
            issues.append({"file": str(raw), "line": 0, "level": "error",
                           "message": "传入的是目录，已跳过", "detail": ""})
            continue
        src = parse_file(path, f"S{i:02d}")
        if src.sha256 in seen:
            src.status = "skipped"
            src.error = f"内容与 {seen[src.sha256]} 重复（sha256 相同），已跳过"
            sources.append(src)
            issues.append({"file": src.name, "line": 0, "level": "info",
                           "message": "重复文件已跳过", "detail": src.error})
            continue
        seen[src.sha256] = src.name
        sources.append(src)
        if src.status == "error":
            issues.append({"file": src.name, "line": 0, "level": "error",
                           "message": "解析失败，未纳入分析", "detail": src.error})
        elif src.encoding.startswith(("gb", "utf-16")):
            issues.append({"file": src.name, "line": 0, "level": "info",
                           "message": f"检测到 {src.encoding} 编码，已自动转码", "detail": ""})
        if src.meta.get("bad_rows"):
            issues.append({
                "file": src.name, "line": 0, "level": "warn",
                "message": f"{len(src.meta['bad_rows'])} 行列数与表头不一致",
                "detail": "行号：" + ", ".join(map(str, src.meta["bad_rows"][:10])),
            })
    return sources, issues
