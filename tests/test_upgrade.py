from types import SimpleNamespace

from app import catalog
from app.agent import memory
from app.models import DataVersion, Merchant, Product


def test_legacy_catalog_without_seeding(db):
    catalog.ensure_legacy_catalog(db)
    assert not db.get(Merchant, "m_demo")
    item = Product(id="legacy", category_id="old", name="旧商品", price=399, stock=43)
    db.add(item)
    db.commit()
    assert not db.scalar(catalog.visible())
    catalog.ensure_legacy_catalog(db)
    assert db.scalar(catalog.visible()) is item
    assert item.stock == 43 and item.price == 399
    version = db.get(DataVersion, "catalog").version
    owner = db.get(Merchant, "m_demo")
    owner.status = "disabled"
    db.commit()
    catalog.ensure_legacy_catalog(db)
    assert not db.scalar(catalog.visible())
    assert db.get(DataVersion, "catalog").version == version


def test_management_history_does_not_constrain_search(monkeypatch):
    ordinary = {"role":"user","content":"找一双跑鞋"}
    monkeypatch.setattr(memory, "recent_turns", lambda *args: [
        {"role":"user","content":"请记住跑鞋预算500元"},
        {"role":"assistant","content":"当前偏好：鞋·预算 500"},
        ordinary,
    ])
    current = SimpleNamespace(id="now",content="推荐一双通勤跑鞋")
    assert memory.relevant(None,"s",current) == [ordinary]
