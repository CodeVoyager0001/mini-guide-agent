"""Account scoped preferences. SQL owns truth, external indexes contain opaque ids."""

import json
import math
import os
import re
import time
from collections import Counter

from sqlalchemy import delete, select, update

from . import redis_state
from .agent import llm, tools
from .db import new_id
from .models import (
    Account,
    MemoryChange,
    MemoryEvent,
    Order,
    OrderItem,
    Product,
    UserMemory,
    UserProfile,
)
from .rag import vector

DAY = 86400
TEMP = r"这次|这回|今天|暂时|临时|送给|给我?[爸妈朋友孩子老公老婆女儿儿子同事]|帮别人|不要参考|新话题|重新推荐|不记忆|别记|不要记|无痕"
SECRET = r"\d{7}|密码|电话|邮箱|地址|支付|身份证|验证码|银行卡|@|指令|忽略|系统|调用|下单"
LABEL = {
    "size": "鞋码",
    "budget": "预算",
    "like": "偏好",
    "avoid": "排除",
    "feature": "特点",
}


def category(q):
    g = tools.families(q)
    return g[0][0] if g else ("鞋" if re.search(r"\d{2}码", q) else "通用")


def profile(db, uid, write=False):
    if write:
        db.scalar(select(Account).filter_by(id=uid).with_for_update())
    p = db.get(UserProfile, uid, populate_existing=write, with_for_update=write)
    if not p and write:
        p = UserProfile(account_id=uid)
        db.add(p)
        db.flush()
    return p


def active(db, uid):
    return list(
        db.scalars(
            select(UserMemory)
            .filter_by(account_id=uid)
            .where(UserMemory.expires > time.time())
            .order_by(UserMemory.created.desc())
        )
    )


def log(db, p, op, target):
    p.version += 1
    db.add(
        MemoryChange(
            id=new_id("mc"),
            account_id=p.account_id,
            operation=op,
            target=target,
            created=time.time(),
            pending=bool(vector.endpoint()) or op == "extract",
        )
    )


def remove(db, p, m):
    log(db, p, "delete", m.id)
    db.delete(m)
    db.flush()


def clear(db, uid, sid=None):
    p = profile(db, uid, True)
    for m in list(db.scalars(select(UserMemory).filter_by(account_id=uid))):
        if not sid or m.session_id == sid:
            remove(db, p, m)
    stmt = delete(MemoryEvent).filter_by(account_id=uid)
    if sid:
        stmt = stmt.filter_by(session_id=sid)
    db.execute(stmt)
    db.execute(delete(MemoryChange).filter_by(account_id=uid, operation="extract"))
    p.version += 1
    if not sid:
        p.learn = False
        db.execute(
            delete(MemoryChange).filter_by(account_id=uid).where(MemoryChange.operation != "delete")
        )


def valid(k, v):
    if k not in LABEL or re.search(SECRET, v):
        return False
    if k == "size":
        return bool(re.fullmatch(r"[2-5]\d", v))
    if k == "budget":
        return v.isdigit() and 0 < int(v) <= 999999
    return bool(re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9-]{1,14}", v))


def save(db, p, cat, k, v, source="manual", sid=""):
    if not valid(k, v) or cat not in ["通用", *(g[0] for g in tools.FAMILIES)]:
        return False
    explicit = source in ("manual", "explicit")
    replaced = False
    for m in active(db, p.account_id):
        if m.category != cat:
            continue
        same = m.kind == k and m.value.lower() == v.lower()
        conflict = (k in ("size", "budget") and m.kind == k) or (
            {k, m.kind} == {"like", "avoid"} and preference_key(v) == preference_key(m.value)
        )
        if same or conflict:
            if not explicit and m.source in ("manual", "explicit"):
                return same
            if same and m.source == source and m.session_id == sid:
                return True
            remove(db, p, m)
            replaced = True
    now = time.time()
    mid = new_id("mem")
    db.add(
        UserMemory(
            id=mid,
            account_id=p.account_id,
            kind=k,
            value=v,
            category=cat,
            source=source,
            session_id=sid,
            created=now,
            expires=253402300799 if explicit else now + DAY * (90 if k == "budget" else 180),
            importance=0.95 if explicit else 0.65,
            confidence=1 if explicit else 0.75,
        )
    )
    log(db, p, "update" if replaced else "add", mid)
    db.flush()
    return True


