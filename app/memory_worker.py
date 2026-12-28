"""Durable SQL outbox, retryable Milvus synchronization and optional LLM extraction."""

import logging
import re
import os
import time

from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from . import long_memory as lm
from .db import SessionLocal
from .models import (
    AgentRun,
    ChatSession,
    MemoryChange,
    MemoryEvent,
    Message,
    UserMemory,
)
from .rag import vector


class Facts(BaseModel):
    features: list[str] = Field(max_length=5)


def process(db):
    now = time.time()
    job = db.scalar(
        select(MemoryChange)
        .filter_by(pending=True)
        .where(MemoryChange.retry_at <= now)
        .order_by(MemoryChange.created)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if not job:
        expired = db.scalar(select(UserMemory).where(UserMemory.expires <= now).limit(1))
        if expired:
            lm.remove(db, lm.profile(db, expired.account_id, True), expired)
            db.commit()
            return True
        db.execute(delete(MemoryEvent).where(MemoryEvent.created < now - 90 * lm.DAY))
        db.commit()
        return False
    try:
        if job.operation == "extract":
            p = lm.profile(db, job.account_id, True)
            run = db.get(AgentRun, job.target)
            if (
                p.learn
                and p.enabled
                and os.getenv("MEMORY_LLM") == "1"
                and run
                and run.account_id == p.account_id
            ):
                msg = db.get(Message, run.message_id)
                chat = db.get(ChatSession, run.session_id)
                if msg and chat and not chat.deleted_at and msg.account_id == p.account_id:
                    result = Facts.model_validate(
                        lm.llm.chat_json(
                            "仅提取用户长期偏爱的商品特性。返回 JSON features 字符串数组，每项须为原文中的肯定短语。",
                            msg.content,
                        )
                    )
                    for v in result.features:
                        if (
                            v in msg.content
                            and not re.search(r"不[^，。]{0,8}" + re.escape(v), msg.content)
                            and v
                            in (
                                "轻便",
                                "轻量",
                                "透气",
                                "缓震",
                                "舒适",
                                "防水",
                                "降噪",
                                "续航",
                                "耐磨",
                                "防滑",
                                "便携",
                                "保湿",
                                "宽楦",
                                "静音",
                            )
                        ):
                            lm.save(
                                db,
                                p,
                                lm.category(msg.content),
                                "feature",
                                v,
                                "model",
                                chat.id,
                            )
        else:
            if not vector.endpoint():
                raise ValueError("offline")
            m = db.scalar(
                select(UserMemory).filter_by(id=job.target, account_id=job.account_id).with_for_update()
            )
            if m:
                text = m.category + lm.LABEL[m.kind] + m.value
                vector.index("memories", [(m.id, vector.embed([text])[0])])
            elif vector.api("collections/has", "memories")["has"]:
                vector.api("entities/delete", "memories", filter='id == "' + job.target + '"')
        job.pending = False
        db.commit()
    except Exception as exc:
        logging.getLogger(__name__).warning("Memory sync retry %s", type(exc).__name__)
        key = job.id
        db.rollback()
        row = db.get(MemoryChange, key)
        if row:
            row.retry_at = now + 60
            db.commit()
    return True


def worker(stop):
    while not stop.is_set():
        try:
            with SessionLocal() as db:
                if process(db):
                    continue
        except Exception:
            logging.getLogger(__name__).exception("Memory queue unavailable")
        stop.wait(5)
