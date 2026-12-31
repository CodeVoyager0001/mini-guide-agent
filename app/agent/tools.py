import re
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select

from .. import catalog, commerce, storage
from ..models import Category, Product
from ..rag import retriever, vector
from .planner import BRANDS
from . import variants


@dataclass
class ToolResult:
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)


FAMILIES = [
    ("鼠标", "mouse"),
    ("耳机", "耳麦"),
    ("平板", "ipad"),
    ("电脑", "笔记本", "游戏本", "轻薄本", "macbook", "matebook", "thinkpad"),
    ("面霜", "保湿霜", "修护霜", "特护霜", "乳霜"),
    ("精华", "小棕瓶", "小黑瓶"),
    ("防晒", "防晒霜", "防晒乳"),
    ("神仙水", "精华水", "爽肤水"),
    ("鞋", "跑鞋", "球鞋", "运动鞋"),
    ("手机", "iphone", "phone", "数码手机"),
    ("咖啡", "拿铁"),
    ("茶饮", "茶叶", "饮料"),
    ("外套", "冲锋衣", "夹克"),
    ("裤", "长裤"),
    ("t恤", "短袖", "上衣"),
    ("背包", "双肩包"),
    ("帽子", "鸭舌帽"),
    ("手表", "腕表"),
    ("马桶", "坐便器"),
    ("花洒", "淋浴器"),
    ("浴室柜", "洗手柜"),
]
CATEGORIES = {
    "运动鞋服": ("运动鞋服", "服饰运动", "运动户外", "服饰鞋包"),
    "手机数码": ("手机数码", "数码电子", "电脑办公"),
    "护肤美妆": ("护肤美妆", "美妆护肤", "美妆个护"),
    "食品": ("食品生鲜", "食品饮料"),
}
ALIASES = {
    "苹果": ["iphone", "macbook", "apple", "ipad"],
    "华为": ["huawei", "matebook"],
    "耐克": ["nike"],
    "阿迪达斯": ["adidas"],
}


def families(query):
    return [
        group for group in FAMILIES if any(token in query.lower() for token in group)
    ]


def text_of(p):
    return " ".join(
        [
            p.name,
            p.brand or "",
            p.description or "",
            *(p.selling_points or []),
            *((p.attributes or {}).get("tags") or []),
        ]
    ).lower()


def facets(text):
    return [b for b in BRANDS if b in text.lower()]


def excluded(text, term):
    # Product descriptions also mention the problem they address. An explicit
    # ingredient exclusion still wins over unrelated positive descriptions.
    if not term:
        return False
    name = term.lower()
    if name in {"刺激", "干燥", "泛红", "起皮", "磨脚", "闷热", "噪音", "异味"}:
        text = re.sub(
            r"(?:减少|舒缓|改善|避免|缓解|去除|消除|预防|防止|无|不)(?:肌肤|皮肤|脚部)?"
            + re.escape(name),
            "",
            text,
        )
    else:
        text = re.sub(r"(?:不含|不添加|未添加|无添加)" + re.escape(name), "", text)
    return name in text


SHOE_TYPES = {
    "跑鞋": ("跑步鞋", "跑鞋"),
    "篮球鞋": ("篮球鞋",),
    "徒步鞋": ("徒步鞋", "登山鞋"),
    "休闲鞋": ("休闲鞋",),
    "拖鞋": ("拖鞋",),
}


def shoe_types(query):
    return [kind for kind, names in SHOE_TYPES.items() if any(t in query for t in names)]


