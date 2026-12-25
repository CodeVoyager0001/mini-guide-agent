from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_roles
from ..db import get_db, new_id
from ..errors import api_error
from ..models import Account, CartItem, Order, OrderItem, Product

router = APIRouter(prefix="/api/v1/orders", tags=["orders"])

require_user = require_roles("user")


def order_dict(order: Order, item_count: int = 0) -> dict:
    return {
        "order_id": order.id,
        "total": float(order.total),
        "status": order.status,
        "item_count": item_count,
        "created_at": order.created_at.isoformat() if order.created_at else "",
    }


@router.post("")
def place_order(db: Session = Depends(get_db), account: Account = Depends(require_user)):
    """购物车结算：整单在一个事务里完成（校验库存→扣减→建单→清空购物车）。"""
    rows = db.execute(select(CartItem).where(CartItem.account_id == account.id)).scalars().all()
    if not rows:
        raise api_error(400, "empty_cart", "购物车为空，无法下单")

    total = 0.0
    pending_items: list[OrderItem] = []
    for row in rows:
        product = db.get(Product, row.product_id)
        if not product or product.status != "active":
            raise api_error(400, "product_unavailable", f"商品已下架：{row.product_id}")
        if product.stock < row.quantity:
            raise api_error(400, "out_of_stock", f"库存不足：{product.name} 仅剩 {product.stock} 件")
        product.stock -= row.quantity
        total += float(product.price) * row.quantity
        pending_items.append(OrderItem(
            id=new_id("oitem"), order_id="", product_id=product.id,
            name=product.name, price=float(product.price), quantity=row.quantity,
        ))

    order = Order(id=new_id("order"), account_id=account.id, total=round(total, 2))
    db.add(order)
    db.flush()
    for item in pending_items:
        item.order_id = order.id
        db.add(item)
    for row in rows:
        db.delete(row)
    db.commit()
    return {"order_id": order.id, "total": float(order.total), "status": order.status,
            "items": len(pending_items)}


@router.get("")
def list_orders(db: Session = Depends(get_db), account: Account = Depends(require_user)):
    orders = db.execute(
        select(Order).where(Order.account_id == account.id).order_by(Order.created_at.desc())
    ).scalars().all()
    items = []
    for order in orders:
        count = len(db.execute(select(OrderItem).where(OrderItem.order_id == order.id)).scalars().all())
        items.append(order_dict(order, count))
    return {"items": items}


@router.get("/{order_id}")
def order_detail(order_id: str, db: Session = Depends(get_db), account: Account = Depends(require_user)):
    order = db.get(Order, order_id)
    if not order or order.account_id != account.id:
        raise api_error(404, "order_not_found", "订单不存在")
    rows = db.execute(select(OrderItem).where(OrderItem.order_id == order.id)).scalars().all()
    detail = order_dict(order, len(rows))
    detail["items"] = [
        {"product_id": row.product_id, "name": row.name, "price": float(row.price), "quantity": row.quantity}
        for row in rows
    ]
    return {"order": detail}
