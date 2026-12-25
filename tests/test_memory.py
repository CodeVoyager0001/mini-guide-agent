from app.agent import memory
from app.models import AgentRun


def test_match_ordinal_words():
    assert memory.match_ordinal("把第一个加入购物车") == 0
    assert memory.match_ordinal("我要第二个") == 1
    assert memory.match_ordinal("第三个呢") == 2
    assert memory.match_ordinal("就它吧") == 0
    assert memory.match_ordinal("随便聊聊") is None


def test_last_products_from_guide_run(db):
    run = AgentRun(
        id="run_test", session_id="sess_1", account_id="acct_1", trace_id="trace_1",
        status="succeeded", intent="guide", reply="",
        reply_blocks=[{"type": "product_cards", "items": [
            {"product_id": "p1", "name": "轻语 Run 3"}, {"product_id": "p2", "name": "云步"},
        ]}],
    )
    db.add(run)
    db.commit()
    items = memory.last_products(db, "sess_1")
    assert [item["product_id"] for item in items] == ["p1", "p2"]
    assert memory.last_products(db, "other_session") == []