def search_products(
    db,
    *,
    category_name=None,
    keywords=None,
    budget=None,
    limit=5,
    query="",
    negative=None,
    resolved_negative=False,
    requirements=None,
    subtype=None,
    brands=None,
    browse=False,
    rerank=True,
    product_ids=None,
    category_terms=None,
    preferences=None,
):
    q = query.lower().strip()
    words = [
        s.lower() for s in (keywords or []) if isinstance(s, str) and len(s.strip()) > 0
    ]
    # Keep the category after a negation, e.g. “不要含酒精的面霜”.
    exclude_pattern = (
        r"(?:不要含|不要|排除|不含|不买)([\w-]{1,20}?)(?=的|[，、,。！？\s]|$)"
    )
    excludes = list(negative or []) + ([] if resolved_negative else re.findall(exclude_pattern, q))
    positive = re.sub(exclude_pattern, "", q)
    required = variants.requirements(q) if requirements is None else requirements
    colors = [v for v in excludes if re.fullmatch(variants.COLORS, v)]
    preferred = next((v for k,v in preferences or [] if k=="size"),"")
    subtype_terms = next((mapping[subtype] for mapping in variants.SUBTYPES.values() if subtype in mapping), ())

    excludes.extend(alias for x in list(excludes) for alias in ALIASES.get(x, []))
    groups = families(positive)
    wanted = brands or facets(positive)
    alternatives = [b.lower() for b in wanted] + [
        w for b in wanted for w in ALIASES.get(b, [])
    ]
    stmt = catalog.visible().where(Product.stock > 0)
    if budget is not None and not (required or colors or preferred):
        stmt = stmt.where(Product.price <= budget)
    categories = (
        set(CATEGORIES.get(category_name, (category_name,))) if category_name else set()
    )
    for word, name in [
        ("数码", "手机数码"),
        ("食品", "食品"),
        ("运动", "运动鞋服"),
        ("护肤", "护肤美妆"),
    ]:
        if word in positive:
            categories.update(CATEGORIES[name])
    if categories and not groups and not category_terms:
        stmt = stmt.join(Category, Product.category_id == Category.id).where(
            Category.name.in_(categories)
        )
    if product_ids is not None:
        stmt = stmt.where(Product.id.in_(product_ids))
    cat_names = (
        {r.id: r.name for r in db.scalars(select(Category))} if category_terms else {}
    )
    candidates = db.scalars(stmt.order_by(Product.price, Product.id)).all()
    dense = vector.nearest("products", q) if q else {}
    pool = []
    tokens = retriever.tokenize(positive + " " + " ".join(words))
    for p in candidates:
        title = (
            p.name
            + " "
            + p.brand
            + " "
            + str((p.attributes or {}).get("sub_category", ""))
        ).lower()
        text = text_of(p)
        if category_terms and not any(
            t.lower() in title or t == cat_names.get(p.category_id)
            for t in category_terms
        ):
            continue
        if subtype_terms and not any(t in title for t in subtype_terms):
            continue
        if any(excluded(text, x) for x in excludes if x and x not in colors):
            continue
        if groups and not any(t in title for group in groups for t in group):
            if not (category_name == "手机数码" and "phone" in title and ("手机" in q)):
                continue
        if alternatives and not any(b in title for b in alternatives):
            continue
        hit = len(tokens & retriever.tokenize(title))
        sim = dense.get(p.id, 0)
        if not (
            browse
            or groups
            or categories
            or alternatives
            or hit
            or product_ids
            or (not q and any(w in text for w in words))
            or sim > 0.62
        ):
            continue
        relevance = hit * 1.6 + sum(1 for w in words if w in text) + sim * 2
        pool.append((p, relevance, text))
    # A price ceiling must never silently widen a specific footwear request.
    kinds = shoe_types(positive)
    if kinds:
        terms = tuple(term for kind in kinds for term in SHOE_TYPES[kind])
        pool = [
            row for row in pool
            if any(t in row[0].name or t == (row[0].attributes or {}).get("sub_category")
                   for t in terms)
        ]
    sparse = retriever.bm25(tokens, [retriever.terms(t) for _, _, t in pool])
    scored = sorted(
        [(p, base + bm * 0.12, t) for (p, base, t), bm in zip(pool, sparse)],
        key=lambda x: -x[1],
    )
    if rerank and q and scored:
        learned = vector.rerank(q, [t for _, _, t in scored[:30]])
        scored = sorted(
            [(p, s + learned.get(i, 0) * 5, t) for i, (p, s, t) in enumerate(scored)],
            key=lambda x: -x[1],
        )
    if preferences:
        from ..long_memory import boost

        scored = sorted(
            [(p, s + boost(p, t, preferences), t) for p, s, t in scored],
            key=lambda x: -x[1],
        )
    if not groups and len(categories) > 1:
        leaders = {}
        for row in scored:
            leaders.setdefault(row[0].category_id, row)
        scored = list(leaders.values()) + [
            r for r in scored if r != leaders[r[0].category_id]
        ]
    items = []
    for p, s, _ in scored:
        rows = catalog.skus(db, p.id)
        item = catalog.card(db, p, variants=rows)
        if required or colors or preferred:
            match = variants.choose(rows, required, colors, budget, preferred)
            if match:
                if match["color_unverified"] and any(excluded(text_of(p),v) for v in colors):
                    continue
                item.update(match)
                item["stock"] = min(p.stock, match["stock"])
            elif required or rows or any(excluded(text_of(p),v) for v in colors):
                continue
            elif colors:
                item["color_unverified"] = True

        if item["stockStatus"] != "in_stock" or (
            budget is not None and item["price"] > budget
        ):
            continue
        items.append({**item, "score": round(s, 4)})
        if len(items) >= max(1, min(int(limit), 50)):
            break
    return ToolResult(
        True,
        {
            "items": items,
            "count": len(items),
            "relevance_status": "matched" if items else "no_match",
            "relevance_reason": "通过筛选"
            if items
            else "没有同时满足品类、品牌、预算和库存的商品",
            "candidate_product_ids": [p.id for p, _, _ in scored[:50]],
            "dropped_product_ids": [p.id for p, _, _ in scored[len(items) : 50]],
            "candidate_count": len(candidates),
        },
    )