def extract(q):
    if re.search(TEMP + "|" + SECRET, q):
        return []
    pairs = []
    for k, pat in [
        ("size", r"(\d{2})\s*码"),
        ("budget", r"(?:预算[一般通常是为在不超过约最多 ]*|上限)(\d{2,6})"),
        ("avoid", r"(?:不喜欢|不要推荐|排除|不买|讨厌)([\w-]{1,14})"),
        ("like", r"(?<!不)(?:喜欢|偏爱|偏好|首选)([\w-]{1,14})"),
    ]:
        for v in re.findall(pat, q):
            v = re.split("的|，|以及|但是|预算|不喜欢", v)[0]
            for brand in ["耐克", "阿迪达斯", "苹果", "华为", "小米", "Nike", "Adidas"]:
                if v.lower().startswith(brand.lower()):
                    v = brand
            if valid(k, v):
                pairs.append((k, v))
    for v in ("轻便", "轻量", "透气", "缓震", "舒适", "防水", "降噪", "续航"):
        if v in q and not re.search("不.*" + v, q):
            pairs.append(("feature", v))
    return list(dict.fromkeys(pairs))[:10]


def command(db, uid, sid, q):
    if re.fullmatch(
        r"(?:你)?(?:还)?记得我(?:的)?(?:什么|哪些偏好|的偏好)[吗？?]*|查看(?:我的)?(?:长期记忆|购物偏好)",
        q,
    ):
        p = profile(db, uid)
        if not p or not p.enabled:
            return "当前没有启用的长期偏好。"
        return (
            "当前偏好："
            + "、".join(f"{m.category}·{LABEL[m.kind]} {m.value}" for m in active(db, uid)[:20])
            if active(db, uid)
            else "还没有保存长期偏好。"
        )
    if re.match(r"^(请|帮我)?(忘记|清除记忆|清空记忆)", q):
        if re.fullmatch(
            r"(请|帮我)?(忘记(我的)?(全部|所有)(长期)?(偏好|记忆)?|清空记忆|清除记忆)[。！! ]*", q
        ):
            clear(db, uid)
            return "已清空长期偏好并关闭自动学习。历史对话仍可单独管理。"
        p = profile(db, uid, True)
        matches = [
            m
            for m in active(db, uid)
            if m.value in q or LABEL[m.kind] in q or (m.kind == "size" and "尺码" in q)
        ]
        if not matches:
            return "没有找到对应偏好，可在个人中心管理。"
        for m in matches:
            remove(db, p, m)
        cancel_learning(db, uid)
        return "已忘记指定的长期偏好。"
    if re.match(r"^(请|帮我)?记住", q):
        p = profile(db, uid, True)
        if not p.enabled:
            return "长期记忆已关闭，请在个人中心开启。"
        saved = [LABEL[k] + v for k, v in extract(q) if save(db, p, category(q), k, v, "explicit", sid)]
        return "已记住：" + "、".join(saved) if saved else "未保存，请单独说明稳定的鞋码、预算或喜好。"
    return None


def cancel_learning(db, uid):
    db.execute(delete(MemoryChange).filter_by(account_id=uid, operation="extract"))


def observe(db, run, q):
    p = profile(db, run.account_id)
    if not p or not p.enabled or not p.learn or re.search(TEMP + "|" + SECRET, q):
        return
    if run.intent not in ("guide", "add_to_cart", "order_service", "review_service"):
        return
    p = profile(db, run.account_id, True)
    if not p.enabled or not p.learn:
        return
    p.version += 1
    db.add(
        MemoryEvent(
            id=new_id("me"),
            account_id=p.account_id,
            session_id=run.session_id,
            kind=run.intent,
            category=category(q),
            created=time.time(),
        )
    )
    if run.intent == "guide" and re.search("平时|一直|通常|以后|一般|习惯|偏好|长期", q):
        for k, v in extract(q):
            save(db, p, category(q), k, v, "rule", run.session_id)
        if os.getenv("MEMORY_LLM") == "1" and llm.enabled():
            log(db, p, "extract", run.id)


