from typing import Any

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import catalog, configcenter, prompts
from ..auth import require_roles
from ..db import get_db, new_id
from ..errors import api_error
from ..models import (
    Account,
    AgentPromptHistory,
    KnowledgeChunk,
    KnowledgeDoc,
    PromptDraft,
)
from ..rag.splitter import split_document

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

require_admin = require_roles("admin")


class KnowledgeIn(BaseModel):
    title: str
    content: str


@router.post("/knowledge")
def add_knowledge(
    payload: KnowledgeIn, db: Session = Depends(get_db), account: Account = Depends(require_admin)
):
    title = payload.title.strip()
    content = payload.content.strip()
    if len(title) < 2 or len(content) < 10:
        raise api_error(400, "bad_request", "标题至少 2 字，正文至少 10 字")
    doc = KnowledgeDoc(id=new_id("kdoc"), title=title, content=content)
    db.add(doc)
    db.flush()
    chunks = split_document(content)
    for seq, text in enumerate(chunks):
        db.add(KnowledgeChunk(id=new_id("kchunk"), doc_id=doc.id, seq=seq, text=text))
    catalog.changed(db)
    db.commit()
    return {"doc_id": doc.id, "title": title, "chunks": len(chunks)}


@router.get("/knowledge")
def list_knowledge(db: Session = Depends(get_db), account: Account = Depends(require_admin)):
    docs = db.execute(select(KnowledgeDoc).order_by(KnowledgeDoc.created_at.desc())).scalars().all()
    items = []
    for doc in docs:
        chunk_count = db.execute(
            select(func.count()).select_from(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id)
        ).scalar_one()
        items.append({"doc_id": doc.id, "title": doc.title, "chunks": chunk_count})
    return {"items": items}


class ConfigPatchIn(BaseModel):
    value: Any


@router.get("/configs")
def list_configs(page: int = 1, page_size: int = 100, account: Account = Depends(require_admin)):
    return catalog.page(configcenter.all_items(), page, page_size)


@router.patch("/configs/{key}")
def patch_config(key: str, payload: ConfigPatchIn, account: Account = Depends(require_admin)):
    try:
        configcenter.set_value(key, payload.value, updated_by=account.username)
    except KeyError:
        raise api_error(404, "config_not_found", "配置项不存在")
    except httpx.HTTPError:
        raise api_error(503, "nacos_unavailable", "配置中心发布失败")
    except (TypeError, ValueError):
        raise api_error(400, "invalid_value", "配置值类型不合法")
    return next(r for r in configcenter.all_items() if r["key"] == key)


class PromptIn(BaseModel):
    content: str


class PromptRollbackIn(BaseModel):
    version: int


@router.get("/prompts")
def list_prompts(
    page: int = 1,
    page_size: int = 100,
    db: Session = Depends(get_db),
    account: Account = Depends(require_admin),
):
    result = catalog.page(prompts.all_items(), page, page_size)
    for row in result["items"]:
        draft = db.get(PromptDraft, row["key"])
        if draft:
            row.update(content=draft.content, status="draft", updated_at=draft.updated_at.isoformat())
    history = db.scalars(
        select(AgentPromptHistory)
        .where(AgentPromptHistory.action != "seed")
        .order_by(AgentPromptHistory.id.desc())
        .limit(50)
    )
    result["publish_records"] = [record(row) for row in history]
    return result


def record(row):
    return dict(
        record_id=str(row.id),
        prompt_key=row.key,
        prompt_id=row.key,
        version=row.version,
        published_by=row.actor,
        publish_target="runtime",
        created_at=row.created_at.isoformat(),
    )


@router.patch("/prompts/{key}")
def draft_prompt(
    key: str, payload: PromptIn, db: Session = Depends(get_db), account: Account = Depends(require_admin)
):
    if key not in prompts.DEFAULTS:
        raise api_error(404, "prompt_not_found", "提示词不存在")
    if not 1 <= len(payload.content.encode()) <= 64000:
        raise api_error(400, "invalid_prompt", "草稿为空或过长")
    db.merge(PromptDraft(key=key, content=payload.content, actor=account.username))
    db.commit()
    return next(r for r in list_prompts(db=db, account=account)["items"] if r["key"] == key)


@router.post("/prompts/{key}/publish")
def publish_draft(key: str, db: Session = Depends(get_db), account: Account = Depends(require_admin)):
    draft = db.get(PromptDraft, key, with_for_update=True)
    if not draft:
        raise api_error(404, "not_found", "请先保存草稿")
    try:
        version = prompts.publish(key, draft.content, actor=account.username)
    except ValueError as exc:
        raise api_error(400, "invalid_prompt", str(exc))
    db.delete(draft)
    db.commit()
    history = db.scalar(select(AgentPromptHistory).filter_by(key=key, version=version))
    return {"prompt": next(r for r in prompts.all_items() if r["key"] == key), "record": record(history)}


@router.put("/prompts/{key}")
def publish_prompt(key: str, payload: PromptIn, account: Account = Depends(require_admin)):
    try:
        version = prompts.publish(key, payload.content, actor=account.username)
    except KeyError:
        raise api_error(404, "prompt_not_found", "Prompt 不存在")
    except ValueError as exc:
        raise api_error(400, "invalid_prompt", str(exc))
    return {"key": key, "version": version, "length": len(payload.content.strip())}


@router.get("/prompts/{key}/history")
def prompt_history(key: str, account: Account = Depends(require_admin)):
    if key not in prompts.DEFAULTS:
        raise api_error(404, "prompt_not_found", "Prompt 不存在")
    return {"items": prompts.history(key)}


@router.post("/prompts/{key}/rollback")
def rollback_prompt(key: str, payload: PromptRollbackIn, account: Account = Depends(require_admin)):
    try:
        version = prompts.rollback(key, payload.version, actor=account.username)
    except KeyError:
        raise api_error(404, "prompt_not_found", "Prompt 不存在")
    except ValueError as exc:
        raise api_error(400, "invalid_version", str(exc))
    return {"key": key, "version": version}
