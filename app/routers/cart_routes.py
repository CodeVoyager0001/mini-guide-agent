from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agent.tools import add_to_cart
from ..auth import require_roles
from ..db import get_db
from ..errors import api_error
from ..models import Account, CartItem, Product

router = APIRouter(prefix="/api/v1/cart", tags=["cart"])

require_user = require_roles("user")


class AddCartIn(BaseModel):
    product_id: str
    quantity: int = 1


@router.get("")
def get_cart(db: Session = Depends(get_db), account: Account = Depends(require_user)):
    rows = db.execute(select(CartItem).where(CartItem.account_id == account.id)).scalars().all()
    items = []
    total = 0.0
    for row in rows:
        product = db.get(Product, row.product_id)
        if not product:
            continue
        amount = float(product.price) * row.quantity
        total += amount
        items.append({
            "cart_item_id": row.id,
            "product_id": product.id,
            "name": product.name,
            "price": float(product.price),
            "quantity": row.quantity,
            "amount": amount,
            "image_url": product.image_url,
        })
    return {"items": items, "total": round(total, 2)}


@router.post("/items")
def add_item(payload: AddCartIn, db: Session = Depends(get_db), account: Account = Depends(require_user)):
    result = add_to_cart(db, account_id=account.id, product_id=payload.product_id, quantity=max(1, payload.quantity))
    if not result.ok:
        raise api_error(400, result.data.get("error", "add_cart_failed"), "加购失败")
    return {"status": "ok", "cart_item": result.data}
