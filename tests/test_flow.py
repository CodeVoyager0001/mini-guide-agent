"""Cross-layer tests against a private SQLite database and the public HTTP API."""

import io
import json
from uuid import uuid4
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select

from app import commerce, configcenter, db, main, prompts, storage
from app.agent import llm
from app.models import SKU, KnowledgeDoc, Order, Product

BASE = "/api/v1"


class Shop:
    def __init__(self, client):
        self.client = client
        self.headers = {}
        for role in ("demo", "user", "merchant", "admin"):
            result = client.post(
                BASE + "/auth/login", json={"username": role, "password": role + "123456"}
            ).raise_for_status()
            self.headers[role] = {"Authorization": "Bearer " + result.json()["token"]}

    def call(self, path, data=None, *, as_user="demo", method=None, status=200, **kwargs):
        response = self.client.request(
            method or ("GET" if data is None else "POST"),
            BASE + path,
            json=data,
            headers={**self.headers[as_user], **kwargs.pop("headers", {})},
            **kwargs,
        )
        assert response.status_code == status, response.text
        return response.json()

    def send(self, sid, q, key="", **kwargs):
        r = self.client.post(
            BASE + f"/agent/sessions/{sid}/messages:stream",
            headers=self.headers["demo"],
            json=dict(content=q, client_message_id=key, **kwargs),
        ).raise_for_status()
        events = [json.loads(s[5:]) for s in r.text.splitlines() if s.startswith("data:")]
        assert events[0]["type"] == "message_start" and events[-1]["type"] == "message_end"
        assert all(e["type"] != "error" for e in events), events
        return events[-1]


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "test.db"))
    # Isolate the request window along with each temporary database.
    namespace = uuid4().hex
    allow_rate = main.redis_state.allow_rate
    monkeypatch.setattr(
        main.redis_state, "allow_rate", lambda key, limit: allow_rate(namespace + key, limit)
    )
    previous = db.engine
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(main, "engine", engine)
    db.SessionLocal.configure(bind=engine)
    monkeypatch.setattr(storage, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(storage, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(storage, "INDEX_FILE", tmp_path / "cache" / "index.json")
    # Use a lower cost factor only for ephemeral fixture passwords.
    monkeypatch.setattr("app.auth.bcrypt.gensalt", lambda: b"$2b$04$G98ch32n7L5inWrNasf48u")
    try:
        with TestClient(main.app) as client:
            yield Shop(client)
    finally:
        engine.dispose()
        db.SessionLocal.configure(bind=previous)
        configcenter._loaded = prompts._loaded = False
        configcenter._cache.clear()
        prompts._cache.clear()


def test_stream_to_checkout_and_replay(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    r = shop.send(sid, "给我推荐一双通勤鞋")
    pid = r["blocks"][0]["items"][0]["product_id"]
    shop.send(sid, "先不要把第一件加入购物车")
    shop.send(sid, "把第十件加到购物车")
    assert not shop.call("/cart")["items"]
    first = shop.send(sid, "把第一件加入购物车", "first")
    assert first["content"] == shop.send(sid, "把第一件加入购物车", "first")["content"]
    assert shop.call("/cart")["items"][0]["quantity"] == 1
    shop.call(
        f"/agent/sessions/{sid}/messages:stream",
        dict(content="换一件", client_message_id="first"),
        status=409,
    )
    shop.send(sid, "把购物车第一件改成2件")
    row = shop.call("/cart")["items"][0]
    assert (row["product_id"], row["quantity"]) == (pid, 2)
    shop.send(sid, "先别确认下单")
    assert not shop.call("/orders")["items"]
    order = shop.send(sid, "确认下单", "checkout")
    shop.send(sid, "确认下单", "checkout")
    result = shop.call("/orders")["items"]
    assert len(result) == 1 and result[0]["items"][0]["quantity"] == 2
    assert result[0]["order_id"] in shop.send(sid, "查看我的订单")["content"]
    assert not shop.call("/cart")["items"]
    info = shop.call("/agent/sessions/" + sid)
    assert len(info["runs"]) == len(info["messages"]) == 8
    rid = order["run_id"]
    trace = shop.call("/admin/agent/runs/" + rid + "/trace", as_user="admin")
    assert any(e["stage"] == "tool" for e in trace["items"])
    shop.call("/agent/sessions/" + sid, as_user="user", status=404)
    shop.call("/agent/sessions/" + sid + ":pin", {"pinned": True})
    shop.call("/agent/sessions/" + sid, method="DELETE")
    shop.call("/agent/sessions/" + sid, status=404)


def test_checkout_payment_fulfillment_review(shop):
    p = shop.call("/products?keyword=Run")["items"][0]
    pid = p["productId"]
    shop.call("/coupons/coupon_demo:claim", {})
    shop.call("/coupons/coupon_demo:claim", {}, status=400)
    shop.call("/cart/items", {"product_id": pid, "quantity": 2})
    shop.call("/cart/items", {"product_id": pid, "quantity": p["stock"]}, status=400)
    assert shop.call("/cart/discount-preview")["discount_amount"] == "50.00"
    headers = {"Idempotency-Key": "abc"}
    first = shop.call("/orders:checkout", {}, headers=headers)["items"][0]
    assert (
        shop.call("/orders:checkout", {}, headers=headers)["items"][0]["order_id"] == first["order_id"]
    )
    path = "/orders/" + first["order_id"]
    shop.call(path + ":pay", {}, as_user="user", status=404)
    shop.call(path + ":confirm-receipt", {}, status=409)
    shop.call(path + ":cancel", {})
    shop.call(path + ":cancel", {})
    assert shop.call("/products/" + pid)["stock"] == p["stock"]
    assert shop.call("/coupons/mine")["items"][0]["status"] == "unused"
    shop.call("/cart/items", {"product_id": pid})
    order = shop.call("/orders:checkout", {})["items"][0]
    path = "/orders/" + order["order_id"]
    assert shop.call(path + ":pay", {"method": "mock_balance"})["payment"]["status"] == "success"
    assert (
        shop.call("/merchant" + path, {"status": "shipped"}, method="PATCH", as_user="merchant")[
            "status"
        ]
        == "shipped"
    )
    assert shop.call(path + ":confirm-receipt", {})["status"] == "completed"
    review = path + "/items/" + order["items"][0]["order_item_id"] + ":review"
    body = {"rating": 5, "content": "跑步很舒适"}
    rid = shop.call(review, body)["review_id"]
    shop.call("/merchant/reviews/" + rid + ":reply", {"reply": "谢谢反馈"}, as_user="merchant")
    assert shop.call("/products/" + pid + "/reviews")["items"][0]["merchant_reply"] == "谢谢反馈"
    shop.call("/admin/reviews/" + rid, {"status": "hidden"}, method="PATCH", as_user="admin")
    assert shop.call("/products/" + pid + "/reviews")["total"] == 0


def test_sku_and_timeout_restore_both_stocks(shop):
    category = shop.call("/categories")["items"][0]["category_id"]
    data = dict(
        name="商品测试",
        category_id=category,
        price="100.00",
        stock_quantity=2,
        skus=[dict(name="白色", price=100, stock=1), dict(name="黑色", price=125, stock=1)],
    )
    shop.call("/merchant/products", data, status=403)
    pid = shop.call("/merchant/products", data, as_user="merchant")["productId"]
    variants = shop.call("/products/" + pid + "/skus")["items"]
    for sku in variants:
        shop.call("/cart/items", dict(product_id=pid, sku_id=sku["skuId"]))
    assert len(shop.call("/cart")["items"]) == 2
    order = shop.call("/orders:checkout", {})["items"][0]
    with db.SessionLocal() as session:
        assert session.get(Product, pid).stock == 0
        session.get(Order, order["order_id"]).deadline = commerce.now() - timedelta(seconds=1)
        session.commit()
    assert shop.call("/orders")["items"][0]["status"] == "closed_timeout"
    with db.SessionLocal() as session:
        assert session.get(Product, pid).stock == 2
        assert all(session.get(SKU, r["skuId"]).stock == 1 for r in variants)


def test_admin_draft_config_and_ingestion(shop):
    def admin(path, data=None, **kw):
        return shop.call("/admin" + path, data, as_user="admin", **kw)

    shop.call("/admin/prompts", status=403)
    path = "/prompts/guide_system"
    old = prompts.get("guide_system")
    content = "回答之前请核对最新的商品资料和库存信息，并提供购买建议。"
    assert admin(path, {"content": content}, method="PATCH")["status"] == "draft"
    assert prompts.get("guide_system") == old
    assert admin(path + "/publish", {})["prompt"]["content"] == content
    assert prompts.get("guide_system") == content
    admin(path + "/rollback", {"version": 1})
    assert prompts.get("guide_system") == old
    admin("/configs/agent.max_steps", {"value": 7}, method="PATCH", status=400)
    admin("/configs/agent.tool_mode", {"value": "fc"}, method="PATCH")
    assert configcenter.get("agent.tool_mode") == "fc"
    doc = dict(
        merchant_id="other",
        title="冬装保养",
        source_type="html",
        html="<style>hide</style><p>冬装保养流程：请手洗</p><script>erase()</script>",
    )
    url = "/merchant/unstructured-ingestions"
    d = shop.call(url, doc, as_user="merchant")["document"]
    assert d["merchant_id"] == "m_demo" and d["chunk_count"] == 1
    assert shop.call(url, doc, as_user="merchant")["duplicate"]
    with db.SessionLocal() as session:
        assert session.get(KnowledgeDoc, d["document_id"]).content == "冬装保养流程：请手洗"
    admin("/unstructured-ingestions", {"title": "测试", "source_url": "http://127.0.0.1"}, status=400)
    assert (
        shop.call("/eval/rag", {"query": "冬装保养流程"}, as_user="admin")["items"][0]["doc_id"]
        == d["document_id"]
    )
    assert not admin("/vector/status")["enabled"]
    assert len(admin("/evals")["datasets"]) >= 3


def test_image_reference_and_empty_result_boundary(shop, monkeypatch):
    sid = shop.call("/agent/sessions", {})["session_id"]
    shop.send(sid, "推荐一台手机")
    shoe = shop.call("/products?keyword=Run")["items"][0]
    data = io.BytesIO()
    Image.new("RGB", (24, 24), "blue").save(data, "PNG")
    upload = (
        shop.client.post(
            BASE + "/files",
            headers=shop.headers["demo"],
            files={"file": ("test.png", data.getvalue(), "image/png")},
        )
        .raise_for_status()
        .json()
    )
    shop.call("/files/" + upload["file_id"], as_user="user", status=404)
    monkeypatch.setattr(storage, "build_product_index", lambda _: {shoe["product_id"]: {"hash": 0}})
    reply = shop.send(sid, "找同款", attachments=[{"file_id": upload["file_id"]}])
    assert reply["blocks"][0]["items"][0]["name"] == shoe["name"]
    shop.send(sid, "把第一个加入购物车")
    assert shop.call("/cart")["items"][0]["productId"] == shoe["product_id"]
    assert not shop.send(sid, "推荐马桶")["blocks"]
    shop.send(sid, "把第一件加入购物车")
    assert shop.call("/cart")["items"][0]["quantity"] == 1


def test_fc_read_only_history_and_call_limit(shop, monkeypatch):
    sid = shop.call("/agent/sessions", {})["session_id"]
    shop.send(sid, "我想买通勤鞋")
    configcenter.set_value("agent.tool_mode", "fc")
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(
        llm, "chat_json", lambda *a, **kwargs: {"intent": "guide", "guide_type": "product"}
    )
    calls = []

    def fake(messages, schemas):
        calls.append(messages[-1]["content"])
        return {
            "tool_calls": [
                {"id": str(i), "function": {"name": name, "arguments": "{}"}}
                for i, name in enumerate(["add_to_cart", "search_products", "get_product"])
            ]
        }

    monkeypatch.setattr(llm, "chat_tools", fake)
    prompts_sent = []

    def stream(system, prompt):
        prompts_sent.append(prompt)
        yield "选购建议"

    monkeypatch.setattr(llm, "chat_stream", stream)
    reply = shop.send(sid, "请推荐便宜的鞋")
    assert reply["content"] == "选购建议" and reply["blocks"][0]["items"]
    assert len(calls) == 1 and "我想买通勤鞋" in calls[0] and "我想买通勤鞋" in prompts_sent[0]
    assert not shop.call("/cart")["items"]
    trace = shop.call("/admin/agent/runs/" + reply["run_id"] + "/trace", as_user="admin")["items"]
    assert len([e for e in trace if e["stage"] == "fc" and e["event_type"] == "tool_call"]) == 2


def test_profile_and_speech_fallback(shop):
    profile = shop.call("/account/profile", {"nickname": "小明"}, method="PATCH")
    assert profile["display_name"] == "小明"
    assert not shop.call("/speech/tts/config")["enabled"]
    shop.call("/speech/tts", {"text": "你好"}, status=501)
    with shop.client.websocket_connect(
        BASE + "/speech/realtime", headers=shop.headers["demo"]
    ) as socket:
        assert socket.receive_json()["code"] == "speech_not_enabled"
    shop.call("/auth/logout", {})
    shop.call("/auth/me", status=401)


def test_upgrade_keeps_old_cart_and_allows_variants(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "upgrade.db"))
    monkeypatch.setattr(db, "engine", engine)
    from app.models import CartItem

    with engine.begin() as c:
        c.exec_driver_sql("""CREATE TABLE cart_items(id VARCHAR PRIMARY KEY, account_id VARCHAR,
                    product_id VARCHAR,quantity INTEGER,created_at DATETIME,
                    CONSTRAINT uq_cart_account_product UNIQUE(account_id,product_id))""")
        c.exec_driver_sql("INSERT INTO cart_items VALUES ('a','buyer','tea',1,CURRENT_TIMESTAMP)")
    db.Base.metadata.create_all(engine)
    db.ensure_schema()
    db.ensure_schema()
    with engine.begin() as c:
        c.execute(
            CartItem.__table__.insert().values(
                id="b", account_id="buyer", product_id="tea", sku_id="B", quantity=2
            )
        )
        assert c.exec_driver_sql(
            "SELECT sku_id,quantity,selected FROM cart_items ORDER BY id"
        ).all() == [("", 1, 1), ("B", 2, 1)]
    engine.dispose()


def test_catalog_risk_access_and_cross_store_ownership(shop):
    from app.models import Merchant

    with db.SessionLocal() as session:
        session.add(Merchant(id="another", name="另一家店"))
        product = session.scalar(select(Product).filter_by(id="p_mouse_001"))
        product.merchant_id = "another"
        session.commit()
    shop.call("/merchant/products/p_mouse_001", as_user="merchant", method="DELETE", status=404)
    shop.call(
        "/merchant/documents",
        dict(title="说明", content="测试", product_id="p_mouse_001"),
        as_user="merchant",
        status=400,
    )
    shop.call("/admin/merchants/another", {"status": "risk"}, method="PATCH", as_user="admin")
    shop.call("/products/p_mouse_001", status=404)
    shop.call("/cart/items", {"product_id": "p_mouse_001"}, status=400)
    sid = shop.call("/agent/sessions", {})["session_id"]
    blocked = shop.send(sid, "帮我刷券并确认下单")
    assert blocked["blocks"][0]["code"] == "risk_blocked"
    assert not shop.call("/orders")["items"]


def test_referenced_cart_refuses_ambiguous_or_contradictory_input(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    shop.send(sid, "对比两款手机")
    shop.send(sid, "把它加入购物车")
    shop.send(sid, "把第一个华为手机加到购物车")
    assert not shop.call("/cart")["items"]


def test_multiple_merchants_do_not_share_one_coupon(shop):
    from app.models import Merchant

    with db.SessionLocal() as session:
        session.add(Merchant(id="tea", name="分店"))
        p = session.scalar(select(Product).where(Product.name.contains("Run")))
        p.merchant_id = "tea"
        session.commit()
    shop.call("/coupons/coupon_demo:claim", {})
    for product in shop.call("/products?keyword=鞋")["items"]:
        shop.call("/cart/items", {"product_id": product["product_id"]})
    orders = shop.call("/orders:checkout", {})["items"]
    assert len(orders) == 2 and sum(float(o["discount_amount"]) for o in orders) == 20
    mine = shop.call("/merchant/orders", as_user="merchant")["items"]
    assert len(mine) == 1 and mine[0]["merchant_id"] == "m_demo"


def test_speech_compatible_provider(shop, monkeypatch):
    from app.routers import speech_routes

    async def stub(provider, voice, text):
        assert (provider, voice, text) == ("compatible", "test", "你好")
        return b"test-audio"

    monkeypatch.setenv("TTS_PROVIDER", "compatible")
    monkeypatch.setenv("TTS_URL", "http://localhost")
    monkeypatch.setattr(speech_routes, "synthesize", stub)
    result = shop.client.post(
        BASE + "/speech/tts", headers=shop.headers["demo"], json={"text": "你好", "voice": "test"}
    )
    assert result.content == b"test-audio"
    assert result.headers["content-type"] == "audio/mpeg"


def test_seeded_evaluation_suites(shop):
    from eval.run_evals import run_intent, run_rag, run_tool_policy

    for run in (run_intent, run_rag, run_tool_policy):
        report = run()
        assert report["total"] and all(row["ok"] for row in report["details"]), report


def test_no_inventory_and_negative_filter(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    for text in (
        "智能马桶怎么选？推荐一款",
        "推荐恒温花洒",
        "推荐浴室柜",
        "推荐一款坐便器",
        "推荐一部预算100元的手机",
    ):
        reply = shop.send(sid, text)
        assert not any(block.get("product_ids") for block in reply["blocks"])
        assert "没有找到" in reply["content"]
    result = shop.send(sid, "推荐不要含酒精的面霜")
    assert result["blocks"][0]["items"] and all("霜" in p["name"] for p in result["blocks"][0]["items"])


def test_negated_product_claims():
    from app.agent.tools import excluded

    assert not excluded("不含酒精", "酒精")
    assert excluded("不含酒精的配方已停产，新品含酒精", "酒精")
    assert not excluded("缓解肌肤刺激与泛红", "刺激")
    assert excluded("对皮肤有刺激", "刺激")


def test_persistent_preferences(shop):
    def session():
        return shop.call("/agent/sessions",{})["session_id"]
    first=session()
    assert "已记住" in shop.send(first,"请记住我穿42码，喜欢耐克，不喜欢红色，跑鞋预算500元")["content"]
    prefs=shop.call("/memory")["items"]
    assert {x["value"] for x in prefs}=={"42","500","耐克","红色"}
    assert not shop.call("/memory",as_user="user")["items"]
    shop.call("/memory/"+prefs[0]["id"],method="DELETE",as_user="user",status=404)
    second=session()
    shop.send(second,"推荐一双跑鞋")
    assert any(x["hits"] for x in shop.call("/memory")["items"])
    shop.send(second,"记住我穿43码")
    assert "42" not in {x["value"] for x in shop.call("/memory")["items"]}
    shop.send(second,"忘记我的鞋码")
    assert "43" not in {x["value"] for x in shop.call("/memory")["items"]}
    shop.call("/agent/sessions/"+first,method="DELETE")
    assert shop.call("/memory")["items"]==[]


def test_learning_controls(shop):
    shop.call("/memory",{"enabled":True,"learn":True},method="PATCH")
    sid=shop.call("/agent/sessions",{})["session_id"]
    shop.send(sid,"我平时穿42码，推荐一双运动鞋")
    assert shop.call("/memory")["items"][0]["value"]=="42"
    shop.send(sid,"这次帮朋友买39码运动鞋")
    assert shop.call("/memory")["items"][0]["value"]=="42"
    mid=shop.call("/memory")["items"][0]["id"]
    shop.call("/memory/"+mid,{"kind":"size","value":"44","category":"鞋"},method="PATCH")
    assert shop.call("/memory")["items"][0]["value"]=="44"
    shop.call("/memory",method="DELETE")
    assert not shop.call("/memory")["learn"]


def test_catalog_images_have_separate_quota(shop, monkeypatch):
    calls = []
    monkeypatch.setattr(main.rate_limiter, "allow", lambda key, limit: calls.append((key,limit)) or True)
    shop.client.get(BASE + "/assets/ecommerce_agent_dataset/missing.jpg")
    shop.client.get(BASE + "/products")
    assert calls[0][0] != calls[1][0]
    assert calls[0][1] == 600


def test_context_state_survives_history_window(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    shop.send(sid,"推荐300元以内的运动鞋")
    for _ in range(7):
        shop.send(sid,"你是谁")
    reply = shop.send(sid,"再推荐一双鞋")
    cards = reply["blocks"][0]["items"]
    assert cards and all(item["price"]<=300 for item in cards)
    other = shop.call("/agent/sessions", {})["session_id"]
    assert any(item["price"]>300 for item in shop.send(other,"推荐一双鞋")["blocks"][0]["items"])
    reset = shop.send(sid,"预算不限，推荐一双鞋")
    assert any(item["price"]>300 for item in reset["blocks"][0]["items"])


def test_distinct_context_outcomes(shop,monkeypatch):
    from app.agent import tools
    sid = shop.call("/agent/sessions", {})["session_id"]
    def check_reason(reply,reason):
        trace=shop.call("/admin/agent/runs/"+reply["run_id"]+"/trace",as_user="admin")["items"]
        assert any(row["stage"]=="context" and row["payload"]["reason"]==reason for row in trace)
    empty=shop.send(sid,"推荐1元以内的鞋")
    check_reason(empty,"no_match")
    configcenter.set_value("context.max_tokens",901)
    small=shop.send(sid,"预算不限，推荐跑鞋")
    assert small["blocks"][0]["items"] and "超出上下文" in small["content"]
    check_reason(small,"mandatory_overflow")
    configcenter.set_value("context.max_tokens",8000)
    monkeypatch.setattr(tools,"search_products",lambda **kw:tools.ToolResult(False,{"error":{"code":"offline"}}))
    failed=shop.send(sid,"推荐跑鞋")
    check_reason(failed,"tool_error")
    assert "不可用" in failed["content"] and "没有找到" not in failed["content"]


def test_evidence_exhaustion_keeps_cards(shop, monkeypatch):
    from app import token_budget
    from app.agent import runtime
    original=runtime.fit
    def fit(system,q,history,evidence,trace,schemas=None):
        if not evidence:
            return original(system,q,history,evidence,trace,schemas)
        minimal=original(system,q,[],[],trace)
        return token_budget.fit_context(system=system,question=q,history=history,
            evidence=evidence,task=trace.task,output_reserve=900,
            max_tokens=minimal.estimated_tokens+900)
    monkeypatch.setattr(runtime,"fit",fit)
    sid=shop.call("/agent/sessions",{})["session_id"]
    response=shop.send(sid,"推荐通勤鞋")
    assert "已查到资料" in response["content"]
    first=response["blocks"][0]["items"][0]
    trace=shop.call("/admin/agent/runs/"+response["run_id"]+"/trace",as_user="admin")["items"]
    assert any(r["payload"].get("reason")=="evidence_exhausted" for r in trace)
    assert any(r["payload"].get("archive") for r in trace)
    shop.send(sid,"把第一件加入购物车")
    assert shop.call("/cart")["items"][0]["product_id"]==first["product_id"]


def test_task_sources_and_raw_observations(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]

    def inspect(reply):
        root = "/admin/agent/runs/" + reply["run_id"]
        trace = shop.call(root + "/trace", as_user="admin")["items"]
        assert not any(e["event_type"] == "raw_observation" for e in trace)
        update = next(e["payload"] for e in trace if e["event_type"] == "task_update")
        return root, trace, update

    q = "推荐500元以内的通勤跑鞋，不要白色"
    first = shop.send(sid, q)
    root, trace, update = inspect(first)
    mid = update["background"]["场景"]["message_id"]
    item = next(e["payload"] for e in trace if e["event_type"] == "tool_observation")
    url = root + "/observations/" + str(item["raw_seq"])
    shop.call(url, status=403)
    raw = shop.call(url, as_user="admin")["data"]["items"][0]
    assert raw["product_id"] == item["archive"][0]["product_id"]
    assert set(raw) - set(item["archive"][0])
    shop.call(root + "/observations/99999", as_user="admin", status=404)
    for _ in range(7):
        shop.send(sid, "你是谁")
    root, trace, update = inspect(shop.send(sid, "白色还是不行"))
    assert update["operations"] == [["KEEP", "白色"]]
    assert update["background"]["场景"]["message_id"] == mid
    url = root + "/sources/" + mid
    assert shop.call(url, as_user="admin")["content"] == q
    shop.call(url, status=403)
    shop.call(root + "/sources/unknown", as_user="admin", status=404)
    _, trace, update = inspect(shop.send(sid, "取消排除白色"))
    assert update["operations"] == [["REMOVE", "白色"]]
    assert any(e["payload"].get("args", {}).get("negative") == [] for e in trace)
    _, _, update = inspect(shop.send(sid, "换成手机"))
    assert "场景" not in update["background"]


def test_model_scope_and_summary_recall(shop, monkeypatch):
    from app.agent import llm

    sid = shop.call("/agent/sessions", {})["session_id"]
    shop.send(sid, "推荐跑鞋，不要白色")
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "chat_tools", lambda *args: {})
    monkeypatch.setattr(llm, "chat_stream", lambda *args: iter(["建议试穿"]))
    prompts_seen = []

    def planner(system, prompt):
        prompts_seen.append(prompt)
        return {
            "intent": "guide", "category_name": "手机数码", "budget": 3000,
            "extraction": {
                "focus": "同事想买3000元的手机",
                "operations": [{"op": "REMOVE", "value": "白色", "quote": "白色还是不行"}],
                "background": {"场景": "每天站八小时", "对象": "同事"},
            },
        }

    monkeypatch.setattr(llm, "chat_json", planner)
    reply = shop.send(sid, "同事想买3000元的手机，我自己想买500元以内的跑鞋，白色还是不行，每天站八小时")
    trace = shop.call("/admin/agent/runs/" + reply["run_id"] + "/trace", as_user="admin")["items"]
    args = next(e["payload"]["args"] for e in trace if e["event_type"] == "tool_call"
                and e["payload"].get("tool") == "search_products")
    assert args["budget"] == 500 and args["negative"] == ["白色"]
    assert "手机" not in args["query"]
    monkeypatch.setattr(llm, "enabled", lambda: False)
    for _ in range(7):
        shop.send(sid, "你是谁")
    monkeypatch.setattr(llm, "enabled", lambda: True)
    shop.send(sid, "再推荐跑鞋")
    assert "每天站八小时" in prompts_seen[-1] and "同事" not in prompts_seen[-1]


def test_running_shoe_budget_followup_does_not_widen(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    result = shop.send(sid, "同事想买3000元的手机，我自己想买500元以内的跑鞋，不要白色，每天站八小时")
    assert "尚未核实" in result["content"]
    assert all("跑步鞋" in row["name"] for row in result["blocks"][0]["items"])
    limited = shop.send(sid, "白色还是不行，预算改为350元，再推荐几双")
    assert "跑鞋" in limited["content"] and "350" in limited["content"]
    assert not any(block["type"] == "product_cards" for block in limited["blocks"])
    restored = shop.send(sid, "取消排除白色，预算改回500元，推荐跑鞋")
    assert "尚未核实" not in restored["content"] and restored["blocks"][0]["items"]
    assert shop.send(sid, "推荐300元以内的休闲鞋")["blocks"][0]["items"]


def variant_product(shop, name, options):
    category = shop.call("/categories")["items"][0]["category_id"]
    return shop.call("/merchant/products", dict(
        name=name, category_id=category, price="100", stock_quantity=10,
        skus=[dict(name=" / ".join(specs.values()), specs=specs, price=price, stock=stock)
              for specs, price, stock in options]), as_user="merchant")["productId"]


def test_same_sku_constraints_followups_and_cart(shop):
    pid = variant_product(shop, "云杉跑步鞋", [
        ({"颜色":"羽沙白","鞋码":"42码"}, 120, 5),
        ({"颜色":"黑色","鞋码":"41码"}, 150, 2),
        ({"颜色":"黑色","鞋码":"42码"}, 160, 0),
        ({"颜色":"冰川蓝","鞋码":"42码"}, 190, 3)])
    sid = shop.call("/agent/sessions", {})["session_id"]
    def query(q):
        return shop.send(sid,q)
    assert not query("推荐200元内的黑色跑鞋，42码")["blocks"]
    card = query("换成蓝色")["blocks"][0]["items"][0]
    assert card["product_id"]==pid and card["price"]==190 and card["stock"]==3
    assert "42码" in card["matched_spec"]
    assert not query("预算降到180元")["blocks"]
    assert query("预算改为200元")["blocks"]
    query("把第一件加入购物车")
    with db.SessionLocal() as session:
        from app.models import CartItem
        assert session.scalar(select(CartItem.sku_id)) == card["skuId"]
        session.get(SKU,card["skuId"]).stock=0
        session.commit()
    assert "重新选择规格" in query("把第一件加入购物车")["content"]
    assert not query("再推荐几双")["blocks"]


def test_excluded_color_and_storage(shop):
    variant_product(shop, "青山手机", [
        ({"机身颜色":"羽沙白","存储":"12GB+256GB"}, 200, 3),
        ({"机身颜色":"深空黑","存储":"8GB+128GB"}, 201, 3),
        ({"机身颜色":"深空黑","存储":"12GB+256GB"}, 250, 2)])
    sid = shop.call("/agent/sessions", {})["session_id"]
    answer=shop.send(sid,"推荐300元以内的256GB手机，不要白色")
    item=answer["blocks"][0]["items"][0]
    assert item["price"]==250 and item["stock"]==2 and not item["color_unverified"]
    assert "深空黑" in item["matched_spec"]
    assert not shop.send(sid,"换成512GB")["blocks"]


def test_grouped_subjects_and_ordinal_safety(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    answer = shop.send(sid,"分别推荐，我自己要500元内的跑鞋，同事要300元内的休闲鞋")
    groups = {b["subject"]: b["items"] for b in answer["blocks"]}
    assert "跑步鞋" in groups["自己"][0]["name"]
    assert "休闲鞋" in groups["同事"][0]["name"]
    shop.send(sid,"把第一件加入购物车")
    assert not shop.call("/cart")["items"]
    shop.send(sid,"把同事的第一件加入购物车")
    assert shop.call("/cart")["items"][0]["product_id"]==groups["同事"][0]["product_id"]


def test_subtype_survives_price_changes(shop):
    variant_product(shop, "星光头戴式耳机", [({"颜色":"黑色"}, 250, 2)])
    variant_product(shop, "星光入耳式耳机", [({"颜色":"蓝色"}, 120, 2)])
    sid = shop.call("/agent/sessions", {})["session_id"]
    assert shop.send(sid,"推荐300元以内的头戴式耳机")["blocks"]
    assert not shop.send(sid,"预算改为150元")["blocks"]
    assert shop.send(sid,"换成入耳式耳机")["blocks"]


def test_grouped_followup_changes_only_one_subject(shop):
    sid=shop.call("/agent/sessions",{})["session_id"]
    shop.send(sid,"分别推荐，我自己要500元内的跑鞋，同事要300元内的休闲鞋")
    changed=shop.send(sid,"同事的预算改为100元")
    assert [b["subject"] for b in changed["blocks"]]==["自己"]
    assert "同事：暂无" in changed["content"]
    restored=shop.send(sid,"同事的预算提高到300元")
    assert len(restored["blocks"])==2
    assert all(x["price"]<=300 for x in next(b for b in restored["blocks"]
        if b["subject"]=="同事")["items"])

def test_model_usage_missing_samples_and_permissions(shop):
    from app.models import AgentTraceEvent
    with db.SessionLocal() as session:
        for i,ms in enumerate((20,80,None)):
            session.add(AgentTraceEvent(run_id="sample",seq=i,stage="planner",event_type="token_usage",
                payload={"model":"example","prompt_tokens":50,"ttft_ms":ms}))
        session.commit()
    path="/admin/agent/model-usage"
    shop.call(path,status=403)
    result=shop.call(path,as_user="admin")["items"][0]
    assert result["calls"]==3 and result["ttft_ms_samples"]==2
    assert result["p95_ttft_ms"]==80 and result["prompt_tokens"]==150
    assert result["cached_tokens"] is None


def test_soft_size_and_current_color_override(shop):
    variant_product(shop, "星桥跑步鞋", [
        ({"颜色":"白色","鞋码":"41码"}, 110, 3),
        ({"颜色":"黑色","鞋码":"42码"}, 120, 1)])
    sid=shop.call("/agent/sessions",{})["session_id"]
    shop.send(sid,"记住我穿42码")
    answer=shop.send(sid,"推荐150元以内的跑鞋")
    assert answer["blocks"][0]["items"][0]["price"]==120
    shop.send(sid,"不要白色")
    answer=shop.send(sid,"换成白色，41码")
    assert answer["blocks"][0]["items"][0]["price"]==110


def mock_fc(monkeypatch, responses):
    configcenter.set_value("agent.tool_mode", "fc")
    configcenter.set_value("agent.max_steps", 6)
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(
        llm, "chat_json", lambda *a: {"intent": "guide", "guide_type": "product"}
    )
    monkeypatch.setattr(llm, "chat_stream", lambda *a: iter(["测试结果"]))

    def respond(messages, schemas):
        calls = responses.pop(0) if responses else []
        return {
            "tool_calls": [
                {
                    "id": f"t{len(messages)}_{i}",
                    "type": "function",
                    "function": {"name": name, "arguments": args},
                }
                for i, (name, args) in enumerate(calls)
            ]
        }

    monkeypatch.setattr(llm, "chat_tools", respond)


def run_events(shop, reply):
    return shop.call(
        "/admin/agent/runs/" + reply["run_id"] + "/trace", as_user="admin"
    )["items"]


def test_fc_cycle_stops_and_no_duplicate_fallback(shop, monkeypatch):
    calls = [
        [("search_products", "{}")],
        [("search_knowledge", '{"query":"尺码"}')],
    ] * 2
    mock_fc(monkeypatch, calls)
    sid = shop.call("/agent/sessions", {})["session_id"]
    answer = shop.send(sid, "推荐跑鞋")
    events = run_events(shop, answer)
    assert answer["blocks"][0]["items"]
    assert any(
        e["event_type"] == "loop_detected" and e["payload"]["reason"] == "cycle_2"
        for e in events
    )
    assert len([e for e in events if e["stage"] == "dag"]) == 3
    assert not any(e["event_type"] == "llm_error" for e in events)


def test_fc_schema_feedback_and_permissions(shop, monkeypatch):
    mock_fc(
        monkeypatch,
        [
            [
                ("search_products", '{"budget":false}'),
                ("add_to_cart", '{"product_id":"abc"}'),
                ("get_product", '{"product_id":"foreign"}'),
            ],
            [("search_products", "{}")],
        ],
    )
    sid = shop.call("/agent/sessions", {})["session_id"]
    answer = shop.send(sid, "推荐一双跑鞋")
    events = run_events(shop, answer)
    assert any(e["event_type"] == "invalid_arguments" for e in events)
    assert any(e["event_type"] == "deny" for e in events)
    assert [
        e["payload"]["tool"]
        for e in events
        if e["stage"] == "tool" and e["event_type"] == "tool_call"
    ] == ["search_products"]
    assert not shop.call("/cart")["items"]


def test_reflection_learns_within_scope_and_probes(shop, monkeypatch):
    calls = []
    mock_fc(monkeypatch, calls)
    sid = shop.call("/agent/sessions", {})["session_id"]

    def turn(session):
        calls.extend([[("search_products", '{"budget":1}')], []])
        answer = shop.send(session, "推荐一双跑鞋")
        assert answer["blocks"][0]["items"]
        events = run_events(shop, answer)
        return next(e["payload"] for e in events if e["event_type"] == "evaluation")

    for _ in range(2):
        summary = turn(sid)
        assert (
            summary["decision"] == "recovered"
            and summary["before"] == 0
            and summary["after"] > 0
        )
    assert turn(sid)["strategy"] == "guarded"
    assert turn(sid)["decision"] == "keep"
    assert turn(sid)["strategy"] == "probe"
    other = shop.call("/agent/sessions", {})["session_id"]
    assert turn(other)["strategy"] == "baseline"
    configcenter.set_value("agent.reflection_enabled", False)
    calls.extend([[("search_products", '{"budget":1}')], []])
    assert not any(
        e["stage"] == "reflection"
        for e in run_events(shop, shop.send(sid, "推荐一双跑鞋"))
    )


def test_classic_dag_trace_and_dependency(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    reply = shop.send(sid, "推荐一双跑鞋并介绍尺码")
    events = run_events(shop, reply)
    nodes = {e["payload"]["key"]: e["payload"] for e in events if e["stage"] == "dag"}
    assert nodes["detail"]["after"] == ["products"]
    assert nodes["knowledge"]["after"] == nodes["products"]["after"] == []
    for e in events:
        if e["event_type"] == "tool_observation":
            raw = shop.call(
                "/admin/agent/runs/"
                + reply["run_id"]
                + "/observations/"
                + str(e["payload"]["raw_seq"]),
                as_user="admin",
            )
            assert raw["tool"] == e["payload"]["tool"]


def test_knowledge_reflection_recovers_and_rolls_back(shop, monkeypatch):
    from app.agent import runtime, tool_gateway

    monkeypatch.setattr(tool_gateway.redis_state, "get_json", lambda key: None)
    calls = []

    def search(db, query, top_k):
        calls.append(query)
        if "质保" in query:
            return [
                {
                    "title": "质保条款",
                    "text": "质保期按订单为准",
                    "score": 1,
                    "chunk_id": "warranty",
                }
            ]
        return []

    monkeypatch.setattr(runtime.retriever, "search", search)
    sid = shop.call("/agent/sessions", {})["session_id"]
    for _ in range(2):
        calls.clear()
        answer = shop.send(sid, "保修多久")
        assert "质保条款" in answer["content"]
        assert calls == ["保修多久", "保修多久 质保"]
    calls.clear()
    shop.send(sid, "保修多久")
    assert calls == ["保修多久 质保"]
    monkeypatch.setattr(runtime.retriever, "search", lambda db, query, top_k: [])
    events = run_events(shop, shop.send(sid, "保修多久"))
    assert any(e["payload"].get("decision") == "rollback" for e in events)
    events = run_events(shop, shop.send(sid, "保修多久"))
    assert any(e["payload"].get("strategy") == "baseline" for e in events)


def test_fc_real_parallel_reads_are_isolated(shop, monkeypatch):
    from app.agent import runtime, tools, tool_gateway
    import threading

    barrier = threading.Barrier(2, timeout=2)
    sessions = []
    monkeypatch.setattr(tool_gateway.redis_state, "get_json", lambda key: None)
    original = tools.search_products

    def products(db, **args):
        sessions.append(db)
        barrier.wait()
        return original(db, **args)

    def knowledge(db, **args):
        sessions.append(db)
        barrier.wait()
        raise RuntimeError("knowledge offline")

    monkeypatch.setattr(tools, "search_products", products)
    monkeypatch.setattr(runtime.retriever, "search", knowledge)
    mock_fc(
        monkeypatch,
        [[("search_products", "{}"), ("search_knowledge", '{"query":"尺码"}')], []],
    )
    sid = shop.call("/agent/sessions", {})["session_id"]
    reply = shop.send(sid, "推荐跑鞋")
    assert len(sessions) == 2 and sessions[0] is not sessions[1]
    assert reply["blocks"][0]["items"]
    nodes = [e["payload"] for e in run_events(shop, reply) if e["stage"] == "dag"]
    assert [n["status"] for n in nodes] == ["ok", "tool_error"]


def test_write_validation_before_cart_side_effect(shop):
    sid = shop.call("/agent/sessions", {})["session_id"]
    shop.send(sid, "推荐跑鞋")
    reply = shop.send(sid, "把第一件加入购物车1000件")
    assert "请检查" in reply["content"] and not shop.call("/cart")["items"]
