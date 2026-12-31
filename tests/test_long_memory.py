import time
from types import SimpleNamespace

import pytest

from app import long_memory as lm, memory_worker
from app.models import MemoryChange
from app.rag import vector


@pytest.mark.parametrize(
    "text",
    [
        "这次帮朋友买39码鞋",
        "今天预算500元",
        "我的手机号13800138000，喜欢耐克",
        "给妈妈买38码鞋",
        "临时预算400元",
        "不要记我穿42码",
        "密码123，喜欢耐克",
    ],
)
def test_no_learning(text):
    assert not lm.extract(text)


def test_precedence_and_decay(db):
    p = lm.profile(db, "a", True)
    lm.save(db, p, "鞋", "budget", "500")
    lm.save(db, p, "鞋", "budget", "300", "rule")
    assert lm.recall(db, "a", "跑鞋") == [("budget", "500")]
    assert not lm.recall(db, "a", "预算1000元的跑鞋")
    assert not lm.recall(db, "a", "手机")
    assert not lm.recall(db, "b", "跑鞋")
    assert not lm.recall(db, "a", "无痕推荐跑鞋")
    lm.active(db, "a")[0].expires = time.time() - 1
    db.commit()
    assert not lm.recall(db, "a", "跑鞋")
    assert memory_worker.process(db)
    assert not db.query(lm.UserMemory).count()


def test_vector_scope_retry_and_deletion(db, monkeypatch):
    monkeypatch.setattr(vector, "endpoint", lambda: "fake")
    for uid in ("a", "b"):
        lm.save(db, lm.profile(db, uid, True), "鞋", "like", "耐克")
    db.commit()
    own = lm.active(db, "a")[0].id
    other = lm.active(db, "b")[0].id
    seen = []

    def offline(path, kind, **kw):
        seen.append(kw["filter"])
        raise RuntimeError("offline")

    monkeypatch.setattr(vector, "api", offline)
    assert lm.recall(db, "a", "跑鞋") == [("like", "耐克")]
    assert own in seen[0] and other not in seen[0]
    db.commit()

    def fail(*args):
        raise RuntimeError("offline")

    monkeypatch.setattr(vector, "index", fail)
    memory_worker.process(db)
    assert any(j.retry_at for j in db.query(MemoryChange))
    lm.clear(db, "a")
    db.commit()
    assert not lm.recall(db, "a", "跑鞋")
    assert lm.active(db, "b")


def test_personalized_rank():
    product = SimpleNamespace(price=450, attributes={"sizes": [42]})
    assert lm.boost(product, "nike 轻量", [("like", "耐克"), ("budget", "500"), ("size", "42")]) > 0
    assert lm.boost(product, "红色", [("avoid", "红色")]) < 0


def test_opposite_and_disable(db):
    p = lm.profile(db, "a", True)
    lm.save(db, p, "通用", "like", "耐克")
    lm.save(db, p, "通用", "avoid", "耐克")
    assert lm.recall(db, "a", "推荐运动鞋") == [("avoid", "耐克")]
    p.enabled = False
    db.commit()
    assert not lm.recall(db, "a", "推荐运动鞋")


def test_extraction_worker(db, monkeypatch):
    from app.models import AgentRun, Message, ChatSession

    p = lm.profile(db, "u", True)
    p.learn = True
    db.add(ChatSession(id="s", account_id="u"))
    msg = Message(
        id="m", session_id="s", account_id="u", role="user", content="平时喜欢防滑的跑鞋，不喜欢宽楦"
    )
    run = AgentRun(
        id="r",
        message_id="m",
        account_id="u",
        session_id="s",
        intent="guide",
        status="succeeded",
        trace_id="t",
    )
    db.add_all([msg, run])
    db.commit()
    monkeypatch.setenv("MEMORY_LLM", "1")
    monkeypatch.setattr(lm.llm, "enabled", lambda: True)
    monkeypatch.setattr(lm.llm, "chat_json", lambda *args: {"features": ["防滑", "宽楦", "静音"]})
    lm.observe(db, run, msg.content)
    db.commit()
    assert memory_worker.process(db)
    assert [m.value for m in lm.active(db, "u") if m.source == "model"] == ["防滑"]
    assert lm.behavior(db, "u")["categories"] == {"鞋": 1}


def test_memory_crud_does_not_mix_categories(db):
    lm.command(db, "u", "s", "记住我的手机预算3000元")
    lm.command(db, "u", "s", "记住跑鞋预算500元")
    db.commit()
    assert lm.recall(db, "u", "推荐一部手机") == [("budget", "3000")]
    assert lm.recall(db, "u", "推荐一双跑鞋") == [("budget", "500")]
    assert lm.recall(db, "u", "这次给朋友买跑鞋") == []
    lm.clear(db, "u")
    db.commit()
    assert not lm.recall(db, "u", "推荐一双跑鞋")

def test_explicit_category_beats_conflicting_global_and_expires(db):
    p = lm.profile(db, "a", True)
    lm.save(db, p, "通用", "like", "Nike")
    lm.save(db, p, "鞋", "avoid", "耐克")
    db.commit()
    assert lm.recall(db,"a","推荐跑鞋") == [("avoid","耐克")]
    assert lm.recall(db,"a","推荐外套") == [("like","Nike")]
    next(m for m in lm.active(db,"a") if m.category=="鞋").expires=time.time()-1
    db.commit()
    assert lm.recall(db,"a","推荐跑鞋") == [("like","Nike")]
