"""商家资源必须由当前商家的账号操作。管理员入口单独授权。"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import catalog
from .. import commerce as shop
from ..auth import require_roles
from ..db import get_db, new_id
from ..ingest import Ingestion, doc_view, ingest
from ..models import (
    SKU,
    Account,
    Category,
    KnowledgeDoc,
    Merchant,
    Offer,
    Product,
    Review,
)
from .auth_routes import account_public
from .product_routes import merchant_view

router = APIRouter(prefix="/api/v1", tags=["operations"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[Account, Depends(require_roles("admin"))]
Seller = Annotated[Account, Depends(require_roles("merchant"))]
Manager = Annotated[Account, Depends(require_roles("merchant", "admin"))]
Amount = Annotated[Decimal, Field(ge=0, max_digits=10, decimal_places=2)]


class Status(BaseModel):
    status: Literal[
        "active", "risk", "inactive", "deleted", "visible", "hidden", "shipped", "pending_ship"
    ]


class Variant(BaseModel):
    sku_id: str = ""
    name: str = Field(min_length=1, max_length=128)
    price: Amount
    stock: int = Field(ge=0, le=10000000)
    specs: dict[str, str] = Field(default_factory=dict)


class ProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    category_id: str
    price: Amount
    brand: str = Field("", max_length=80)
    merchant_id: str = ""
    image_url: str = Field("", max_length=512)
    description: str = Field("", max_length=12000)
    stock_quantity: int = Field(ge=0, le=10000000)
    market_price: str = ""
    recommend_reason: str = ""
    selling_points: list[str] = []
    tags: list[str] = []
    risk_notes: list[str] = []
    skus: list[Variant] | None = None


def apply_product(db, p, data):
    shop.check(db.get(Category, data.category_id), "无效类目")
    shop.check(not data.image_url or data.image_url.startswith(("https://", "/api/v1/")), "图片地址无效")
    if p.image_url and p.image_url != data.image_url:
        from ..storage import CACHE_DIR

        path = CACHE_DIR / f"{p.id}.img"
        if path.resolve().is_relative_to(CACHE_DIR.resolve()):
            path.unlink(missing_ok=True)
    for k in ("name", "category_id", "price", "brand", "description", "selling_points", "image_url"):
        setattr(p, k, getattr(data, k))
    p.stock = data.stock_quantity
    p.attributes = data.model_dump(include={"market_price", "tags", "risk_notes", "recommend_reason"})
    db.add(p)
    db.flush()
    if data.skus is not None:
        variants = {s.id: s for s in catalog.skus(db, p.id)}
        for sku in variants.values():
            sku.active = False
        for row in data.skus:
            if row.sku_id:
                shop.check(row.sku_id in variants, "规格不存在")
                s = variants.pop(row.sku_id)
            else:
                s = SKU(id=new_id("sku"), product_id=p.id)
            s.name, s.price, s.stock, s.specs, s.active = row.name, row.price, row.stock, row.specs, True
            db.add(s)
        db.flush()
    active = catalog.skus(db, p.id)
    if active:
        p.stock = sum(s.stock for s in active)
        p.price = min(s.price for s in active)
    catalog.changed(db)
    db.commit()
    return catalog.card(db, p)


@router.get("/admin/accounts")
def accounts(db: DB, a: Admin, page: int = 1, page_size: int = 50):
    return catalog.page([account_public(r) for r in db.scalars(select(Account))], page, page_size)


@router.patch("/admin/accounts/{aid}")
def account_status(aid: str, data: Status, db: DB, a: Admin):
    user = shop.locked(db, Account, id=aid)
    shop.check(
        user
        and user.id != a.id
        and user.role != "admin"
        and user.status != "deleted"
        and data.status in ("active", "inactive", "risk"),
        "无法变更该账号",
    )
    user.status = data.status
    db.commit()
    return account_public(user)


@router.get("/admin/merchants")
def merchants(db: DB, a: Admin, page: int = 1, page_size: int = 50):
    return catalog.page([merchant_view(m) for m in db.scalars(select(Merchant))], page, page_size)


@router.patch("/admin/merchants/{mid}")
def merchant_status(mid: str, data: Status, db: DB, a: Admin):
    m = shop.locked(db, Merchant, id=mid)
    shop.check(m and data.status in ("active", "inactive", "risk"), "商家不存在或状态非法")
    m.status = data.status
    catalog.changed(db)
    db.commit()
    return merchant_view(m)


@router.get("/admin/products")
def admin_products(db: DB, a: Admin, page: int = 1, page_size: int = 50):
    result = catalog.page(db.scalars(select(Product).order_by(Product.id)).all(), page, page_size)
    result["items"] = [catalog.card(db, p) for p in result["items"]]
    return result


@router.patch("/admin/products/{pid}")
def product_status(pid: str, data: Status, db: DB, a: Admin):
    p = shop.locked(db, Product, id=pid)
    shop.check(p and data.status in ("active", "inactive", "risk", "deleted"), "无效商品或状态")
    p.status = data.status
    catalog.changed(db)
    db.commit()
    return catalog.card(db, p)


@router.get("/merchant/products")
def own_products(db: DB, a: Seller, page: int = 1, page_size: int = 50):
    result = catalog.page(
        db.scalars(select(Product).filter_by(merchant_id=a.merchant_id)).all(), page, page_size
    )
    result["items"] = [catalog.card(db, p) for p in result["items"]]
    return result


@router.post("/merchant/products")
def create_product(data: ProductIn, db: DB, a: Seller):
    return apply_product(db, Product(id=new_id("prod"), merchant_id=a.merchant_id), data)


@router.patch("/merchant/products/{pid}")
def update_product(pid: str, data: ProductIn, db: DB, a: Seller):
    p = shop.locked(db, Product, id=pid, merchant_id=a.merchant_id)
    shop.check(p and p.status not in ("risk", "deleted"), "商品不存在或无法编辑")
    return apply_product(db, p, data)


@router.delete("/merchant/products/{pid}")
def remove_product(pid: str, db: DB, a: Seller):
    p = shop.locked(db, Product, id=pid, merchant_id=a.merchant_id)
    shop.check(p, "商品不存在", "not_found", 404)
    p.status = "deleted"
    catalog.changed(db)
    db.commit()
    return {"ok": True}


@router.get("/admin/orders")
def admin_orders(db: DB, a: Admin, page: int = 1, page_size: int = 50):
    rows = shop.orders(db)
    db.commit()
    return catalog.page(rows, page, page_size)


@router.get("/merchant/orders")
def own_orders(db: DB, a: Seller, page: int = 1, page_size: int = 50):
    rows = shop.orders(db, merchant=a.merchant_id)
    db.commit()
    return catalog.page(rows, page, page_size)


def ship(db, oid, mid, data):
    shop.check(data.status == "shipped", "只可对已支付的订单发货")
    row = shop.transition(db, oid, "ship", merchant=mid)
    db.commit()
    return row


@router.patch("/admin/orders/{oid}")
def admin_ship(oid: str, data: Status, db: DB, a: Admin):
    return ship(db, oid, None, data)


@router.patch("/merchant/orders/{oid}")
def merchant_ship(oid: str, data: Status, db: DB, a: Seller):
    return ship(db, oid, a.merchant_id, data)


class Reply(BaseModel):
    reply: str = Field(min_length=1, max_length=1024)


@router.get("/merchant/reviews")
def own_reviews(db: DB, a: Seller, page: int = 1, page_size: int = 50):
    items = db.scalars(select(Review).filter_by(merchant_id=a.merchant_id))
    return catalog.page([shop.review_view(db, r) for r in items], page, page_size)


@router.post("/merchant/reviews/{rid}:reply")
def respond(rid: str, data: Reply, db: DB, a: Seller):
    r = shop.locked(db, Review, id=rid, merchant_id=a.merchant_id)
    shop.check(r, "评价不存在", "not_found", 404)
    r.merchant_reply = data.reply
    db.commit()
    return shop.review_view(db, r)


@router.get("/admin/reviews")
def all_reviews(db: DB, a: Admin, page: int = 1, page_size: int = 50):
    return catalog.page([shop.review_view(db, r) for r in db.scalars(select(Review))], page, page_size)


@router.patch("/admin/reviews/{rid}")
def moderate(rid: str, data: Status, db: DB, a: Admin):
    r = shop.locked(db, Review, id=rid)
    shop.check(r and data.status in ("visible", "hidden", "deleted"), "无效评价或状态")
    r.status = data.status
    db.commit()
    return shop.review_view(db, r)


class OfferIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    threshold_amount: Amount = Decimal(0)
    discount_amount: Amount = Decimal(0)
    discount_rate: Decimal = Field(Decimal(0), ge=0, lt=1, decimal_places=4)
    merchant_id: str = ""
    product_id: str = ""
    category_id: str = ""
    status: Literal["active", "inactive", "expired"] = "active"
    start_at: datetime | None = None
    end_at: datetime | None = None
    total_count: int = Field(1000, ge=1, le=10000000)


def save_offer(db, a, data, kind="promotion", ident=None):
    mid = a.merchant_id if a.role == "merchant" else data.merchant_id
    if data.category_id:
        shop.check(db.get(Category, data.category_id), "活动类目不存在")
    row = shop.locked(db, Offer, id=ident, kind=kind) if ident else Offer(id=new_id(kind), kind=kind)
    shop.check(
        row and (not ident or a.role == "admin" or row.merchant_id == mid),
        "活动不存在",
        "not_found",
        404,
    )
    shop.check(data.discount_amount or data.discount_rate, "缺少优惠金额或比例")
    if mid:
        shop.check(db.get(Merchant, mid), "商家不存在")
    if data.product_id:
        p = db.get(Product, data.product_id)
        shop.check(p and (not mid or p.merchant_id == mid), "商品不可用")
    for k, v in data.model_dump().items():
        if isinstance(v, datetime) and v.tzinfo:
            v = v.astimezone(timezone.utc).replace(tzinfo=None)
        setattr(row, k, v)
    shop.check(not row.start_at or not row.end_at or row.start_at < row.end_at, "起止时间有误")
    row.merchant_id = mid
    db.add(row)
    db.commit()
    return shop.offer_view(row)


@router.get("/admin/promotions")
def all_promos(db: DB, a: Admin, page: int = 1, page_size: int = 50):
    return catalog.page(
        [shop.offer_view(o) for o in db.scalars(select(Offer).filter_by(kind="promotion"))],
        page,
        page_size,
    )


@router.get("/merchant/promotions")
def own_promos(db: DB, a: Seller, page: int = 1, page_size: int = 50):
    rows = db.scalars(select(Offer).filter_by(merchant_id=a.merchant_id, kind="promotion"))
    return catalog.page([shop.offer_view(o) for o in rows], page, page_size)


@router.post("/admin/promotions")
def admin_create(data: OfferIn, db: DB, a: Admin):
    return save_offer(db, a, data)


@router.post("/merchant/promotions")
def merchant_create(data: OfferIn, db: DB, a: Seller):
    return save_offer(db, a, data)


@router.patch("/admin/promotions/{pid}")
def admin_edit(pid: str, data: OfferIn, db: DB, a: Admin):
    return save_offer(db, a, data, ident=pid)


@router.patch("/merchant/promotions/{pid}")
def merchant_edit(pid: str, data: OfferIn, db: DB, a: Seller):
    return save_offer(db, a, data, ident=pid)


@router.post("/admin/coupons")
def issue_coupon(data: OfferIn, db: DB, a: Admin):
    return save_offer(db, a, data, "coupon")


@router.get("/merchant/documents")
def own_docs(db: DB, a: Seller, page: int = 1, page_size: int = 50):
    rows = db.scalars(select(KnowledgeDoc).filter_by(merchant_id=a.merchant_id))
    return catalog.page([doc_view(db, d) for d in rows], page, page_size)


@router.get("/admin/documents")
def all_docs(db: DB, a: Admin, page: int = 1, page_size: int = 50):
    rows = catalog.page(
        db.scalars(select(KnowledgeDoc).order_by(KnowledgeDoc.created_at.desc())).all(), page, page_size
    )
    rows["items"] = [doc_view(db, d) for d in rows["items"]]
    return rows


@router.post("/admin/unstructured-ingestions")
def admin_ingest(data: Ingestion, db: DB, a: Admin):
    return ingest(db, data, data.merchant_id)


@router.post("/merchant/unstructured-ingestions")
def seller_ingest(data: Ingestion, db: DB, a: Seller):
    return ingest(db, data, a.merchant_id)


@router.post("/merchant/documents")
def create_doc(data: Ingestion, db: DB, a: Seller):
    return ingest(db, data, a.merchant_id)["document"]
