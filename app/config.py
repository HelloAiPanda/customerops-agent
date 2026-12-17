"""Runtime configuration. Zero third-party dependencies."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
WEB_DIR = ROOT / "web"
SAMPLES_DIR = ROOT / "samples"
EVAL_DIR = ROOT / "eval"
RUNTIME_DIR = ROOT / "runtime"
UPLOAD_DIR = RUNTIME_DIR / "uploads"
RUN_DIR = RUNTIME_DIR / "runs"

MAX_FILE_BYTES = 8 * 1024 * 1024          # 单文件 8MB，演示环境足够
MAX_FILES = 20
MAX_PARSE_CHARS = 400_000                 # 单文件最多读取 40 万字符
MAX_STEPS = 16
TOOL_TIMEOUT_SECONDS = 8
TOOL_RETRIES = 2
RETRY_BACKOFF_SECONDS = 0.15

SUPPORTED_EXTENSIONS = {
    ".csv", ".tsv", ".txt", ".md", ".markdown", ".json",
    ".xlsx", ".docx", ".log",
}

# 可选的大模型增强。没有 Key 时自动使用确定性规则，演示不受影响。
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
LLM_BASE_URL = (
    os.getenv("LLM_BASE_URL")
    or os.getenv("OPENAI_BASE_URL")
    or "https://api.openai.com/v1"
).rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-4o-mini"
LLM_TIMEOUT_SECONDS = 25
LLM_MAX_MESSAGES = 24

# 业务口径：客服 SLA（分钟 / 小时）
SLA_MINUTES = {
    "黑金": {"first_response": 10, "resolve_hours": 24},
    "白金": {"first_response": 30, "resolve_hours": 48},
    "普通": {"first_response": 60, "resolve_hours": 72},
}
DEFAULT_SLA = {"first_response": 60, "resolve_hours": 72}

# 质检与风险口径
NEGATIVE_WORDS = [
    "投诉", "差评", "垃圾", "恶心", "失望", "气死", "无语", "骗子", "欺骗",
    "敷衍", "推诿", "不处理", "没人管", "太慢", "拖", "拒绝", "不给退",
    "过敏", "泛红", "刺痛", "瘙痒", "烂脸", "起疹", "红肿", "灼热", "皮炎",
    "破损", "漏液", "异味", "变质", "发错", "漏发", "少发", "没收到",
    "12315", "12378", "12345", "黑猫", "曝光", "媒体", "起诉", "律师",
    "市场监管局", "药监局", "小红书", "微博",
]
LEGAL_WORDS = [
    "12315", "12378", "12345", "黑猫投诉", "黑猫", "市场监管局", "市场监督",
    "药监局", "媒体", "曝光", "起诉", "法院", "律师", "记者", "消费者协会",
]
SYMPTOM_WORDS = [
    "过敏", "泛红", "发红", "刺痛", "瘙痒", "脸痒", "痒", "烂脸", "起疹", "红疹",
    "红肿", "灼热", "皮炎", "脱皮", "爆痘", "闷痘", "接触性皮炎", "小红点",
]
QUALITY_WORDS = ["异味", "变质", "漏液", "破损", "异物", "发霉", "味道不对"]

RISK_LABELS = {
    "product_safety": "产品安全",
    "legal_escalation": "舆情 / 监管升级",
    "privacy_leak": "个人信息泄露",
    "process_violation": "流程违规 / 隐瞒",
    "unauthorized_commitment": "越权承诺",
    "sla_breach": "服务时效",
    "churn_risk": "高价值客户流失",
    "refund_delay": "退款积压",
    "sentiment_spike": "负面情绪升温",
    "promotion_gap": "活动履约缺口",
    "service_capacity": "服务产能不足",
}

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
SEVERITY_LABELS = {"critical": "严重", "high": "高", "medium": "中", "low": "低"}


def ensure_dirs() -> None:
    for d in (RUNTIME_DIR, UPLOAD_DIR, RUN_DIR):
        d.mkdir(parents=True, exist_ok=True)


def llm_enabled() -> bool:
    return bool(LLM_API_KEY)
