import time

import pytest

from app.agent import tool_gateway, tool_schemas, tools


class FakeTrace:
    def __init__(self):
        self.events = []

    def write(self, stage, event_type, **payload):
        self.events.append((stage, event_type, payload))


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):
    monkeypatch.setattr(tool_gateway.configcenter, "get_int", lambda key, default: default)
    monkeypatch.setattr(tool_gateway.redis_state, "get_json", lambda key: None)
    monkeypatch.setattr(tool_gateway.redis_state, "set_json", lambda key, value, ttl=60: None)


def _ok(value):
    return tools.ToolResult(True, value)


def test_schemas_for_intent_filters_by_policy():
    names = [schema["function"]["name"] for schema in tool_schemas.schemas_for_intent("guide")]
    assert names == ["search_products", "get_product"]


def test_policy_denied_does_not_execute():
    trace = FakeTrace()
    called = {"n": 0}

    def runner():
        called["n"] += 1
        return _ok({})

    result = tool_gateway.call(
        db=None,
        trace=trace,
        intent="knowledge_qa",
        name="search_products",
        cache_params={},
        runner=runner,
    )
    assert result.ok is False
    assert result.data["error"]["code"] == "policy_denied"
    assert called["n"] == 0


def test_readonly_tool_retries_transient_error():
    trace = FakeTrace()
    attempts = {"n": 0}

    def runner():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionError("boom")
        return _ok({"items": []})

    result = tool_gateway.call(
        db=None,
        trace=trace,
        intent="guide",
        name="search_products",
        cache_params={"category": "运动鞋服"},
        runner=runner,
    )
    assert result.ok is True
    assert attempts["n"] == 2
    assert any(event == "retry" for _, event, _ in trace.events)


def test_write_tool_is_never_retried():
    trace = FakeTrace()
    attempts = {"n": 0}

    def runner():
        attempts["n"] += 1
        raise ConnectionError("boom")

    result = tool_gateway.call(
        db=None,
        trace=trace,
        intent="add_to_cart",
        name="add_to_cart",
        cache_params={"product_id": "p1"},
        runner=runner,
    )
    assert result.ok is False
    assert result.data["error"]["code"] == "tool_unavailable"
    assert attempts["n"] == 1


def test_timeout_returns_structured_error(monkeypatch):
    trace = FakeTrace()
    monkeypatch.setattr(
        tool_gateway.configcenter,
        "get_int",
        lambda key, default: 0.05 if key == "tool.timeout_seconds" else default,
    )

    def runner():
        time.sleep(0.3)
        return _ok({})

    result = tool_gateway.call(
        db=None,
        trace=trace,
        intent="guide",
        name="search_products",
        cache_params={"q": 1},
        runner=runner,
    )
    assert result.ok is False
    assert result.data["error"]["code"] == "tool_timeout"
    assert result.data["error"]["retryable"] is True
    assert any(event == "timeout" for _, event, _ in trace.events)


def test_cache_hit_skips_runner(monkeypatch):
    trace = FakeTrace()
    monkeypatch.setattr(
        tool_gateway.redis_state, "get_json", lambda key: {"items": [{"name": "cached"}]}
    )
    called = {"n": 0}

    def runner():
        called["n"] += 1
        return _ok({"items": []})

    result = tool_gateway.call(
        db=None,
        trace=trace,
        intent="guide",
        name="search_products",
        cache_params={"category": "x"},
        runner=runner,
    )
    assert result.ok is True
    assert result.data["items"][0]["name"] == "cached"
    assert called["n"] == 0
    assert any(event == "hit" for _, event, _ in trace.events)
