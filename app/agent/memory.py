"""多轮记忆：最近对话 + 上一轮推荐的商品。

通过会话、轮次、商品类别和显式引用定位历史推荐。
- recent_turns   最近 N 条消息，拼进模型 prompt，让"换成 500 的"这类指代可解
- last_products  最近一次成功的导购 run 的商品卡（来自 reply_blocks），
                 支撑"把第一件加入购物车"这类序号指代
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AgentRun, Message

ORDINAL_WORDS = [
    ("第一", 0),
    ("第1", 0),
    ("第一个", 0),
    ("上一", 0),
    ("前一个", 0),
    ("它", 0),
    ("刚才那个", 0),
    ("刚才那款", 0),
    ("这件", 0),
    ("这款", 0),
    ("这个", 0),
    ("第二", 1),
    ("第2", 1),
    ("第三", 2),
    ("第四", 3),
    ("第五", 4),
    ("第4", 3),
    ("第5", 4),
    ("第3", 2),
]


def recent_turns(db: Session, session_id: str, limit: int = 6, exclude: str = "") -> list[dict]:
    rows = (
        db.execute(
            select(Message)
            .where(Message.session_id == session_id, Message.id != exclude)
            .order_by(
                Message.turn_no.desc(), Message.role.asc(), Message.created_at.desc(), Message.id.desc()
            )
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return [{"role": row.role, "content": row.content[:200]} for row in reversed(rows)]


def last_products(db: Session, session_id: str) -> list[dict]:
    run = (
        db.execute(
            select(AgentRun)
            .where(
                AgentRun.session_id == session_id,
                AgentRun.intent.in_(("guide", "image_search")),
                AgentRun.status == "succeeded",
            )
            .order_by(AgentRun.turn_no.desc(), AgentRun.created_at.desc(), AgentRun.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if not run or not run.reply_blocks:
        return []
    for block in run.reply_blocks:
        if block.get("type") == "product_cards":
            return block.get("items", [])
    return []


def match_ordinal(text: str) -> int | None:
    explicit = re.search(r"第\s*(\d+|[一二三四五六七八九十]+)", text)
    if explicit:
        token = explicit.group(1)
        if token.isdigit():
            return int(token) - 1 if len(token) < 5 else -1
        return "一二三四五六七八九十".find(token) if len(token) == 1 else -1
    for word, index in ORDINAL_WORDS:
        if word in text:
            return index
    return None


def reference(db, session_id, text, run_id=None):
    """无结果的推荐轮是边界，不把上一轮的选项偷换成旧商品。"""
    from .tools import families

    stmt = select(AgentRun).where(
        AgentRun.session_id == session_id,
        AgentRun.status == "succeeded",
        AgentRun.intent.in_(("guide", "image_search")),
    )
    if run_id:
        stmt = stmt.where(AgentRun.id == run_id)
    groups = families(text)
    for r in db.scalars(stmt.order_by(AgentRun.turn_no.desc(), AgentRun.created_at.desc()).limit(12)):
        if (r.plan_json or {}).get("groups"):
            from .task_state import subject
            who = subject(text)
            if not who:
                return [], r.id
            return next((b["items"] for b in r.reply_blocks or []
                         if b.get("subject")==who and b["type"]=="product_cards"),[]),r.id
        products = next(
            (b.get("items", []) for b in r.reply_blocks or [] if b["type"] == "product_cards"), []
        )
        if not products:
            # An empty turn must never resolve a bare ordinal against older results.
            prior = families(r.query_title or "")
            if groups and prior and not set(groups).intersection(prior):
                continue
            return [], r.id
        if not groups:
            return products, r.id
        matches = [p for p in products if any(t in p["name"].lower() for group in groups for t in group)]
        if matches:
            return matches, r.id
    return [], ""


def relevant(db, session_id, current):
    from .tools import families

    if re.search("重新推荐|新话题|不要参考", current.content):
        return []
    history = recent_turns(db, session_id, 12, current.id)
    # Memory management exchanges are not requests for product filters.
    history = [
        item for item in history
        if not re.match(
            r"^(?:请|帮我)?(?:记住|忘记|清空记忆|清除记忆|查看购物偏好|查看长期记忆|已记住|已忘记|当前偏好：)",
            item["content"].strip(),
        )
    ]
    groups = families(current.content)
    if groups:
        history = [
            item for item in history if any(t in item["content"].lower() for g in groups for t in g)
        ]
    return history[-6:]