def get_product(db, *, product_id):
    p = db.scalar(catalog.visible().where(Product.id == product_id))
    return (
        ToolResult(True, {"product": catalog.card(db, p)})
        if p
        else ToolResult(False, {"error": "product_not_found"})
    )


def find_product_in_text(db, text):
    matched = [
        p for p in db.scalars(catalog.visible()) if p.name.lower() in text.lower()
    ]
    if matched:
        best = max(matched, key=lambda p: len(p.name))
        if sum(p.name == best.name for p in matched) == 1 and all(
            p.name in best.name for p in matched
        ):
            return best
    return None


def get_product_entity(db, product_id):
    return db.scalar(catalog.visible().where(Product.id == product_id))


def add_to_cart(db, *, account_id, product_id, quantity=1, sku_id=""):
    try:
        return ToolResult(
            True, commerce.add(db, account_id, product_id, quantity, sku_id)
        )
    except HTTPException as exc:
        return ToolResult(False, {"error": exc.detail["code"]})


def search_by_image(db, *, file_path, top_k=3):
    try:
        if str(file_path).startswith("minio:"):
            image = storage.open_image(storage.read_bytes(file_path))
        else:
            image = Image.open(file_path)
            image.load()
    except (OSError, ValueError):
        return ToolResult(False, {"error": "invalid_image"})
    matches = storage.search_similar(db, image, top_k)
    items = []
    for match in matches:
        p = get_product_entity(db, match["product_id"])
        if p and p.stock > 0:
            items.append({**catalog.card(db, p), "distance": match["distance"]})
    return ToolResult(True, {"items": items, "count": len(items)})


TOOL_REGISTRY = {
    "search_products": "筛选商品",
    "get_product": "详情",
    "add_to_cart": "加购",
    "search_knowledge": "知识检索",
    "search_by_image": "相似图",
    "get_cart": "查购物车",
    "update_cart_item": "改购物车",
    "delete_cart_item": "删除",
    "checkout": "确认结算",
    "list_orders": "订单",
    "get_order": "订单详情",
    "pay_order": "模拟支付",
    "cancel_order": "取消订单",
    "confirm_receipt": "确认收货",
    "preview_discount": "折扣试算",
    "list_coupons": "可领取优惠券",
    "list_user_coupons": "我的券",
    "claim_coupon": "领券",
    "list_promotions": "活动",
    "list_product_reviews": "商品评价",
    "create_product_review": "发表评价",
}
