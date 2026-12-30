import json
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agent.runtime import chunk_text, request_cancel, run_stream, sse_frame
from ..auth import require_roles
from ..catalog import page as paginate
from ..commerce import check, iso, locked, now
from ..db import SessionLocal, get_db, new_id
from ..models import Account, AgentRun, AgentTraceEvent, ChatSession, Message

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])
User = Annotated[Account, Depends(require_roles("user"))]
DB = Annotated[Session, Depends(get_db)]
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class SessionIn(BaseModel):
    title: str = Field("", max_length=128)
    summary: str | None = Field(None, max_length=1024)
    pinned: bool | None = None


class MessageIn(BaseModel):
    content: str = Field(max_length=5000)
    client_message_id: str = Field("", max_length=64)
    reference_run_id: str | None = None
    attachments: list[dict] = Field(default_factory=list, max_length=5)


def view(s):
    return dict(
        session_id=s.id,
        account_id=s.account_id,
        title=s.title,
        summary=s.summary or "",
        message_count=s.turn_count,
        pinned_at=iso(s.pinned_at),
        last_message_at=iso(s.updated_at),
        updated_at=iso(s.updated_at or s.created_at),
        created_at=iso(s.created_at),
    )


def run_view(r):
    return dict(
        run_id=r.id,
        account_id=r.account_id,
        message_id=r.message_id,
        session_id=r.session_id,
        query_title=r.query_title,
        trace_id=r.trace_id,
        status=r.status,
        created_at=iso(r.created_at),
        updated_at=iso(r.created_at),
        content=r.reply,
        blocks=r.reply_blocks or [],
        followups=r.followups or [],
        segments=r.segments or [],
    )


def trace_view(db, r):
    rows = db.scalars(
        select(AgentTraceEvent)
        .filter_by(run_id=r.id)
        .where(AgentTraceEvent.event_type != "raw_observation")
        .order_by(AgentTraceEvent.id)
    )
    return {
        "items": [
            dict(
                seq=e.seq,
                trace_event_id=str(e.id),
                trace_id=r.trace_id,
                account_id=r.account_id,
                run_id=r.id,
                stage=e.stage,
                event_type=e.event_type,
                model=e.payload.get("model", ""),
                status=e.payload.get("status", "ok"),
                duration_ms=e.payload.get("duration_ms", 0),
                payload=e.payload,
                metadata_json=json.dumps(e.payload, ensure_ascii=False),
                created_at=iso(e.created_at),
            )
            for e in rows
        ]
    }


def owned(db, uid, sid):
    s = locked(db, ChatSession, id=sid, account_id=uid, deleted_at=None)
    check(s, "会话不存在", "session_not_found", 404)
    return s


@router.post("/sessions")
def create_session(payload: SessionIn, db: DB, a: User):
    s = ChatSession(
        id=new_id("sess"), account_id=a.id, title=payload.title or "新会话", updated_at=now()
    )
    db.add(s)
    db.commit()
    return view(s)


@router.get("/sessions")
@router.get("/sessions/search")
def sessions(db: DB, a: User, q: str = "", page: int = 1, page_size: int = 50):
    stmt = select(ChatSession).filter_by(account_id=a.id, deleted_at=None)
    if q:
        stmt = stmt.where(
            ChatSession.title.contains(q, autoescape=True)
            | ChatSession.summary.contains(q, autoescape=True)
        )
    return paginate(
        [
            view(s)
            for s in db.scalars(
                stmt.order_by(ChatSession.pinned_at.desc(), ChatSession.updated_at.desc())
            )
        ],
        page,
        page_size,
    )


@router.get("/sessions/{sid}")
def detail(sid: str, db: DB, a: User):
    s = owned(db, a.id, sid)
    msgs = db.scalars(
        select(Message)
        .filter_by(session_id=sid, role="user")
        .order_by(Message.turn_no, Message.created_at)
    )
    runs = db.scalars(
        select(AgentRun).filter_by(session_id=sid).order_by(AgentRun.turn_no, AgentRun.created_at)
    )
    return {
        "session": view(s),
        "messages": [
            dict(
                message_id=m.id,
                content=m.content,
                role=m.role,
                session_id=sid,
                run_id=m.run_id,
                attachments=m.attachments or [],
                created_at=iso(m.created_at),
            )
            for m in msgs
        ],
        "runs": [run_view(r) for r in runs],
    }


