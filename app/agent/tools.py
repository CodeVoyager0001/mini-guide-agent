from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..db import new_id
from ..models import CartItem, Category, Product
from .. import storage


@dataclass
class ToolResult:
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)


def product_dict(product: Product, category_name: str = "") -> dict:
    return {
        "product_id": product.id,
        "name": product.name,
        "price": float(product.price),
        "stock": product.stock,
        "image_url": product.image_url,
        "description": product.description,
        "selling_points": product.selling_points or [],
        "category_name": category_name,
    }


def search_products(
    db: Session,
    *,
    category_name: str | None = None,
    keywords: list[str] | None = None,
    budget: float | None = None,
    limit: int = 5,
) -> ToolResult:
    query = select(Product).where(Product.status == "active")
    if category_name:
        query = query.join(Category, Product.category_id == Category.id).where(Category.name == category_name)
    if budget:
        query = query.where(Product.price <= budget)
    if keywords and not category_name:
        clauses = []
        for keyword in keywords:
            pattern = f"%{keyword}%"
            clauses.append(Product.name.like(pattern))
            clauses.append(Product.description.like(pattern))
        query = query.where(or_(*clauses))
    rows = db.execute(query.order_by(Product.price.asc()).limit(limit)).scalars().all()
    return ToolResult(True, {"items": [product_dict(row) for row in rows], "count": len(rows)})


def get_product(db: Session, *, product_id: str) -> ToolResult:
    product = db.get(Product, product_id)
    if not product:
        return ToolResult(False, {"error": "product_not_found"})
    category = db.get(Category, product.category_id)
    return ToolResult(True, {"product": product_dict(product, category.name if category else "")})


def find_product_in_text(db: Session, text: str) -> Product | None:
    """从自然语言里粗定位商品名（真实项目里这一步交给模型或向量的实体识别）。"""
    products = db.execute(select(Product).where(Product.status == "active")).scalars().all()
    best: Product | None = None
    best_score = 0
    for product in products:
        tokens = [token for token in product.name.replace(" ", "·").split("·") if token]
        score = sum(len(token) for token in tokens if token in text)
        if product.name in text:
            score += len(product.name)
        if score > best_score:
            best, best_score = product, score
    return best


def get_product_entity(db: Session, product_id: str) -> Product | None:
    """按 ID 取可用商品实体（多轮记忆里用序号还原商品时使用）。"""
    product = db.get(Product, product_id)
    if not product or product.status != "active":
        return None
    return product


def add_to_cart(db: Session, *, account_id: str, product_id: str, quantity: int = 1) -> ToolResult:
    product = db.get(Product, product_id)
    if not product or product.status != "active":
        return ToolResult(False, {"error": "product_not_found"})
    if product.stock < quantity:
        return ToolResult(False, {"error": "out_of_stock", "stock": product.stock})
    existing = db.execute(
        select(CartItem).where(CartItem.account_id == account_id, CartItem.product_id == product_id)
    ).scalar_one_or_none()
    if existing:
        existing.quantity += quantity
    else:
        db.add(CartItem(id=new_id("cart"), account_id=account_id, product_id=product_id, quantity=quantity))
    db.commit()
    total = existing.quantity if existing else quantity
    return ToolResult(True, {"product_id": product.id, "name": product.name, "quantity": total})


def search_by_image(db: Session, *, file_path: str, top_k: int = 3) -> ToolResult:
    """以图找同款：dHash 感知哈希 + 汉明距离（参考项目用 embedding+Milvus，接口同构）。"""
    from PIL import Image as PILImage

    try:
        image = PILImage.open(file_path)
        image.load()
    except Exception:  # noqa: BLE001
        return ToolResult(False, {"error": "invalid_image"})
    matches = storage.search_similar(db, image, top_k=top_k)
    items = []
    for match in matches:
        product = db.get(Product, match["product_id"])
        if not product:
            continue
        category = db.get(Category, product.category_id)
        item = product_dict(product, category.name if category else "")
        item["distance"] = match["distance"]
        items.append(item)
    return ToolResult(True, {"items": items, "count": len(items)})


TOOL_REGISTRY = {
    "search_products": "按类目/预算/关键词检索商品",
    "get_product": "读取单个商品详情",
    "add_to_cart": "把商品加入当前用户购物车",
    "search_knowledge": "检索知识库片段",
    "search_by_image": "以图找同款（感知哈希相似度）",
}
