import threading
import time

import pytest

from app.agent import tool_schemas, reflection
from app.agent.loop_detector import LoopDetector
from app.agent.scheduler import Node, Result, run
from scripts import mcp_server


def test_normalization_cycles_and_eviction():
    d = LoopDetector(window=4)
    assert not d.request("a", {"keywords": ["y", " x"], "budget": 120.0})
    assert d.request("a", {"budget": 120, "keywords": ["x", "y"]}) == "repeat"
    d = LoopDetector(window=6)
    for name in "abcab":
        assert not d.request(name, {})
    assert d.request("c", {}) == "cycle_3"
    for name in "defghi":
        assert not d.request(name, {})
    assert len(d.calls) == 6 and not d.request("a", {})


def test_progress_observations_are_bounded():
    d = LoopDetector(window=3)
    rows = [{"product_id": "1"}, {"product_id": "2"}]
    assert not d.observe("p", rows)
    assert not d.observe("p", rows[::-1])
    assert d.observe("p", rows) == "no_progress"
    assert not d.observe("p", [{"product_id": "3"}])
    for x in "ab":
        assert not d.observe(x, [], "timeout")
    assert d.observe("c", [], "invalid") == "consecutive_errors"
    assert len(d.observations) == 3


@pytest.mark.parametrize(
    "name,args",
    [
        ("search_products", {"budget": True}),
        ("search_products", {"budget": float("nan")}),
        ("search_products", {"budget": float("inf")}),
        ("search_products", {"budget": "10"}),
        ("search_products", {"query": " "}),
        ("search_products", {"keywords": ["a"] * 9}),
        ("search_products", {"keywords": ["a", 3]}),
        ("search_products", {"account_id": "someone"}),
        ("search_knowledge", {"query": "鞋", "top_k": True}),
        ("search_knowledge", {"query": "鞋", "top_k": 10000}),
        ("get_product", {}),
        ("get_product", {"product_id": "  "}),
        ("add_to_cart", {"product_id": "x", "quantity": -1}),
        ("add_to_cart", {"product_id": "x", "quantity": 1.0}),
        ("unknown", {}),
        ("search_by_image", []),
    ],
)
def test_strict_contracts(name, args):
    with pytest.raises(tool_schemas.InvalidArguments):
        tool_schemas.validate(name, args)


def test_mcp_rejects_invalid_calls_before_db(monkeypatch):
    monkeypatch.setattr(mcp_server, "SessionLocal", lambda: pytest.fail("db touched"))
    for name, args in [
        ("search_products", []),
        ("search_products", {"budget": "7"}),
        ("search_knowledge", {"query": "x", "top_k": False}),
        ("add_to_cart", {}),
    ]:
        response = mcp_server.handle(
            {
                "method": "tools/call",
                "id": 1,
                "params": {"name": name, "arguments": args},
            }
        )
        assert response["result"]["isError"]
    for tool in mcp_server.TOOLS:
        assert (
            tool["inputSchema"]
            == tool_schemas.SCHEMAS[tool["name"]]["function"]["parameters"]
        )
        assert tool["inputSchema"]["additionalProperties"] is False
    with pytest.raises(tool_schemas.InvalidArguments, match="duplicate_key"):
        tool_schemas.validate(
            "search_products", '{"budget":10,"budget":20}', encoded=True
        )


def test_dag_diamond_is_parallel_and_stable():
    barrier = threading.Barrier(2, timeout=2)
    seen = []

    def execute(node, args):
        if node.key in ("b", "c"):
            barrier.wait()
        seen.append(node.key)
        return Result({"value": args["v"]})

    def child(key):
        return Node(
            key,
            "search_knowledge",
            {},
            ("a",),
            bind=lambda up: {"v": up["a"]["value"] + 1},
        )

    nodes = [
        Node(
            "end",
            "get_product",
            {},
            ("b", "c"),
            bind=lambda up: {"v": sum(x["value"] for x in up.values())},
        ),
        child("b"),
        child("c"),
        Node("a", "search_products", {"v": 1}),
    ]
    results = run(nodes, execute, workers=2)
    assert list(results) == ["end", "b", "c", "a"]
    assert seen[0] == "a" and seen[-1] == "end"
    assert results["end"].data == {"value": 4}


@pytest.mark.parametrize(
    "graph",
    [
        [Node("a", "search_products", {}, ("a",))],
        [
            Node("a", "search_products", {}, ("b",)),
            Node("b", "get_product", {}, ("a",)),
        ],
        [Node("a", "search_products", {}, ("missing",))],
        [Node("a", "get_product", {}), Node("a", "get_product", {})],
        [Node("a", "add_to_cart", {})],
    ],
)
def test_bad_graph_cannot_start(graph):
    with pytest.raises(ValueError):
        run(graph, lambda *args: pytest.fail("execution started"))


def test_dag_failure_deadline_and_cancel():
    def execute(node, args):
        if node.key == "a":
            raise LookupError("broken")
        return Result({"ok": True})

    nodes = [
        Node("a", "search_products", {}),
        Node("b", "get_product", {}, ("a",)),
        Node("c", "search_knowledge", {}),
    ]
    result = run(nodes, execute)
    assert result["b"].error == "dependency_failed" and result["c"].data["ok"]

    def slow(*_):
        time.sleep(0.1)
        return Result()

    assert run(nodes, slow, timeout=0.01)["a"].error == "deadline"

    def cancel():
        raise InterruptedError

    with pytest.raises(InterruptedError):
        run(nodes, execute, check=cancel)


def test_strategy_probe_rollback_and_evidence_gate():
    positive = {"decision": "recovered", "strategy": "baseline"}
    guarded = {"strategy": "guarded", "decision": "keep"}
    assert reflection.strategy([positive]) == "baseline"
    assert reflection.strategy([positive, positive]) == "guarded"
    assert reflection.strategy([guarded, guarded]) == "probe"
    assert (
        reflection.strategy([{"decision": "rollback", "strategy": "guarded"}, positive])
        == "baseline"
    )
    assert not reflection.eligible(
        [
            {"product_id": "a", "price": 9, "stock": 0},
            {"product_id": "b", "price": 50, "stock": 1},
            {"product_id": "c", "price": 1, "stock": 1},
        ],
        {"budget": 20, "product_ids": ["a", "b"]},
    )
