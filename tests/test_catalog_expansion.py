import json

from PIL import Image
from sqlalchemy import select

from app import catalog
from app.agent.tools import search_products
from app.models import Merchant, SKU, Product, KnowledgeDoc
from scripts.expand_catalog import stage
from scripts.import_catalog import run


def test_expansion_preserves_stock_and_uses_actual_formats(db, tmp_path):
    db.add(Merchant(id="m_demo", name="店铺"))
    db.commit()
    source = tmp_path / "source"
    folder = source / "鞋" / "data"
    folder.mkdir(parents=True)
    Image.new("RGB", (40, 40), "green").save(source / "shoe.jpg", "WEBP")
    row = dict(
        product_id="ref",
        title="HOKA 测试跑鞋",
        category="运动鞋服",
        brand="HOKA",
        base_price=123,
        image_path="shoe.jpg",
        sub_category="跑鞋",
        skus=[
            dict(sku_id="ref1", properties={"尺码": "42码", "鞋楦": "宽楦"}, price=120),
            dict(sku_id="ref2", properties={"尺码": "42.5码", "鞋楦": "宽楦"}, price=125),
        ],
        rag_knowledge={"marketing_description": "跑鞋说明"},
    )
    (folder / "ref.json").write_text(json.dumps(row))
    scratch = tmp_path / "tmp"
    assert stage(db, source, scratch, tmp_path / "stage") == (1, 0)
    assert run(db, scratch, initial_stock=9, append_only=True)["skus"] == 2
    p = db.get(Product, "ref")
    assert p.price == 120 and p.stock == 18 and p.image_url.endswith(".webp")
    assert p.attributes["sizes"] == ["42", "42.5"]
    assert len(db.scalars(select(KnowledgeDoc)).all()) == 2
    db.get(SKU, "ref1").stock = 0
    p.stock = 9
    p.name = "保留修改"
    db.commit()
    assert stage(db, source, scratch, tmp_path / "stage") == (0, 1)
    run(db, scratch, append_only=True)
    assert p.stock == 9 and p.name == "保留修改"
    lines = catalog.live_options(db, "ref")
    assert len(lines) == 1 and "42.5码" in lines[0] and "42码" not in lines[0]


def test_brand_ranking_respects_shoe_type(db):
    db.add(Merchant(id="m_demo", name="店铺"))
    for key, brand, kind, price in [
        ("a", "甲", "跑鞋", 300),
        ("b", "HOKA", "跑鞋", 500),
        ("c", "HOKA", "篮球鞋", 200),
    ]:
        db.add(Product(id=key, category_id="cat", name=brand + kind, price=price, brand=brand, stock=2))
    db.commit()

    def ids(**kwargs):
        return [p["product_id"] for p in search_products(db, query="推荐跑鞋", **kwargs).data["items"]]

    prefs = [("like", "HOKA")]
    assert ids() == ["a", "b"]
    assert ids(preferences=prefs) == ["b", "a"]
    assert ids(preferences=prefs, budget=400) == ["a"]
