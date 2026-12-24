"""多轮记忆：最近对话 + 上一轮推荐的商品。

真实项目里这一层是向量记忆检索（参考项目 memory.go）；
这里保留最小可用版本：
- recent_turns   最近 N 条消息，拼进模型 prompt，让"换成 500 的"这类指代可解
- last_products  最近一次成功的导购 run 的商品卡（来自 reply_blocks），
                 支撑"把第一件加入购物车"这类序号指代
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AgentRun, Message

ORDINAL_WORDS = [
    ("第一", 0), ("第1", 0), ("第一个", 0), ("上一", 0), ("前一个", 0),
    ("它", 0), ("这件", 0), ("这款", 0), ("这个", 0),
    ("第二", 1), ("第2", 1), ("第三个", 2), ("第3", 2),
]


def recent_turns(db: Session, session_id: str, limit: int = 6) -> list[dict]:
    rows = db.execute(
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit)
    ).scalars().all()
    return [{"role": row.role, "content": row.content[:200]} for row in reversed(rows)]


def last_products(db: Session, session_id: str) -> list[dict]:
    run = db.execute(
        select(AgentRun)
        .where(AgentRun.session_id == session_id, AgentRun.intent == "guide", AgentRun.status == "succeeded")
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
    ).scalars().first()
    if not run or not run.reply_blocks:
        return []
    for block in run.reply_blocks:
        if block.get("type") == "product_cards":
            return block.get("items", [])
    return []


def match_ordinal(text: str) -> int | None:
    for word, index in ORDINAL_WORDS:
        if word in text:
            return index
    return None
