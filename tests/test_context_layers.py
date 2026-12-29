import json

from tokenizers import Tokenizer, models, pre_tokenizers
from app import token_budget as tb
from app.agent import llm, task_state
from app.agent.planner import Plan
import pytest


def pack(**kw):
    opts = dict(
        system="规则",
        question="选鞋",
        history=[],
        preferences=[],
        evidence=[],
        max_tokens=500,
        output_reserve=50,
    )
    return tb.fit_context(**{**opts, **kw})


def test_priority_and_compression():
    original = {
        "product_id": "a",
        "name": "鞋",
        "price": 88,
        "stock": 3,
        "description": "长" * 2000,
    }
    r = pack(
        evidence=[original],
        task={"budget": 100},
        preferences=[["like", "轻"]],
        history=[{"content": "闲聊" * 700}],
    )
    assert r.compressed == 1 and "description" not in r.evidence[0]
    assert r.evidence[0]["price"] == 88 and len(original["description"]) == 2000
    assert r.task == {"budget": 100}
    r = pack(preferences=["软偏好"], history=[{"content": "旧" * 700}])
    assert not r.history and r.preferences == ["软偏好"]
    assert "长期偏好" in r.render("选鞋")


def test_stable_order_and_mandatory_reference():
    rows = [dict(product_id=k, name=k * 150, score=1) for k in "甲乙丙"]
    assert [x["product_id"] for x in pack(evidence=rows).evidence] == ["甲", "乙"]
    r = pack(evidence=rows, task={"product_ids": ["丙"]})
    assert [x["product_id"] for x in r.evidence] == ["甲", "丙"]
    assert pack(question="长" * 1000).overflow == "P0"
    assert pack(task={"product_ids": ["大" * 1000]}).overflow == "P1"
    assert pack(tools=[{"description": "长" * 1000}]).overflow == "P0"


def test_task_resets():
    state = task_state.resolve("推荐500元以内的跑鞋", {}, Plan("guide"))
    assert task_state.resolve("再推荐跑鞋", state, Plan("guide"))["budget"] == 500
    assert task_state.resolve("换成800", state, Plan("guide"))["budget"] == 800
    for q in ("预算不限", "重置条件", "换成手机", "这次帮朋友挑跑鞋"):
        assert "budget" not in task_state.resolve(q, state, Plan("guide"))
    assert task_state.resolve("换成42码", state, Plan("guide"))["budget"] == 500


def test_matching_tokenizer_and_calibration(monkeypatch, tmp_path):
    tok = Tokenizer(models.WordLevel({"<unk>": 0}, unk_token="<unk>"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    path = tmp_path / "tokenizer.json"
    tok.save(str(path))
    model = "matching-test"
    monkeypatch.setenv("MODEL_TOKENIZERS", json.dumps({model: str(path)}))
    msgs = tb.messages("说明", "内容")
    assert tb.raw_count(model, msgs) == len(tok.encode(tb.dump({"messages": msgs})).ids)
    assert tb.tokenizer("unmatched") is None
    raw = tb.raw_count(model, msgs)
    payload = {"model": model, "messages": msgs}
    usage = json.dumps(
        {"choices": [], "usage": {"prompt_tokens": raw * 2, "completion_tokens": 5}}
    )
    lines = [
        b'data: {"choices":[{"delta":{"content":"ok"}}]}',
        ("data: " + usage).encode(),
        b"data: [DONE]",
    ]
    assert list(llm._iter_stream(lines, payload)) == ["ok"]
    assert tb.count(model, msgs) == 2 * raw
    assert tb.factor(model, [{"name": "tool"}]) == 1
    assert tb.calibrate(model, msgs, None, {}) is None
    tb.tokenizer.cache_clear()


def test_outbound_guard(monkeypatch):
    monkeypatch.setattr(llm.configcenter, "get_int", lambda *a: 1200)
    payload = {"model": "demo", "messages": tb.messages("s", "q")}
    llm.prepare(payload)
    assert payload["max_tokens"] == tb.RESERVE
    with pytest.raises(ValueError, match="context_limit"):
        llm.prepare({**payload, "tools": [{"description": "大" * 1000}]})
