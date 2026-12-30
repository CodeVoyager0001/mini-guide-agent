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


def test_negative_ops_and_grounding():
    state = {"negative": ["白色", "黑色"]}

    def excluded(q, extraction=None):
        return task_state.resolve(
            q, state, Plan("guide", extraction=extraction or {})
        ).get("negative", [])

    assert task_state.operations("白色还是不行", state) == [("KEEP", "白色")]
    assert excluded("白色还是不行") == excluded("白色怎么样") == state["negative"]
    assert excluded("不能接受白色") == state["negative"]
    assert excluded("白色也可以了，排除红色") == ["黑色", "红色"]
    assert excluded("取消排除白色") == ["黑色"]
    assert excluded("清空排除，排除蓝色") == ["蓝色"]
    assert excluded(
        "请避开红色",
        {
            "operations": [
                {"op": "ADD", "value": "红色", "quote": "避开红色"},
                {"op": "REMOVE", "value": "黑色", "quote": "接受黑色"},
            ]
        },
    ) == ["白色", "黑色", "红色"]
    assert (
        excluded("白色还是不行", {"operations": [{"op": "CLEAR"}]}) == state["negative"]
    )


def test_scoped_extraction():
    q = "同事要3000元的手机，当前选500元的跑鞋"
    plan = Plan("guide", budget=3000, extraction={"focus": "当前选500元的跑鞋"})
    focus = task_state.focus(q, plan)
    assert task_state.resolve(focus, {}, plan) == {
        "budget": 500,
        "family": "鞋",
        "shoe_types": ["跑鞋"],
        "category": "运动鞋服",
    }
    assert task_state.focus(q, Plan("guide", extraction={"focus": "7000元电脑"})) == q
    assert (
        task_state.focus("同事想买手机，我自己要跑鞋，白色还是不行", Plan("guide"))
        == "我自己要跑鞋，白色还是不行"
    )
    assert task_state.focus("朋友要手机，我自己想买鞋", Plan("guide")) == "我自己想买鞋"


def test_semantic_excerpt_and_omission():
    tail = "但拆封后不支持退货。"
    text = "支持七天退货。" + "商品包装说明。" * 80 + tail
    excerpt = tb.slim({"chunk_id": "c", "text": text}, 2)["text"]
    assert (
        len(excerpt) <= 96
        and excerpt.startswith("支持七天退货。")
        and excerpt.endswith(tail)
    )
    large = "支持退款。但" + "特别说明" * 150 + "不适用。"
    assert tb.slim({"chunk_id": "c", "text": large}, 2)["text"] == large
    assert (
        json.loads(tb.tool_payload({"chunk_id": "c", "text": large}, 100))["status"]
        == "tool_payload_omitted"
    )


@pytest.mark.parametrize(
    "row",
    [
        {"product_id": "小", "name": "字" * 4500},
        {"unknown": {"field": "大" * 5000}},
        [{"chunk_id": "x", "text": "长" * 5000}],
        {"product_id": "a", "extra": "大" * 9000, "price": 99},
    ],
)
def test_exact_tool_limit(row):
    result = tb.tool_payload(row)
    assert len(result) <= 3500 and json.loads(result)
    assert len(tb.tool_payload(row, 2)) <= 2


def test_measure_streams(monkeypatch):
    from types import SimpleNamespace

    events = []
    trace = SimpleNamespace(
        write=lambda stage, kind, **stats: events.append((stage, kind, stats))
    )

    def fake(payload, structured):
        lines = [
            {"choices": [{"delta": {"role": "assistant"}}]},
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "x",
                                    "function": {"name": "search", "arguments": "{"},
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [{"index": 0, "function": {"arguments": "}"}}]
                        }
                    }
                ]
            },
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 20,
                    "prompt_tokens_details": {"cached_tokens": 12},
                },
            },
        ]
        yield from llm._deltas(
            [("data: " + json.dumps(x)).encode() for x in lines], payload
        )

    monkeypatch.setattr(llm, "_request_stream", fake)
    p = {"model": "stats-only", "messages": []}
    message = llm.measured(trace, "fc", llm._collect, p)["choices"][0]["message"]
    assert message["tool_calls"][0]["function"]["arguments"] == "{}"
    assert events[0][:2] == ("fc", "token_usage")
    assert events[0][2]["cached_tokens"] == 12
    assert 0 <= events[0][2]["ttft_ms"] <= events[0][2]["duration_ms"]
    llm.measured(trace, "planner", llm.record_usage, p, {"usage": {}})
    assert events[-1][2]["ttft_ms"] is None and events[-1][2]["cached_tokens"] is None
    assert llm._stage.get() == ("other", None)
