"""OpenAI 兼容 Chat Completions 客户端（DashScope/Qwen）。

设计取舍：
- 只用标准库 urllib，保持零额外依赖（与参考项目 Go 版直接调 REST 同思路）
- 没配置 API Key 时 enabled() 为 False，上层自动降级到规则/模板
- chat_stream 消费上游 SSE，逐段产出文本，供下游再包成我们的 SSE 帧
"""

import json
import os
import time
from contextvars import ContextVar, copy_context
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
    cost = token_budget.count(
        payload["model"], payload["messages"], payload.get("tools")
    )
    if cost + token_budget.RESERVE > cap:
        raise ValueError("context_limit")
    payload["max_tokens"] = token_budget.RESERVE


_stage = ContextVar("llm_stage", default=("other", None))


def measured(trace, stage, func, *args):
    # Keep the observer local to this invocation even when the SSE iterator
    # resumes on a different worker thread.
    ctx = copy_context()
    ctx.run(_stage.set, (stage, trace))
    result = ctx.run(func, *args)
    if hasattr(result, "__next__"):
        return iter(lambda: ctx.run(next, result, None), None)
    return result


def record_usage(payload, data, started=None, first=None):
    usage = data.get("usage") or {}
    stats = token_budget.calibrate(
        payload["model"], payload["messages"], payload.get("tools"), usage
    ) or {"model": payload["model"]}
    details = (
        usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    )
    cached = details.get(
        "cached_tokens",
        usage.get("cached_tokens", usage.get("prompt_cache_hit_tokens")),
    )
    stage, trace = _stage.get()
    stats.update(
        cached_tokens=cached,
        ttft_ms=first,
        duration_ms=round((time.monotonic() - started) * 1000, 2)
        if started is not None
        else None,
        streaming=bool(payload.get("stream")),
    )
    logging.getLogger(__name__).info(
        "token_usage %s", json.dumps(dict(stats, stage=stage))
    )
    if trace is not None:
        trace.write(stage, "token_usage", **stats)


def _post_chat(payload: dict) -> dict:
    if (
        _stage.get()[0] in ("planner", "fc")
        and os.getenv("LLM_STAGE_STREAM", "1") == "1"
    ):
        try:
            return _collect(payload)
        except urllib.error.HTTPError as exc:
            if exc.code not in (400, 422):
                raise
            exc.close()
    started = time.monotonic()
    prepare(payload)
    url, key = endpoint()
    request = urllib.request.Request(
        f"{url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=True).encode(),
        method="POST",
    )
    request.add_header("Content-Type", "application/json")
    request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(
        request, timeout=settings.ai_timeout_seconds
    ) as response:
        data = json.loads(response.read().decode("utf-8"))
        record_usage(payload, data, started)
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


def _deltas(response, payload=None, started=None):
    started = time.monotonic() if started is None else started
    first = None
    usage = {}
    try:
        for raw_line in response:
            line = raw_line.decode("utf-8").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[len("data:") :].strip()
            if chunk == "[DONE]":
                break
            try:
                event = json.loads(chunk)
                if event.get("usage"):
                    usage = event["usage"]
                delta = event["choices"][0]["delta"]
            except (KeyError, IndexError, json.JSONDecodeError):
                continue
            if delta.get("content") or delta.get("tool_calls"):
                if first is None:
                    first = round((time.monotonic() - started) * 1000, 2)
                yield delta
    finally:
        if payload:
            record_usage(payload, {"usage": usage}, started, first)


def _iter_stream(response, payload=None, started=None):
    for delta in _deltas(response, payload, started):
        if delta.get("content"):
            yield delta["content"]


def _collect(payload):
    # Reassemble OpenAI streaming JSON / function calls by tool index.
    text = []
    calls = {}
    for delta in _request_stream({**payload, "stream": True}, structured=True):
        if delta.get("content"):
            text.append(delta["content"])
        for part in delta.get("tool_calls") or []:
            call = calls.setdefault(
                part.get("index", 0),
                {
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                },
            )
            call["id"] += part.get("id") or ""
            for field in ("name", "arguments"):
                call["function"][field] += (part.get("function") or {}).get(field) or ""
    message = {"role": "assistant", "content": "".join(text)}
    if calls:
        message["tool_calls"] = [calls[k] for k in sorted(calls)]
    return {"choices": [{"message": message}]}


def stream_messages(
    messages: list[dict], model: str | None = None, temperature: float = 0.4
):
    yield from _request_stream(
        {
            "model": model
            or configcenter.get("ai.chat_model", settings.ai_large_model),
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
    )


def _request_stream(payload, structured=False):
    started = time.monotonic()
    prepare(payload)
    stage = _stage.get()[0]
    setting = "LLM_ANSWER_THINKING" if stage == "answer" else "LLM_PLANNER_THINKING"
    if (
        stage in ("planner", "fc", "answer")
        and payload["model"].lower().startswith(("qwen3.5", "qwen3.6"))
        and os.getenv(setting, "0") == "0"
    ):
        payload["enable_thinking"] = False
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
    while True:
        try:
            response = urllib.request.urlopen(
                request, timeout=settings.ai_timeout_seconds
            )
            break
        except urllib.error.HTTPError as exc:
            optional = next(
                (
                    key
                    for key in ("enable_thinking", "stream_options")
                    if key in payload
                ),
                None,
            )
            if exc.code not in (400, 422) or not optional:
                raise
            exc.close()
            payload.pop(optional)
            request.data = json.dumps(payload, ensure_ascii=True).encode()
    with response:
        yield from (_deltas if structured else _iter_stream)(response, payload, started)


def chat_stream(system: str, user: str, model: str | None = None):
    """逐段产出模型输出文本（单轮 system+user 的便捷包装）。"""
    yield from stream_messages(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        model=model,
    )
