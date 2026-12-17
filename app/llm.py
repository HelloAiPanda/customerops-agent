"""Optional LLM adapter (OpenAI-compatible HTTP API).

The LLM is deliberately kept at the *candidate generation* boundary:
it may propose claims, but a claim is only accepted when its quote is found
verbatim in the source line. Numbers in the report are computed by Python.
This is the main anti-hallucination design of the demo.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .config import (
    LLM_API_KEY, LLM_BASE_URL, LLM_MAX_MESSAGES, LLM_MODEL, LLM_TIMEOUT_SECONDS,
)


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, api_key: str = "", base_url: str = "", model: str = ""):
        self.api_key = api_key or LLM_API_KEY
        self.base_url = (base_url or LLM_BASE_URL).rstrip("/")
        self.model = model or LLM_MODEL

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def chat_json(self, system: str, user: str, timeout: int = LLM_TIMEOUT_SECONDS) -> dict:
        if not self.enabled:
            raise LLMError("未配置 LLM_API_KEY")
        body = json.dumps({
            "model": self.model,
            "temperature": 0,
            "max_tokens": 1200,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise LLMError(f"LLM 调用失败：{type(exc).__name__}: {exc}") from exc
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("LLM 返回结构异常") from exc
        content = content.strip()
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise LLMError(f"LLM 未返回合法 JSON：{content[:120]}") from exc
        return data if isinstance(data, dict) else {"claims": data}

    def extract_claims(self, messages: list[dict]) -> dict:
        """messages: [{id, speaker, role, text}] -> {claims: [...]}."""
        system = (
            "你是客服质检助手。只抽取消息中客服人员明确做出的承诺或赔付表述。"
            "必须逐字引用原文 quote，不得改写、概括或推断。"
            "如果消息是客户诉求、假设或转述，actor 标为 customer/reported；"
            "无法确认时不要输出。只输出 JSON："
            '{"claims":[{"id":"消息id","type":"cash|coupon|refund|other",'
            '"actor":"staff|customer|reported","amount":整数或null,'
            '"quote":"原文逐字片段"}]}'
        )
        user = json.dumps({"messages": messages[:LLM_MAX_MESSAGES]}, ensure_ascii=False)
        return self.chat_json(system, user)


def get_llm(ctx) -> LLMClient:
    override = ctx.options.get("llm_client")
    if override is not None:
        return override
    return LLMClient()
