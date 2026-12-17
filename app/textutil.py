"""Text helpers: encoding fallback, dates, numbers, Chinese BM25.

No jieba on purpose: the whole demo must run on a clean Python install.
For Chinese retrieval we use character bigrams, which are strong enough for
short policy clauses and keep the dependency surface at zero.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

_DATE_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d",
    "%Y年%m月%d日 %H:%M",
    "%Y年%m月%d日",
]


def read_text(path: Path) -> tuple[str, str]:
    """Read a text file with encoding fallback. Returns (text, encoding)."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def clip(text: str, limit: int = 240) -> str:
    text = normalize_ws(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    value = str(value).strip().replace("T", " ")
    value = value.split("+")[0].strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def to_int(value, default: int | None = None) -> int | None:
    try:
        if value is None or str(value).strip() == "":
            return default
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def to_float(value, default: float | None = None) -> float | None:
    try:
        if value is None or str(value).strip() == "":
            return default
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def pct(part: int | float, total: int | float, digits: int = 1) -> float:
    if not total:
        return 0.0
    return round(100.0 * part / total, digits)


def fmt_dt(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""


def escape_md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def md_link_label(text: str) -> str:
    return text.replace("[", "［").replace("]", "］")


# ---------------------------------------------------------------- BM25 (char bigram)

def tokenize(text: str) -> list[str]:
    text = re.sub(r"\s+", "", (text or "").lower())
    if not text:
        return []
    tokens = list(text)  # unigrams preserve recall for short queries
    tokens += [text[i:i + 2] for i in range(len(text) - 1)]
    return tokens


class BM25Index:
    """Small in-memory BM25. Documents are dicts with a ``text`` field."""

    def __init__(self, docs: list[dict], k1: float = 1.5, b: float = 0.75):
        self.docs = docs
        self.k1 = k1
        self.b = b
        self.tfs: list[Counter] = []
        self.lengths: list[int] = []
        self.df: Counter = Counter()
        for doc in docs:
            tokens = tokenize(doc.get("text", ""))
            tf = Counter(tokens)
            self.tfs.append(tf)
            self.lengths.append(len(tokens))
            self.df.update(tf.keys())
        self.n = len(docs)
        self.avg_len = (sum(self.lengths) / self.n) if self.n else 0.0

    def search(self, query: str, top_k: int = 3) -> list[tuple[dict, float]]:
        if not self.docs:
            return []
        q_tokens = tokenize(query)
        if not q_tokens:
            return []
        q_set = set(q_tokens)
        scored: list[tuple[dict, float]] = []
        for idx, doc in enumerate(self.docs):
            tf = self.tfs[idx]
            dl = self.lengths[idx] or 1
            score = 0.0
            for token in q_set:
                freq = tf.get(token, 0)
                if not freq:
                    continue
                df = self.df.get(token, 0)
                idf = math.log(1 + (self.n - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (1 - self.b + self.b * dl / (self.avg_len or 1))
                score += idf * (freq * (self.k1 + 1)) / denom
            if score > 0:
                scored.append((doc, round(score, 4)))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]


# ---------------------------------------------------------------- source snippets

def find_line(text: str, quote: str) -> int:
    """Return a 1-based line number for a quote, or 0 if absent."""
    if not quote:
        return 0
    needle = normalize_ws(quote)
    for i, line in enumerate(text.splitlines(), start=1):
        if needle and needle in normalize_ws(line):
            return i
    if needle and needle in normalize_ws(text):
        return 1
    return 0


def context_around(text: str, line: int, radius: int = 1) -> str:
    lines = text.splitlines()
    if not 1 <= line <= len(lines):
        return ""
    start = max(0, line - 1 - radius)
    end = min(len(lines), line + radius)
    return "\n".join(lines[start:end])
