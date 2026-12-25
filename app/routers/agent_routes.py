from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..agent.runtime import chunk_text, request_cancel, run_stream, sse_frame
from ..auth import require_roles
from ..db import SessionLocal, get_db, new_id
from ..errors import api_error
from ..models import Account, AgentRun, AgentTraceEvent, ChatSession, Message

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])

require_user = require_roles("user")
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class SessionIn(BaseModel):
    title: str = ""


class MessageIn(BaseModel):
    client_message_id: str = ""
    content: str
    attachments: list[dict] = []


@router.post("/sessions")
def create_session(payload: SessionIn, db: Session = Depends(get_db), account: Account = Depends(require_user)):
    session = ChatSession(id=new_id("sess"), account_id=account.id, title=payload.title or "新会话")
    db.add(session)
    db.commit()
    return {"session_id": session.id, "title": session.title}


@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db), account: Account = Depends(require_user)):
    rows = db.execute(
        select(ChatSession).where(ChatSession.account_id == account.id).order_by(ChatSession.created_at.desc())
    ).scalars().all()
    return {"items": [{"session_id": row.id, "title": row.title} for row in rows]}


@router.post("/sessions/{session_id}/messages:stream")
def stream_message(session_id: str, payload: MessageIn, account: Account = Depends(require_user)):
    if not payload.content.strip():
        raise api_error(400, "empty_content", "消息内容不能为空")

    # 注意：流式响应用不了 Depends(get_db) 注入的会话（FastAPI 会在响应开始前关闭它），
    # 单独开一个会话，并在生成器的 finally 里关闭。
    db = SessionLocal()
    try:
        session = db.get(ChatSession, session_id)
        if not session or session.account_id != account.id:
            raise api_error(404, "session_not_found", "会话不存在")

        client_message_id = payload.client_message_id.strip() or None
        message = Message(
            id=new_id("msg"), session_id=session_id, account_id=account.id,
            client_message_id=client_message_id, role="user", content=payload.content.strip(),
        )
        db.add(message)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.execute(
                select(Message).where(
                    Message.session_id == session_id,
                    Message.client_message_id == client_message_id,
                    Message.role == "user",
                )
            ).scalar_one_or_none()
            run = db.get(AgentRun, existing.run_id) if existing and existing.run_id else None
            db.close()

            def duplicate_stream():
                run_id = run.id if run else ""
                reply = run.reply if run else ""
                yield sse_frame("message_start", {
                    "type": "message_start", "run_id": run_id,
                    "session_id": session_id, "trace_id": run.trace_id if run else "",
                })
                yield sse_frame("status", {
                    "type": "status", "run_id": run_id, "stage": "duplicate",
                    "text": "重复请求，已返回已有结果",
                })
                for piece in chunk_text(reply):
                    yield sse_frame("text_delta", {"type": "text_delta", "run_id": run_id, "delta": piece})
                yield sse_frame("message_end", {
                    "type": "message_end", "run_id": run_id,
                    "content": reply, "blocks": [], "followups": [],
                })

            return StreamingResponse(duplicate_stream(), media_type="text/event-stream", headers=SSE_HEADERS)

        run = AgentRun(
            id=new_id("run"), session_id=session_id, account_id=account.id,
            trace_id=new_id("trace"), status="running",
        )
        db.add(run)
        db.commit()
        message.run_id = run.id
        db.commit()
    except Exception:
        db.close()
        raise

    def generate():
        try:
            yield from run_stream(db, run, message, payload.attachments)
        finally:
            db.close()

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, db: Session = Depends(get_db), account: Account = Depends(require_user)):
    run = db.get(AgentRun, run_id)
    if not run or run.account_id != account.id:
        raise api_error(404, "run_not_found", "执行不存在")
    if run.status != "running":
        return {"run_id": run_id, "status": run.status}
    request_cancel(run_id)
    return {"run_id": run_id, "status": "cancel_requested"}


@router.get("/runs/{run_id}/trace")
def run_trace(run_id: str, db: Session = Depends(get_db), account: Account = Depends(require_user)):
    run = db.get(AgentRun, run_id)
    if not run or run.account_id != account.id:
        raise api_error(404, "run_not_found", "执行不存在")
    rows = db.execute(
        select(AgentTraceEvent).where(AgentTraceEvent.run_id == run_id).order_by(AgentTraceEvent.id.asc())
    ).scalars().all()
    return {"items": [
        {
            "seq": row.seq,
            "stage": row.stage,
            "event_type": row.event_type,
            "payload": row.payload,
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]}