@router.patch("/sessions/{sid}")
@router.post("/sessions/{sid}:pin")
def update_session(sid: str, payload: SessionIn, db: DB, a: User):
    s = owned(db, a.id, sid)
    if payload.title:
        s.title = payload.title
    if payload.summary is not None:
        s.summary = payload.summary
    if payload.pinned is not None:
        s.pinned_at = now() if payload.pinned else None
    s.updated_at = now()
    db.commit()
    return view(s)


@router.post("/sessions/{sid}:summarize")
def summarize(sid: str, db: DB, a: User):
    s = owned(db, a.id, sid)
    msgs = db.scalars(
        select(Message).filter_by(session_id=sid, role="user").order_by(Message.turn_no)
    ).all()
    if msgs:
        s.title = msgs[0].content[:28]
        s.summary = " · ".join(m.content[:60] for m in msgs[-6:])
    db.commit()
    return view(s)


@router.delete("/sessions/{sid}")
def delete_session(sid: str, db: DB, a: User):
    s = owned(db, a.id, sid)
    from ..long_memory import clear
    clear(db,a.id,sid)
    s.deleted_at = now()
    db.commit()
    return {"ok": True}


@router.post("/guide-suggestions")
def hints(payload: dict, a: User):
    choices = {
        "cart": ["查看购物车", "帮我算下优惠"],
        "order": ["我的订单在哪里", "如何申请退货"],
        "product": ["这款有什么特点", "有其他同类商品吗"],
    }
    key = next((k for k in choices if k in str(payload.get("page") or payload.get("scene", ""))), "")
    questions = choices.get(key, ["推荐一双通勤鞋", "查看优惠券", "查看购物车"])
    return {
        "items": [{"text": q, "question": q, "id": str(i)} for i, q in enumerate(questions)],
        "questions": questions,
        "suggestions": questions,
        "source": "rules",
    }


def replay(run):
    def frame(event, **kw):
        return sse_frame(event, dict(type=event, run_id=run.id, **kw))

    yield frame("message_start", session_id=run.session_id, trace_id=run.trace_id)
    yield frame("status", stage="duplicate", text="重复请求，已返回原记录", status=run.status)
    for b in run.reply_blocks or []:
        yield frame("block_delta", block=b)
    for piece in chunk_text(run.reply):
        yield frame("text_delta", delta=piece)
    if run.followups:
        yield frame("followups", questions=run.followups)
    yield frame(
        "message_end", content=run.reply, blocks=run.reply_blocks or [], followups=run.followups or []
    )


@router.post("/sessions/{sid}/messages:stream")
def message(sid: str, payload: MessageIn, a: User):
    text = payload.content.strip()
    check(text, "消息内容不能为空", "empty_content")
    key = payload.client_message_id.strip() or None
    with SessionLocal() as db:
        s = owned(db, a.id, sid)
        prior = locked(db, Message, session_id=sid, client_message_id=key, role="user") if key else None
        if prior:
            run = db.get(AgentRun, prior.run_id)
            check(
                run and prior.content == text and (prior.attachments or []) == payload.attachments,
                "重复标识与原请求不一致",
                "id_conflict",
                409,
            )
            check(run.status != "running", "上一条请求仍在处理中", "in_progress", 409)
            return StreamingResponse(replay(run), media_type="text/event-stream", headers=SSE_HEADERS)
        s.turn_count += 1
        s.updated_at = now()
        m = Message(
            id=new_id("msg"),
            session_id=sid,
            account_id=a.id,
            role="user",
            content=text,
            client_message_id=key,
            run_id=new_id("run"),
            turn_no=s.turn_count,
            attachments=payload.attachments,
        )
        run = AgentRun(
            id=m.run_id,
            session_id=sid,
            account_id=a.id,
            trace_id=new_id("trace"),
            message_id=m.id,
            turn_no=s.turn_count,
            query_title=text[:150],
        )
        db.add_all([m, run])
        db.commit()

    def generate():
        with SessionLocal() as session:
            yield from run_stream(
                session,
                session.get(AgentRun, run.id),
                session.get(Message, m.id),
                payload.attachments,
                payload.reference_run_id,
            )

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/runs/{rid}/cancel")
@router.post("/runs/{rid}:cancel", operation_id="cancel_v3")
def cancel(rid: str, db: DB, a: User):
    run = db.get(AgentRun, rid)
    check(run and run.account_id == a.id, "执行不存在", "not_found", 404)
    if run.status == "running":
        request_cancel(rid)
    return {"run_id": rid, "status": "cancel_requested" if run.status == "running" else run.status}


@router.get("/runs/{rid}/trace")
def trace(rid: str, db: DB, a: User):
    run = db.get(AgentRun, rid)
    check(run and run.account_id == a.id, "执行不存在", "not_found", 404)
    return trace_view(db, run)
