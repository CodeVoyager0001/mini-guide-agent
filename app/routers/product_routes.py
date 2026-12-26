from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..agent import llm
from ..catalog import card, sku_dict, skus, visible
from ..catalog import page as paginate
from ..db import get_db
from ..errors import api_error
from ..models import Category, Merchant, Product

router = APIRouter(prefix="/api/v1", tags=["catalog"])
DB = Annotated[Session, Depends(get_db)]


@router.get("/health")
def health():
    return {"status": "ok", "llm": llm.enabled()}


@router.get("/categories/tree")
@router.get("/categories")
def categories(db: DB):
    return paginate(
        [
            dict(category_id=x.id, categoryId=x.id, name=x.name, children=[], parentId="")
            for x in db.scalars(select(Category).order_by(Category.name))
        ],
        1,
        500,
    )


def merchant_view(m):
    return dict(
        merchantId=m.id,
        merchant_id=m.id,
        name=m.name,
        status=m.status,
        description=m.description,
        logoUrl="",
    )


@router.get("/merchants")
def merchants(db: DB, page: int = 1, page_size: int = 50):
    return paginate(
        [merchant_view(m) for m in db.scalars(select(Merchant).filter_by(status="active"))],
        page,
        page_size,
    )


@router.get("/products")
def products(
    db: DB,
    keyword: str = "",
    category_id: str = "",
    budget: float | None = None,
    page: int = 1,
    page_size: int = 100,
    merchant_id: str = "",
):
    stmt = visible()
    if category_id:
        stmt = stmt.where(Product.category_id == category_id)
    if merchant_id:
        stmt = stmt.where(Product.merchant_id == merchant_id)
    if keyword:
        stmt = stmt.where(
            or_(
                Product.name.contains(keyword, autoescape=True),
                Product.brand.contains(keyword, autoescape=True),
            )
        )
    if budget is not None:
        stmt = stmt.where(Product.price <= budget)
    result = paginate(db.scalars(stmt.order_by(Product.price, Product.id)).all(), page, page_size)
    result["items"] = [card(db, p) for p in result["items"]]
    return result


def get_product(db, pid):
    item = db.scalar(visible().where(Product.id == pid))
    if not item:
        raise api_error(404, "product_not_found", "商品不存在")
    return item


@router.get("/products/{pid}")
def detail(pid: str, db: DB):
    data = card(db, get_product(db, pid))
    return {**data, "product": data}


@router.get("/products/{pid}/skus")
def variants(pid: str, db: DB):
    get_product(db, pid)
    return paginate([sku_dict(s) for s in skus(db, pid)])
