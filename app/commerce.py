"""交易边界由调用者提交。用户购物车串行化，结算按商户拆单，库存靠条件更新。"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, update

from .catalog import changed, skus, visible
from .db import new_id
from .errors import api_error
from .models import (
    SKU,
    Account,
    CartItem,
    Checkout,
    Claim,
    Merchant,
    Offer,
    Order,
    OrderItem,
    Payment,
    Product,
    Review,
)


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt):
    return dt.isoformat() + "Z" if dt else ""


def money(amount):
    return format(amount, ".2f")


def check(valid, msg, code="invalid_action", status=400):
    if not valid:
        raise api_error(status, code, msg)


def locked(db, model, **fields):
    return db.scalar(
        select(model).filter_by(**fields).execution_options(populate_existing=True).with_for_update()
    )


def cart_rows(db, uid, lock=False):
    stmt = select(CartItem).filter_by(account_id=uid).order_by(CartItem.created_at, CartItem.id)
    if lock:
        locked(db, Account, id=uid)
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalars(stmt).all()


def sellable(db, pid, sku_id, qty):
    product = db.scalar(visible().where(Product.id == pid))
    check(product, "商品已下架", "product_unavailable")
    variants = skus(db, pid)
    sku = next((s for s in variants if s.id == sku_id), None)
    if not sku_id and variants:
        sku = next((s for s in variants if s.stock > 0), None)
    check((not variants and not sku_id) or sku, "请选择可用规格", "invalid_sku")
    check(
        1 <= qty <= 999 and product.stock >= qty and (not sku or sku.stock >= qty),
        "购买数量超过可用库存",
        "out_of_stock",
    )
    return product, sku


def add(db, uid, pid, quantity=1, sku_id=""):
    rows = cart_rows(db, uid, True)
    product, sku = sellable(db, pid, sku_id, quantity)
    sku_id = sku.id if sku else ""
    row = next((r for r in rows if r.product_id == pid and r.sku_id == sku_id), None)
    if row:
        sellable(db, pid, sku_id, row.quantity + quantity)
        row.quantity += quantity
        row.selected = True
    else:
        row = CartItem(
            id=new_id("cart"), account_id=uid, product_id=pid, sku_id=sku_id, quantity=quantity
        )
        db.add(row)
    db.flush()
    return {
        "product_id": pid,
        "name": product.name,
        "quantity": row.quantity,
        "cart_item_id": row.id,
        "sku_id": sku_id,
    }


def edit(db, uid, item_id, quantity=None, selected=None, remove=False):
    rows = cart_rows(db, uid, True)
    row = next((r for r in rows if r.id == item_id), None)
    check(row, "购物车中没有该商品", "not_found", 404)
    if remove:
        db.delete(row)
    else:
        if quantity is not None:
            sellable(db, row.product_id, row.sku_id, quantity)
            row.quantity = quantity
        if selected is not None:
            row.selected = selected
    db.flush()


def active(o):
    return (
        o.status == "active"
        and (not o.start_at or o.start_at <= now())
        and (not o.end_at or now() < o.end_at)
    )


def offer_view(o):
    return {
        o.kind + "_id": o.id,
        "name": o.name,
        "scope": "merchant" if o.merchant_id else "platform",
        "merchant_id": o.merchant_id,
        "product_id": o.product_id,
        "category_id": o.category_id,
        "type": "discount" if o.discount_rate else "full_reduction",
        "status": o.status,
        "threshold_amount": money(o.threshold_amount),
        "discount_amount": money(o.discount_amount),
        "discount_rate": float(o.discount_rate),
        "total_count": o.total_count,
        "claimed_count": o.claimed_count,
        "per_user_limit": 1,
        "start_at": iso(o.start_at),
        "end_at": iso(o.end_at),
    }


def offers(db, kind, uid="", mine=False):
    result = []
    claimed = {c.coupon_id: c for c in db.scalars(select(Claim).filter_by(account_id=uid))}
    for o in db.scalars(select(Offer).filter_by(kind=kind)):
        c = claimed.get(o.id)
        if mine and c:
            result.append(
                {
                    "user_coupon_id": c.id,
                    "coupon_id": o.id,
                    "coupon": offer_view(o),
                    "status": "used" if c.order_id else ("unused" if active(o) else "expired"),
                    "claimed_at": iso(c.claimed_at),
                    "order_id": c.order_id,
                    "used_at": iso(c.used_at),
                }
            )
        if not mine and active(o) and not c and o.total_count > o.claimed_count:
            result.append(offer_view(o))
    return result


def claim(db, uid, cid):
    locked(db, Account, id=uid)
    o = locked(db, Offer, id=cid, kind="coupon")
    check(o and active(o) and o.claimed_count < o.total_count, "优惠券已失效或已领完")
    check(not locked(db, Claim, account_id=uid, coupon_id=cid), "已领取这张优惠券")
    db.add(Claim(id=new_id("uc"), coupon_id=cid, account_id=uid))
    o.claimed_count += 1
    db.flush()
    return next(x for x in offers(db, "coupon", uid, True) if x["coupon_id"] == cid)


def quote(db, uid, rows, strict=False):
    groups = defaultdict(list)
    items = []
    for r in rows:
        p = db.get(Product, r.product_id)
        if not p:
            continue
        sku = db.get(SKU, r.sku_id) if r.sku_id else None
        m = db.get(Merchant, p.merchant_id)
        unit = sku.price if sku else p.price
        amount = unit * r.quantity
        ok = (
            p.status == "active"
            and m
            and m.status == "active"
            and p.stock >= r.quantity
            and (not r.sku_id or sku and sku.active and sku.stock >= r.quantity)
        )
        if r.selected:
            if strict:
                check(ok, "商品已下架或库存不足", "out_of_stock")
                _, resolved = sellable(db, p.id, r.sku_id, r.quantity)
                check(not resolved or resolved.id == r.sku_id, "请重新选择商品规格")
            groups[p.merchant_id].append((r, p, unit, amount))
        items.append(
            dict(
                cart_item_id=r.id,
                cartItemId=r.id,
                productId=p.id,
                product_id=p.id,
                skuId=r.sku_id,
                sku_id=r.sku_id,
                name=p.name,
                price=float(unit),
                quantity=r.quantity,
                selected=r.selected,
                amount=float(amount),
                image_url=p.image_url,
                imageUrl=p.image_url,
                stockStatus="in_stock" if ok else "out_of_stock",
                merchantId=p.merchant_id,
                merchantName=m.name if m else "",
            )
        )
    claims = {c.coupon_id: c for c in db.scalars(select(Claim).filter_by(account_id=uid, order_id=None))}
    available = [
        o
        for o in db.scalars(select(Offer).order_by(Offer.id))
        if active(o) and (o.kind == "promotion" or o.id in claims)
    ]
    lines = []
    totals = {}
    gross = discount = Decimal(0)
    for mid, entries in sorted(groups.items()):
        subtotal = sum(x[3] for x in entries)
        saving = Decimal(0)
        chosen = None
        for kind in ("promotion", "coupon"):
            best = Decimal(0)
            winner = None
            for o in available:
                if (
                    o.kind != kind
                    or o.merchant_id not in ("", mid)
                    or (kind == "coupon" and o.id not in claims)
                ):
                    continue
                base = sum(
                    a
                    for _, p, _, a in entries
                    if o.product_id in ("", p.id) and o.category_id in ("", p.category_id)
                )
                if not base or base < o.threshold_amount:
                    continue
                value = (
                    (base * (1 - o.discount_rate)).quantize(Decimal(".01"))
                    if o.discount_rate
                    else o.discount_amount
                )
                value = min(base, subtotal - saving, value)
                if value > best:
                    best, winner = value, o
            if winner:
                lines.append(
                    dict(
                        type=kind,
                        id=winner.id,
                        name=winner.name,
                        amount=money(best),
                        description=winner.name,
                    )
                )
                saving += best
                if kind == "coupon":
                    chosen = claims.pop(winner.id)
        totals[mid] = (subtotal, saving, chosen)
        gross += subtotal
        discount += saving
    preview = dict(
        total_amount=money(gross),
        discount_amount=money(discount),
        pay_amount=money(gross - discount),
        lines=lines,
    )
    cart = dict(
        items=items,
        total=float(gross),
        summary=dict(
            selectedCount=sum(r.quantity for r in rows if r.selected),
            totalAmount=money(gross),
            discountAmount=money(discount),
            payAmount=money(gross - discount),
        ),
    )
    return cart, preview, groups, totals


def cart(db, uid):
    return quote(db, uid, cart_rows(db, uid))[0]


def preview(db, uid):
    return quote(db, uid, cart_rows(db, uid))[1]


def order_view(db, o):
    m = db.get(Merchant, o.merchant_id)
    reviewed = set(db.scalars(select(Review.order_item_id).filter_by(order_id=o.id)))
    items = [
        dict(
            reviewed=r.id in reviewed,
            order_item_id=r.id,
            product_id=r.product_id,
            name=r.name,
            sku_id=r.sku_id,
            image_url=r.image_url,
            price=money(r.price),
            quantity=r.quantity,
            merchant_id=o.merchant_id,
            merchant_name=m.name if m else "",
        )
        for r in db.scalars(select(OrderItem).filter_by(order_id=o.id))
    ]
    return dict(
        order_id=o.id,
        order_no=o.id,
        account_id=o.account_id,
        merchant_id=o.merchant_id,
        merchant_name=m.name if m else "",
        status=o.status,
        total=float(o.total),
        total_amount=money(o.total),
        discount_amount=money(o.discount),
        pay_amount=money(o.total - o.discount),
        payment_deadline_at=iso(o.deadline),
        cancel_reason=o.cancel_reason or "",
        items=items,
        item_count=len(items),
        created_at=iso(o.created_at),
        updated_at=iso(o.updated_at or o.created_at),
    )


def reserve(db, model, ident, quantity):
    res = db.execute(
        update(model)
        .where(model.id == ident, model.stock >= quantity)
        .values(stock=model.stock - quantity)
    )
    check(res.rowcount == 1, "库存不足，请刷新购物车", "out_of_stock", 409)


def checkout(db, uid, key="", only=None):
    rows = cart_rows(db, uid, True)
    if key:
        prior = locked(db, Checkout, account_id=uid, request_key=key)
        if prior:
            return [
                order_view(db, o)
                for o in db.scalars(select(Order).filter_by(checkout_id=prior.id).with_for_update())
            ]
    if only:
        check(set(only) <= {r.id for r in rows}, "购物车项目已变化")
        for r in rows:
            r.selected = r.id in only
    check(any(r.selected for r in rows), "购物车为空或没有勾选商品", "empty_cart")
    batch = Checkout(id=new_id("ck"), account_id=uid, request_key=key or new_id("req"))
    db.add(batch)
    db.flush()
    for r in sorted((r for r in rows if r.selected), key=lambda r: r.product_id):
        check(locked(db, Product, id=r.product_id), "商品不存在")
        if r.sku_id:
            check(locked(db, SKU, id=r.sku_id), "规格不存在")
    _, _, groups, totals = quote(db, uid, rows, True)
    orders = []
    for mid, entries in groups.items():
        subtotal, saving, coupon = totals[mid]
        o = Order(
            id=new_id("order"),
            account_id=uid,
            checkout_id=batch.id,
            merchant_id=mid,
            status="pending_payment",
            total=subtotal,
            discount=saving,
            deadline=now() + timedelta(minutes=30),
        )
        db.add(o)
        db.flush()
        if coupon:
            result = db.execute(
                update(Claim)
                .where(Claim.id == coupon.id, Claim.order_id.is_(None))
                .values(order_id=o.id, used_at=now())
            )
            check(result.rowcount == 1, "优惠券状态已变化，请重试")
        for r, p, unit, _ in entries:
            reserve(db, Product, p.id, r.quantity)
            if r.sku_id:
                reserve(db, SKU, r.sku_id, r.quantity)
            db.add(
                OrderItem(
                    id=new_id("item"),
                    order_id=o.id,
                    product_id=p.id,
                    sku_id=r.sku_id,
                    name=p.name,
                    image_url=p.image_url,
                    price=unit,
                    quantity=r.quantity,
                )
            )
            db.delete(r)
        db.add(Payment(id=new_id("pay"), order_id=o.id, amount=subtotal - saving))
        orders.append(o)
    changed(db)
    db.flush()
    return [order_view(db, o) for o in orders]


def transition(db, oid, action, uid=None, merchant=None, reason=""):
    o = locked(db, Order, id=oid)
    check(
        o and (uid is None or o.account_id == uid) and (merchant is None or o.merchant_id == merchant),
        "订单不存在",
        "not_found",
        404,
    )
    steps = {
        "pay": ("pending_payment", "pending_ship"),
        "cancel": ("pending_payment", "canceled"),
        "expire": ("pending_payment", "closed_timeout"),
        "ship": ("pending_ship", "shipped"),
        "receive": ("shipped", "completed"),
    }
    check(action in steps, "不支持该操作")
    start, end = steps[action]
    if o.status == end:
        return order_view(db, o)
    check(o.status == start, "当前订单状态不允许该操作", "invalid_state", 409)
    if o.deadline and o.deadline <= now() and start == "pending_payment":
        action, end = "expire", "closed_timeout"
    payment = locked(db, Payment, order_id=oid)
    if action == "pay":
        check(payment and payment.status == "pending", "支付记录无效")
        payment.status = "success"
        payment.paid_at = now()
    if action in ("cancel", "expire"):
        o.cancel_reason = reason if action == "cancel" else "支付超时"
        if payment:
            payment.status = "expired" if action == "expire" else "canceled"
        for r in db.scalars(select(OrderItem).filter_by(order_id=oid).order_by(OrderItem.product_id)):
            db.execute(
                update(Product)
                .where(Product.id == r.product_id)
                .values(stock=Product.stock + r.quantity)
            )
            if r.sku_id:
                db.execute(update(SKU).where(SKU.id == r.sku_id).values(stock=SKU.stock + r.quantity))
        db.execute(update(Claim).where(Claim.order_id == oid).values(order_id=None, used_at=None))
        changed(db)
    o.status = end
    o.updated_at = now()
    db.flush()
    return order_view(db, o)


def orders(db, uid=None, merchant=None, oid=None):
    stmt = select(Order).order_by(Order.created_at.desc(), Order.id.desc())
    if uid:
        stmt = stmt.where(Order.account_id == uid)
    if merchant is not None:
        stmt = stmt.where(Order.merchant_id == merchant)
    if oid:
        stmt = stmt.where(Order.id == oid)
    result = []
    for o in db.scalars(stmt):
        if o.status == "pending_payment" and o.deadline and o.deadline <= now():
            transition(db, o.id, "expire", uid, merchant)
        result.append(order_view(db, o))
    return result


def review_view(db, r):
    user = db.get(Account, r.account_id)
    return dict(
        review_id=r.id,
        order_id=r.order_id,
        order_item_id=r.order_item_id,
        product_id=r.product_id,
        account_id=r.account_id,
        username=user.display_name if user else "",
        rating=r.rating,
        content=r.content,
        tags=r.tags,
        status=r.status,
        merchant_reply=r.merchant_reply,
        created_at=iso(r.created_at),
    )


def review(db, uid, oid, iid, rating, content, tags):
    o = locked(db, Order, id=oid, account_id=uid)
    check(o and o.status == "completed", "仅已收货订单可评价")
    item = locked(db, OrderItem, id=iid, order_id=oid)
    check(item and not locked(db, Review, order_item_id=iid), "订单项无效或已经评价")
    check(1 <= rating <= 5 and 0 < len(content.strip()) <= 2000, "请提供评分和评价")
    r = Review(
        id=new_id("review"),
        order_id=oid,
        order_item_id=iid,
        product_id=item.product_id,
        merchant_id=o.merchant_id,
        account_id=uid,
        rating=rating,
        content=content,
        tags=tags,
    )
    db.add(r)
    db.flush()
    return review_view(db, r)