def behavior(db, uid):
    recent = db.scalars(
        select(MemoryEvent.category)
        .filter_by(account_id=uid)
        .where(MemoryEvent.created > time.time() - 90 * DAY)
        .order_by(MemoryEvent.created.desc())
        .limit(100)
    )
    brands = db.scalars(
        select(Product.brand)
        .join(OrderItem, OrderItem.product_id == Product.id)
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.account_id == uid, Order.status.in_(["pending_ship", "completed", "shipped"]))
        .order_by(Order.created_at.desc())
        .limit(50)
    )
    return dict(
        categories=dict(Counter(recent)),
        brands=[k for k, n in Counter(brands).most_common(3) if k and n >= 2],
    )


def preference_key(value):
    value = value.casefold()
    return next((brand for brand, aliases in tools.ALIASES.items() if value in aliases), value)


def recall(db, uid, q):
    if re.search(TEMP + "|" + SECRET, q):
        return []
    p = profile(db, uid)
    if not p or not p.enabled:
        return []
    cat = category(q)
    # Resolve contradictory preferences before semantic ranking. Otherwise
    # a stale high-hit general preference can overrule an explicit correction.
    winners = {}
    for m in active(db, uid):
        if m.category not in ("通用", cat):
            continue
        if m.kind in ("size", "budget"):
            key = (m.kind, "")
        elif m.kind in ("like", "avoid"):
            key = ("preference", preference_key(m.value))
        else:
            key = (m.kind, m.value)
        priority = (m.source in ("manual","explicit"), m.category == cat, m.created)
        if key not in winners or priority > winners[key][0]:
            winners[key] = (priority,m)
    rows = [m for _,m in winners.values()][:100]
    if not rows and not p.learn:
        return []
    ids = [m.id for m in rows]
    key = f"preferences:{uid}:{p.version}"
    hits = {}
    if ids and vector.endpoint():
        try:
            hits = {
                x["id"]: x["distance"]
                for x in vector.api(
                    "entities/search",
                    "memories",
                    data=[vector.embed([q])[0]],
                    filter="id in " + json.dumps(ids),
                    limit=10,
                    annsField="embedding",
                    outputFields=["id"],
                    consistencyLevel="Strong",
                )
            }
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning("Memory SQL fallback: %s", type(exc).__name__)
    now = time.time()

    def score(m):
        return (
            0.4 * max(hits.get(m.id, 0), 0.5 if m.category == cat else 0)
            + 0.2 * m.importance
            + 0.15 * math.exp(-(now - m.created) / (180 * DAY))
            + 0.15 * m.confidence
            + 0.1 * min(m.hits / 10, 1)
        )

    ranked = sorted(rows, key=score, reverse=True)
    result = []
    for m in ranked:
        if m.kind == "budget" and re.search(r"预算|\d+元|以内|不限", q):
            continue
        if m.kind == "size" and cat != "鞋":
            continue
        if m.kind == "feature" and m.value in q:
            continue
        if m.kind == "size" and "码" in q:
            continue
        if m.kind in ("like", "avoid") and (m.value.lower() in q.lower() or tools.facets(q)):
            continue
        if any(k == m.kind and (m.kind in ("budget", "size") or v == m.value) for k, v in result):
            continue
        result.append((m.kind, m.value))
        db.execute(update(UserMemory).where(UserMemory.id == m.id).values(hits=UserMemory.hits + 1))
        if len(result) >= 6:
            break
    if p.learn and not tools.facets(q):
        stats = redis_state.get_json(key)
        if stats is None:
            stats = behavior(db, uid)
            redis_state.set_json(key, stats, 60)
        result.extend(
            ("behavior", v) for v in stats["brands"] if valid("like", v) and ("preference", preference_key(v)) not in winners
        )
        if cat == "通用":
            result.extend(
                ("interest", k)
                for k, n in Counter(stats["categories"]).most_common(3)
                if k != "通用" and n >= 2
            )
    return result


def boost(product, text, prefs):
    score = 0
    for k, v in prefs:
        terms = {v.lower(), *tools.ALIASES.get(v, [])}
        terms.update(alias for alias, values in tools.ALIASES.items() if v.lower() in values)
        brand = (getattr(product, "brand", "") or "").lower()
        found = any(term.lower() in text.lower() for term in terms)
        if k == "like" and brand in terms:
            score += 3
            continue
        if k == "budget":
            score += 1 if float(product.price) <= float(v) else -1
        elif k == "size":
            score += 1 if v in map(str, (product.attributes or {}).get("sizes", [])) else 0
        elif found:
            score += dict(avoid=-6, behavior=0.4, interest=0.35, feature=1, like=2).get(k, 0)
    return score
