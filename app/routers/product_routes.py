from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agent import llm
from ..agent.tools import product_dict
from ..db import get_db
from ..errors import api_error
from ..models import Category, Product

router = APIRouter(tags=["catalog"])


@router.get("/api/v1/health")
def health():
    return {"status": "ok", "llm": llm.enabled()}


@router.get("/api/v1/categories")
def categories(db: Session = Depends(get_db)):
    rows = db.execute(select(Category)).scalars().all()
    return {"items": [{"category_id": row.id, "name": row.name} for row in rows]}


@router.get("/api/v1/products")
def products(
    keyword: str = "",
    category_id: str = "",
    budget: float | None = None,
    db: Session = Depends(get_db),
):
    query = select(Product).where(Product.status == "active")
    if category_id:
        query = query.where(Product.category_id == category_id)
    if keyword:
        query = query.where(Product.name.like(f"%{keyword}%"))
    if budget:
        query = query.where(Product.price <= budget)
    rows = db.execute(query.order_by(Product.price.asc())).scalars().all()
    items = []
    for row in rows:
        category = db.get(Category, row.category_id)
        items.append(product_dict(row, category.name if category else ""))
    return {"items": items}


@router.get("/api/v1/products/{product_id}")
def product_detail(product_id: str, db: Session = Depends(get_db)):
    row = db.get(Product, product_id)
    if not row:
        raise api_error(404, "product_not_found", "商品不存在")
    category = db.get(Category, row.category_id)
    return {"product": product_dict(row, category.name if category else "")}
