"""确定性电商动作。只有当前用户指令可以改变订单和购物车。"""

import re

from sqlalchemy import select

from .. import commerce as shop
from ..models import Review
from . import memory, tool_gateway, tools, variants, tool_schemas
from .. import catalog

SKILLS = {
    "navigate_cart": ("cart", "打开购物车"),
    "navigate_orders": ("orders", "查看订单"),
    "navigate_products": ("products", "浏览商品"),
    "coupon_help": ("coupons", "查看优惠券"),
    "order_help": ("orders", "查看物流及支付"),
    "after_sales_help": ("orders", "查找售后订单"),
}


def skill(key):
    target, label = SKILLS[key]
    return {
        "type": "action",
        "action": {"name": "navigate", "target": target, "label": label},
        "message": label,
    }


def pick(rows, text, id_key):
    direct = [x for x in rows if x[id_key] in text]
    if len(direct) == 1:
        return direct[0]
    idx = memory.match_ordinal(text)
    if "最后" in text:
        idx = len(rows) - 1
    if idx is not None:
        return rows[idx] if 0 <= idx < len(rows) else None
    matches = [x for x in rows if x.get("name") and x["name"] in text]
    if len(matches) == 1:
        return matches[0]
    if len(rows) == 1 and re.search("它|这个|这件|这一|该订单|刚才|最近|上个|唯一", text):
        return rows[0]
    return None


def actionable(text):
    return not re.search(
        r"不(?:要|用|想|必|许|准|能|加购|下单|结算|删除|取消|确认|改|领|买)|取消加购|先不|别|不想|不用|不需要|能否|能不能|可以|[?？]|吗|怎么|如何|如果|假如|不[要用]?再|禁止|帮我看看|尚未|不支付|取消支付|未付款",
        text,
    )


