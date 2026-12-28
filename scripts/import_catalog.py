"""Import the reference JSON catalogue, keeping inventory and existing sales intact."""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select

from app import catalog, storage
from app.db import Base, SessionLocal, engine, ensure_schema, new_id
from app.models import (
    SKU,
    Category,
    DataVersion,
    KnowledgeChunk,
    KnowledgeDoc,
    Merchant,
    Product,
)


def documents(row):
    k = row["rag_knowledge"]
    title = row["title"]
    yield "marketing", title + " 商品说明", k["marketing_description"]
    for n, faq in enumerate(k.get("official_faq", []), 1):
        yield f"faq_{n:02d}", faq["question"], faq["answer"]
    for n, r in enumerate(k.get("user_reviews", []), 1):
        yield (
            f"review_{n:02d}",
            title + " 用户评价",
            f"{r['nickname']}，评分 {r['rating']}：{r['content']}",
        )

    for start in range(0, len(row.get("skus", [])), 6):
        group = row["skus"][start : start + 6]
        details = [
            " / ".join(str(v) for v in item["properties"].values()) + f" ¥{item['price']}"
            for item in group
        ]
        yield (
            f"spec_{start // 6:02d}",
            title + " 可选规格与价格",
            title + "：" + "；".join(details) + "。库存及成交价以实时商品详情为准。",
        )


def run(db, folder, merchant="m_demo", initial_stock=30, *, append_only=False):
    counts = Counter()
    paths = sorted(folder.glob("*/data/*.json"))
    if not paths:
        raise ValueError("没有找到 */data/*.json，请检查 DATASET_DIR")
    if not db.get(Merchant, merchant):
        raise ValueError("请先建立对应商家")
    if not db.get(DataVersion, "catalog"):
        db.add(DataVersion(key="catalog"))
    categories = {c.name: c for c in db.scalars(select(Category))}
    for path in paths:
        r = json.loads(path.read_text(encoding="utf-8-sig"))
        pid = r["product_id"]
        if not re.fullmatch(r"[\w-]{1,25}", pid):
            raise ValueError("商品编号无效")
        if append_only:
            if db.get(Product, pid):
                counts["existing"] += 1
                continue
            if any(db.get(SKU, item["sku_id"]) for item in r.get("skus", [])):
                raise ValueError("规格编号已占用 " + pid)
            for suffix, _, _ in documents(r):
                cid = pid + "_ck_" + suffix
                if db.get(KnowledgeDoc, cid) or db.get(KnowledgeChunk, cid):
                    raise ValueError("知识编号已占用 " + cid)
        name = r["category"]
        if name not in categories:
            categories[name] = Category(id=new_id("cat"), name=name)
            db.add(categories[name])
            db.flush()
        p = db.get(Product, pid)
        if p and p.merchant_id != merchant:
            raise ValueError("商品归属冲突 " + pid)
        if not p:
            p = Product(id=pid, merchant_id=merchant, stock=initial_stock)
            db.add(p)
        p.category_id = categories[name].id
        p.name, p.brand, p.price = r["title"], r.get("brand") or "", Decimal(str(r["base_price"]))
        p.image_url = "/api/v1/assets/ecommerce_agent_dataset/" + quote(
            r["image_path"].replace("\\", "/")
        )
        p.description = r["rag_knowledge"]["marketing_description"]
        p.selling_points = [r["sub_category"], p.brand] if p.brand else [r["sub_category"]]
        p.attributes = {"sub_category": r["sub_category"], "tags": [name, r["sub_category"]]}
        sizes = {
            str(v).removesuffix("码")
            for item in r.get("skus", [])
            for k, v in item["properties"].items()
            if k in ("鞋码", "尺码")
        }
        if sizes:
            p.attributes = {**p.attributes, "sizes": sorted(sizes)}
        db.flush()
        counts["products"] += 1
        variants = []
        for item in r.get("skus", []):
            ident = item["sku_id"]
            sku = db.get(SKU, ident)
            if sku and sku.product_id != pid:
                raise ValueError("规格归属冲突 " + ident)
            if not sku:
                sku = SKU(id=ident, product_id=pid, stock=initial_stock)
                db.add(sku)
            sku.specs = item["properties"]
            sku.name = " / ".join(str(v) for v in sku.specs.values())[:128]
            sku.price = Decimal(str(item["price"]))
            variants.append(sku)
            counts["skus"] += 1
        if variants:
            p.stock = sum(s.stock for s in variants if s.active is not False)
            p.price = min(s.price for s in variants)
        for suffix, title, text in documents(r):
            cid = pid + "_ck_" + suffix
            doc = db.get(KnowledgeDoc, cid)
            if doc and (doc.merchant_id != merchant or doc.product_id != pid):
                raise ValueError("文档归属冲突 " + cid)
            doc = doc or KnowledgeDoc(id=cid, merchant_id=merchant, product_id=pid)
            doc.title, doc.content, doc.doc_type = title[:128], text, suffix.partition("_")[0]
            doc.content_hash = hashlib.sha256(text.encode()).hexdigest()
            db.add(doc)
            counts["chunks"] += 1
        db.flush()
        for suffix, _, text in documents(r):
            cid = pid + "_ck_" + suffix
            db.merge(KnowledgeChunk(id=cid, doc_id=cid, seq=0, text=text))
        db.flush()
    if counts["products"]:
        catalog.changed(db)
    db.commit()
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=storage.DATASET)
    parser.add_argument("--merchant", default="m_demo")
    parser.add_argument("--initial-stock", type=int, default=30)
    args = parser.parse_args()
    if args.initial_stock < 0:
        parser.error("初始库存不能为负数")
    Base.metadata.create_all(engine)
    ensure_schema()
    with SessionLocal() as db:
        print(json.dumps(run(db, args.dir, args.merchant, args.initial_stock), ensure_ascii=False))
