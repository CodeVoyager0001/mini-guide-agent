"""OpenAI 兼容 Chat Completions 客户端（DashScope/Qwen）。

设计取舍：
- 只用标准库 urllib，保持零额外依赖（与参考项目 Go 版直接调 REST 同思路）
- 没配置 API Key 时 enabled() 为 False，上层自动降级到规则/模板
- chat_stream 消费上游 SSE，逐段产出文本，供下游再包成我们的 SSE 帧
"""

import json
import os
import logging
import urllib.error
import urllib.request

from .. import configcenter, token_budget
from ..config import settings


def endpoint():
    if (
        os.getenv("ALT_AI_BASE_URL")
        and os.getenv("ALT_AI_API_KEY")
        and configcenter.get("ai.active_provider") == "alternate"
    ):
        return os.environ["ALT_AI_BASE_URL"].rstrip("/"), os.environ["ALT_AI_API_KEY"]
    return settings.ai_base_url, settings.ai_api_key


def enabled() -> bool:
    return bool(endpoint()[1])


def prepare(payload):
    cap = configcenter.get_int("context.max_tokens", 8000)
    cost = token_budget.count(payload["model"], payload["messages"], payload.get("tools"))
    if cost + token_budget.RESERVE > cap:
        raise ValueError("context_limit")
    payload["max_tokens"] = token_budget.RESERVE


def record_usage(payload, data):
    stats = token_budget.calibrate(
        payload["model"], payload["messages"], payload.get("tools"), data.get("usage")
    )
    if stats:
        logging.getLogger(__name__).info("token_usage %s", json.dumps(stats))


def _post_chat(payload: dict) -> dict:
    prepare(payload)
    url, key = endpoint()
    request = urllib.request.Request(
        f"{url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=True).encode(),
        method="POST",
    )
    request.add_header("Content-Type", "application/json")
    request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(request, timeout=settings.ai_timeout_seconds) as response:
        data = json.loads(response.read().decode("utf-8"))
        record_usage(payload, data)
        return data


def _loads_json(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[len("json") :]
    return json.loads(text)


def chat_json(system: str, user: str, model: str | None = None) -> dict:
    """要求模型输出 JSON 对象（意图路由用）。部分网关不支持 response_format，失败后重试。"""
    base_payload = {
        "model": model or configcenter.get("ai.planner_model", settings.ai_small_model),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
    }
    try:
        data = _post_chat({**base_payload, "response_format": {"type": "json_object"}})
    except urllib.error.HTTPError:
        data = _post_chat(base_payload)
    content = data["choices"][0]["message"]["content"]
    return _loads_json(content)


def chat_tools(
    messages: list[dict],
    tools_schema: list[dict],
    model: str | None = None,
    temperature: float = 0.0,
) -> dict:
    """原生 Function Calling：返回 assistant message（可能含 tool_calls）。"""
    payload = {
        "model": model or configcenter.get("ai.planner_model", settings.ai_small_model),
        "messages": messages,
        "tools": tools_schema,
        "tool_choice": "auto",
        "temperature": temperature,
    }
    data = _post_chat(payload)
    return data["choices"][0]["message"]


def _iter_stream(response, payload=None):
    for raw_line in response:
        line = raw_line.decode("utf-8").strip()
        if not line.startswith("data:"):
            continue
        chunk = line[len("data:") :].strip()
        if chunk == "[DONE]":
            break
        try:
            event = json.loads(chunk)
            if payload and event.get("usage"):
                record_usage(payload, event)
            delta = event["choices"][0]["delta"].get("content")
        except (KeyError, IndexError, json.JSONDecodeError):
            continue
        if delta:
            yield delta


def stream_messages(
    messages: list[dict], model: str | None = None, temperature: float = 0.4
):
    payload = {
        "model": model or configcenter.get("ai.chat_model", settings.ai_large_model),
        "messages": messages,
        "temperature": temperature,
        "stream": True,
    }
    prepare(payload)
    if os.getenv("LLM_STREAM_USAGE", "1") == "1":
        payload["stream_options"] = {"include_usage": True}
    url, key = endpoint()
    request = urllib.request.Request(
        f"{url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=True).encode(),
        method="POST",
    )
    request.add_header("Content-Type", "application/json")
    request.add_header("Authorization", f"Bearer {key}")
    try:
        response = urllib.request.urlopen(request, timeout=settings.ai_timeout_seconds)
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 422) or "stream_options" not in payload:
            raise
        exc.close()
        payload.pop("stream_options")
        request.data = json.dumps(payload, ensure_ascii=True).encode()
        response = urllib.request.urlopen(request, timeout=settings.ai_timeout_seconds)
    with response:
        yield from _iter_stream(response, payload)


def chat_stream(system: str, user: str, model: str | None = None):
    """逐段产出模型输出文本（单轮 system+user 的便捷包装）。"""
    yield from stream_messages(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        model=model,
    )