def handle(db, run, text, trace, reference_id=None):
    uid, intent = run.account_id, run.intent
    blocks = []

    def call(name, fn, **params):
        try:
            tool_schemas.validate(name,params,internal=True)
        except tool_schemas.InvalidArguments as exc:
            from ..errors import api_error
            trace.write("tool","invalid_arguments",tool=name,reason=str(exc))
            raise api_error(400,"invalid_arguments","请检查所选商品、规格和数量。") from exc
        trace.write("tool", "tool_call", tool=name)
        data = tool_gateway.call(
            db=db,
            trace=trace,
            intent=intent,
            name=name,
            cache_params={},
            runner=lambda: tools.ToolResult(True, {"result": fn()}),
        )
        trace.write("tool", "tool_observation", tool=name, ok=data.ok)
        if not data.ok:
            from ..errors import api_error

            raise api_error(400, "tool_failed", data.data["error"]["message"])
        return data.data["result"]

    def cart_block(value=None):
        snapshot = value or shop.cart(db, uid)
        blocks.append({"type": "cart_state", "cart": snapshot})
        return snapshot

    if intent == "navigation_service":
        key = (
            "navigate_cart"
            if "购物车" in text
            else "navigate_orders"
            if "订单" in text
            else "coupon_help"
            if "券" in text
            else "navigate_products"
        )
        trace.write("skill", "navigate", skill=key)
        return "点击下方入口即可查看。", [skill(key)], []
    if intent == "account_service":
        return (
            "可以在个人资料中查看和修改昵称、手机号和邮箱。",
            [
                {
                    "type": "action",
                    "action": {"target": "account", "label": "个人资料", "name": "navigate"},
                }
            ],
            [],
        )
    if intent == "unsupported":
        return "无法处理此请求。我可以协助查询本平台的商品、优惠或订单。", [], []
    if intent == "add_to_cart":
        if not actionable(text):
            return "如需加购，请确认具体商品。", [], []
        chosen = None
        items, rid = memory.reference(db, run.session_id, text, reference_id)
        idx = memory.match_ordinal(text)
        if reference_id and not rid:
            return "找不到该轮推荐，请重新选择商品。", [], []
        if (
            idx is not None
            or reference_id
            or "最后" in text
            or (len(items) == 1 and tools.families(text))
        ):
            chosen = items[0] if len(items) == 1 and idx is None else pick(items, text, "product_id")
            if (
                chosen
                and len(items) > 1
                and not re.search(r"第\s*[一二三四五六七八九十\d]|最后", text)
                and chosen["name"] not in text
            ):
                chosen = None
            if chosen and any(
                b not in (chosen["name"] + " " + chosen.get("brand", "")).lower()
                and not any(alias in chosen["name"].lower() for alias in tools.ALIASES.get(b, []))
                for b in tools.facets(text)
            ):
                chosen = None
            product = tools.get_product_entity(db, chosen["product_id"]) if chosen else None
            if product:
                trace.write(
                    "memory", "applied", referenced_product_ids=[product.id], used_record_ids=[rid]
                )
        else:
            product = tools.find_product_in_text(db, text)
        if not product:
            return "请指定要加入购物车的商品或推荐序号。", [], []
        match = re.search(r"(?:加购|加入购物车|加到购物车|要)\s*(\d+)\s*[件双个]", text)
        qty = int(match.group(1)) if match else 1
        sku_id = ""
        requested = variants.requirements(text)
        if chosen and chosen.get("color_unverified"):
            return "配色尚未核实，请先在商品详情确认规格。", [], []
        if chosen and chosen.get("matched_spec"):
            sku_id = chosen["skuId"]
            live = next((s for s in catalog.skus(db,product.id) if s.id == sku_id), None)
            if (not live or live.stock<qty or live.name!=chosen["matched_spec"]
                    or live.specs != chosen.get("matched_properties")
                    or float(live.price)!=chosen["price"]
                    or not variants.choose([live],requested,[],None)):
                return "所选规格、库存或价格已变化，或与本次要求不符，请重新选择规格。", [], []
        elif requested:
            return "请先按指定规格重新推荐，或在商品详情选择后加购。", [], []
        data = call("add_to_cart", lambda: shop.add(db, uid, product.id, qty,sku_id),product_id=product.id,quantity=qty,sku_id=sku_id or None)
        label = product.name + (" · "+chosen["matched_spec"] if sku_id else "")
        cart_block()
        return (
            f"已加入购物车，{label} 共 {data['quantity']} 件。",
            blocks,
            ["查看购物车", "确认下单"],
        )
    if intent == "cart_service":
        cart = call("get_cart", lambda: shop.cart(db, uid))
        if not cart["items"]:
            return "购物车是空的，先选件商品吧。", [skill("navigate_products")], []
        quantity = re.search(r"(?:改为|改成|调到|调整为|设为|数量为)\s*(\d+)", text)
        remove = re.search("删|移除|不要了", text)
        toggle = re.search("勾选|选中|取消选择", text)
        if (quantity or remove or toggle) and actionable(text):
            row = pick(cart["items"], text, "cart_item_id")
            if not row:
                return "请指定购物车中的商品序号。", [skill("navigate_cart")], []
            if remove:
                call("delete_cart_item", lambda: shop.edit(db, uid, row["cart_item_id"], remove=True),item_id=row["cart_item_id"])
            else:
                call(
                    "update_cart_item",
                    lambda: shop.edit(
                        db,
                        uid,
                        row["cart_item_id"],
                        int(quantity.group(1)) if quantity else None,
                        "取消" not in text if toggle else None,
                    ),
                    item_id=row["cart_item_id"], quantity=int(quantity.group(1)) if quantity else None,
                    selected="取消" not in text if toggle else None,
                )
            current = cart_block()
            return (
                ("已删除购物车商品。" if remove else "已更新购物车。")
                + f"现在应付 {current['summary']['payAmount']} 元。",
                blocks,
                ["查看购物车"],
            )
        cart_block(cart)
        return (
            "购物车中有 "
            + "、".join(f"{r['name']} × {r['quantity']}" for r in cart["items"])
            + f"，应付 {cart['summary']['payAmount']} 元。",
            blocks,
            ["确认下单"],
        )
    if intent == "order_service":
        if actionable(text) and re.search(
            r"确认下单|确认结算|提交订单|直接下单|帮我下单|下单吧|^下单$|^结算$|只结算", text
        ):
            only = None
            if re.search(r"只结算|第[一二三四五\d]|最后一", text):
                rows = call("get_cart", lambda: shop.cart(db, uid))["items"]
                target = pick(rows, text, "cart_item_id")
                if not target:
                    return "请先在购物车勾选要结算的商品。", [skill("navigate_cart")], []
                only = [target["cart_item_id"]]
            data = call("checkout", lambda: shop.checkout(db, uid, run.id, only),only=only)
            msg = f"已创建 {len(data)} 笔订单，请核对金额后模拟支付。"
        else:
            data = call("list_orders", lambda: shop.orders(db, uid))
            chosen = pick(data, text, "order_id")
            if actionable(text) and (
                action := next(
                    (
                        x
                        for word, x in (
                            ("模拟支付", "pay"),
                            ("确认付款", "pay"),
                            ("取消订单", "cancel"),
                            ("确认收货", "receive"),
                        )
                        if word in text
                    ),
                    None,
                )
            ):
                if not chosen or chosen["order_id"] not in text:
                    return "请提供明确的订单号，或在订单页确认操作。", [skill("order_help")], []
                name = {"pay": "pay_order", "cancel": "cancel_order", "receive": "confirm_receipt"}[
                    action
                ]
                data = [call(name, lambda: shop.transition(db, chosen["order_id"], action, uid=uid),order_id=chosen["order_id"])]
            elif chosen:
                data = call("get_order", lambda: shop.orders(db, uid, oid=chosen["order_id"]),order_id=chosen["order_id"])
            states = {
                "pending_payment": "待支付",
                "pending_ship": "待发货",
                "shipped": "已发货",
                "completed": "已完成",
                "canceled": "已取消",
                "closed_timeout": "已超时",
            }
            msg = (
                "订单记录："
                + "，".join(o["order_id"] + " " + states.get(o["status"], o["status"]) for o in data[:5])
                if data
                else "目前没有订单。"
            )
        return msg, [{"type": "order_summary", "orders": data[:10]}, skill("navigate_orders")], []
    if intent == "coupon_service":
        if re.search("试算|更便宜|应付|划算", text) and not re.search("领|有哪些|可用券", text):
            result = call("preview_discount", lambda: shop.preview(db, uid))
            return (
                f"购物车优惠 {result['discount_amount']} 元，应付 {result['pay_amount']} 元。",
                [skill("coupon_help")],
                [],
            )
        if "促销" in text or "满减" in text:
            items = call("list_promotions", lambda: shop.offers(db, "promotion"))
        elif "我的" in text or "已领" in text:
            items = [
                x["coupon"]
                for x in call("list_user_coupons", lambda: shop.offers(db, "coupon", uid, True))
            ]
        else:
            items = call("list_coupons", lambda: shop.offers(db, "coupon", uid))
        if actionable(text) and re.search("帮我领|确认领|领取第", text):
            row = pick(items, text, "coupon_id") if all("coupon_id" in x for x in items) else None
            if not row:
                return "请先选择要领取的优惠券。", [skill("coupon_help")], []
            call("claim_coupon", lambda: shop.claim(db, uid, row["coupon_id"]),coupon_id=row["coupon_id"])
            return "已领取" + row["name"], [skill("coupon_help")], []
        return (
            "优惠券与活动："
            + ("、".join(x["name"] for x in items) or "暂无可用优惠")
            + "。领取后结算时会自动选择满足门槛的优惠券。",
            [skill("coupon_help")],
            [],
        )
    if intent == "review_service":
        posted = re.fullmatch(r"评价\s+(order_\w+)\s+(item_\w+)\s+([1-5])星\s+(.+)", text)
        if posted:
            oid, iid, stars, content = posted.groups()
            call(
                "create_product_review", lambda: shop.review(db, uid, oid, iid, int(stars), content, []),order_id=oid,item_id=iid,rating=int(stars),content=content
            )
            return "已发表评价。", [skill("navigate_orders")], []
        cards, _ = memory.reference(db, run.session_id, text)
        product = pick(cards, text, "product_id")
        if not product:
            return "请选择具体商品查看评价。收货后可在订单页发表评价。", [skill("navigate_orders")], []
        reviews = call(
            "list_product_reviews",
            lambda: list(
                db.scalars(
                    select(Review).filter_by(product_id=product["product_id"], status="visible").limit(5)
                )
            ),product_id=product["product_id"],
        )
        return "商品评价：" + ("，".join(r.content for r in reviews) or "暂无评价"), [], []
    return (
        "你好，我可以帮你推荐商品、对比型号、查询售后和管理购物车。",
        [],
        ["推荐一双通勤鞋", "查看购物车"],
    )
