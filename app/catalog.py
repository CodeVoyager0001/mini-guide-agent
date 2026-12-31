from sqlalchemy import select, update

from .models import SKU, Category, DataVersion, Merchant, Product


def page(rows, number=1, size=50):
    size = max(1, min(500, size))
    number = max(1, number)
    start = (number - 1) * size
    return {"items": rows[start : start + size], "total": len(rows), "page": number, "page_size": size}


def changed(db):
    db.execute(
        update(DataVersion).where(DataVersion.key == "catalog").values(version=DataVersion.version + 1)
    )


def visible():
    return (
        select(Product)
        .join(Merchant, Merchant.id == Product.merchant_id)
        .where(Product.status == "active", Merchant.status == "active")
    )


def skus(db, pid):
    return db.scalars(
        select(SKU).where(SKU.product_id == pid, SKU.active.is_(True)).order_by(SKU.price, SKU.id)
    ).all()


def sku_dict(row):
    return {
        "skuId": row.id,
        "sku_id": row.id,
        "productId": row.product_id,
        "skuName": row.name,
        "price": str(row.price),
        "stockQuantity": row.stock,
        "stockStatus": "in_stock" if row.stock else "out_of_stock",
        "specs": row.specs,
    }


def card(db, p, *, variants=None):
    cat = db.get(Category, p.category_id)
    merchant = db.get(Merchant, p.merchant_id)
    if variants is None:
        variants = skus(db, p.id)
    first = next((s for s in variants if s.stock > 0), None)
    attr = p.attributes or {}
    return {
        "product_id": p.id,
        "productId": p.id,
        "name": p.name,
        "price": float(first.price if first else p.price),
        "imageUrl": p.image_url,
        "image_url": p.image_url,
        "imageUrls": [p.image_url] if p.image_url else [],
        "merchantId": p.merchant_id,
        "merchantName": merchant.name if merchant else "",
        "category_name": cat.name if cat else "",
        "categoryId": p.category_id,
        "brand": p.brand,
        "stock": p.stock,
        "stockQuantity": p.stock,
        "stockStatus": "in_stock" if p.stock > 0 and (not variants or first) else "out_of_stock",
        "status": p.status,
        "description": p.description,
        "sellingPoints": p.selling_points,
        "selling_points": p.selling_points,
        "skuId": first.id if first else "",
        "marketPrice": str(attr.get("market_price") or p.price),
        "tags": attr.get("tags", []),
        "recommendReason": attr.get("recommend_reason", ""),
        "riskNotes": attr.get("risk_notes", []),
        "attributes": attr.get("attributes", []),
        "suitableFor": attr.get("suitable_for", []),
        "notSuitableFor": attr.get("not_suitable_for", []),
    }


def ensure_legacy_catalog(db):
    """Backfill only the missing parent of pre-merchant products, even with seeding disabled."""
    legacy = db.scalar(select(Product.id).filter_by(merchant_id="m_demo").limit(1))
    if legacy is None or db.get(Merchant, "m_demo") is not None:
        return
    db.add(Merchant(id="m_demo", name="向导精选"))
    version = db.get(DataVersion, "catalog")
    if version is None:
        db.add(DataVersion(key="catalog"))
    else:
        version.version += 1
    db.commit()


def live_options(db, pid):
    """Group actual rows without inventing a Cartesian product of specs."""
    from collections import defaultdict
    import re

    groups = defaultdict(list)
    for sku in skus(db, pid):
        if sku.stock <= 0:
            continue
        specs = sku.specs or {}
        size = specs.get("鞋码") or specs.get("尺码")
        variant = " / ".join(str(v) for k, v in specs.items() if k not in ("鞋码", "尺码"))
        groups[(variant or ("尺码" if size else sku.name), sku.price)].append(str(size or ""))

    def order(value):
        num = re.search(r"\d+(?:\.\d+)?", value)
        return (float(num[0]) if num else 0, value)

    lines = []
    for (variant, price), sizes in groups.items():
        options = "、".join(sorted(set(filter(None, sizes)), key=order))
        lines.append(f"{variant} · ¥{price}" + (f"：{options}" if options else ""))
    return lines
