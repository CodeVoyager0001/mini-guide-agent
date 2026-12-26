"""用户购物车、订单和优惠接口。兼容原有 mini 路径。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import commerce as shop
from ..auth import require_roles
from ..catalog import page as paginate
from ..db import get_db
from ..models import Account, Payment, Review

router = APIRouter(prefix="/api/v1", tags=["commerce"])
DB = Annotated[Session, Depends(get_db)]
User = Annotated[Account, Depends(require_roles("user"))]


class AddCartIn(BaseModel):
    product_id: str
    sku_id: str = ""
    quantity: int = Field(1, ge=1, le=999)


class EditCart(BaseModel):
    selected: bool | None = None
    quantity: int | None = Field(None, ge=1, le=999)


class CheckoutIn(BaseModel):
    cart_item_ids: list[str] | None = None
    client_request_id: str = Field("", max_length=100)


class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    content: str = Field(min_length=1, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=20)


@router.get("/cart")
def cart(db: DB, a: User):
    return shop.cart(db, a.id)


@router.get("/cart/discount-preview")
def discount_preview(db: DB, a: User):
    return shop.preview(db, a.id)


@router.post("/cart/items")
def add_item(payload: AddCartIn, db: DB, a: User):
    data = shop.add(db, a.id, payload.product_id, payload.quantity, payload.sku_id)
    response = shop.cart(db, a.id)
    db.commit()
    return {**response, "status": "ok", "cart_item": data, "cart": response}


@router.patch("/cart/items/{item_id}")
def update_item(item_id: str, payload: EditCart, db: DB, a: User):
    shop.edit(db, a.id, item_id, payload.quantity, payload.selected)
    db.commit()
    return shop.cart(db, a.id)


@router.delete("/cart/items/{item_id}")
def remove_item(item_id: str, db: DB, a: User):
    shop.edit(db, a.id, item_id, remove=True)
    db.commit()
    return shop.cart(db, a.id)


def create(db, a, key, payload):
    only = payload.cart_item_ids if payload else None
    shop.check(only != [], "请勾选要结算的商品")
    values = shop.checkout(db, a.id, key or (payload.client_request_id if payload else ""), only)
    db.commit()
    return values


@router.post("/orders:checkout")
def checkout(
    db: DB, a: User, payload: CheckoutIn | None = None, idempotency_key: str = Header("", max_length=100)
):
    return {"items": create(db, a, idempotency_key, payload)}


@router.post("/orders")
def legacy_checkout(
    db: DB, a: User, payload: CheckoutIn | None = None, idempotency_key: str = Header("", max_length=100)
):
    items = create(db, a, idempotency_key, payload)
    return {**items[0], "items": sum(o["item_count"] for o in items), "orders": items}


@router.get("/orders")
def orders(db: DB, a: User, page: int = 1, page_size: int = 50):
    data = shop.orders(db, a.id)
    db.commit()
    return paginate(data, page, page_size)


@router.get("/orders/{oid}")
def order(oid: str, db: DB, a: User):
    items = shop.orders(db, a.id, oid=oid)
    shop.check(items, "订单不存在", "order_not_found", 404)
    db.commit()
    return {**items[0], "order": items[0]}


@router.post("/orders/{oid}:pay")
def pay(oid: str, db: DB, a: User, payload: dict | None = None):
    shop.check((payload or {}).get("method", "mock_balance") == "mock_balance", "仅支持模拟支付")
    o = shop.transition(db, oid, "pay", uid=a.id)
    p = db.scalar(select(Payment).filter_by(order_id=oid))
    db.commit()
    shop.check(o["status"] != "closed_timeout", "订单已超时")
    return {
        "order": o,
        **o,
        "payment": {
            "payment_id": p.id,
            "status": p.status,
            "amount": str(p.amount),
            "method": "mock_balance",
        },
    }


@router.post("/orders/{oid}:cancel")
def cancel(oid: str, db: DB, a: User, payload: dict | None = None):
    data = shop.transition(
        db, oid, "cancel", uid=a.id, reason=str((payload or {}).get("reason", ""))[:250]
    )
    db.commit()
    return data


@router.post("/orders/{oid}:confirm-receipt")
def receive(oid: str, db: DB, a: User):
    data = shop.transition(db, oid, "receive", uid=a.id)
    db.commit()
    return data


@router.post("/orders/{oid}/items/{iid}:review")
def review(oid: str, iid: str, payload: ReviewIn, db: DB, a: User):
    result = shop.review(db, a.id, oid, iid, **payload.model_dump())
    db.commit()
    return result


@router.get("/products/{pid}/reviews")
def reviews(pid: str, db: DB, page: int = 1, page_size: int = 50):
    items = db.scalars(select(Review).filter_by(product_id=pid, status="visible"))
    return paginate([shop.review_view(db, r) for r in items], page, page_size)


@router.get("/promotions")
def promotions(db: DB):
    return paginate(shop.offers(db, "promotion"))


@router.get("/coupons/available")
def coupons(db: DB, a: User):
    return paginate(shop.offers(db, "coupon", a.id))


@router.get("/coupons/mine")
def mine(db: DB, a: User):
    return paginate(shop.offers(db, "coupon", a.id, True))


@router.post("/coupons/{cid}:claim")
def claim(cid: str, db: DB, a: User):
    obj = shop.claim(db, a.id, cid)
    db.commit()
    return obj
