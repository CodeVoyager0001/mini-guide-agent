from fastapi import APIRouter
from pydantic import BaseModel, Field

from .. import long_memory as lm
from ..errors import api_error
from .agent_routes import DB, User

router = APIRouter(prefix="/api/v1/memory", tags=["memory"])


class Settings(BaseModel):
    enabled: bool
    learn: bool


class Preference(BaseModel):
    category: str = Field(default="通用", max_length=30)
    kind: str
    value: str = Field(min_length=1, max_length=14)


@router.get("")
def view(db: DB, a: User):
    p = lm.profile(db, a.id)
    return dict(
        enabled=p.enabled if p else True,
        learn=p.learn if p else False,
        behavior=lm.behavior(db, a.id) if p and p.learn and p.enabled else {},
        items=[
            dict(
                id=m.id,
                kind=m.kind,
                label=lm.LABEL[m.kind],
                category=m.category,
                value=m.value,
                source=m.source,
                hits=m.hits,
                confidence=m.confidence,
                expires=m.expires,
            )
            for m in lm.active(db, a.id)
        ],
    )


@router.patch("")
def settings(body: Settings, db: DB, a: User):
    p = lm.profile(db, a.id, True)
    p.enabled = body.enabled
    p.learn = body.learn and p.enabled
    p.version += 1
    if not p.learn:
        lm.cancel_learning(db, a.id)
    db.commit()
    return {"ok": True}


@router.post("")
def add(body: Preference, db: DB, a: User):
    p = lm.profile(db, a.id, True)
    if not p.enabled or not lm.save(db, p, body.category, body.kind, body.value):
        raise api_error(400, "invalid_memory", "请开启记忆并检查类别和偏好值")
    db.commit()
    return {"ok": True}


@router.delete("")
def purge(db: DB, a: User):
    lm.clear(db, a.id)
    db.commit()
    return {"ok": True}


@router.delete("/{mid}")
def forget(mid: str, db: DB, a: User):
    p = lm.profile(db, a.id, True)
    row = next((m for m in lm.active(db, a.id) if m.id == mid), None)
    if not row:
        raise api_error(404, "missing", "未找到偏好")
    lm.remove(db, p, row)
    lm.cancel_learning(db, a.id)
    db.commit()
    return {"ok": True}


@router.patch("/{mid}")
def edit(mid: str, body: Preference, db: DB, a: User):
    p = lm.profile(db, a.id, True)
    forget_row = next((m for m in lm.active(db, a.id) if m.id == mid), None)
    if not forget_row:
        raise api_error(404, "missing", "未找到偏好")
    lm.remove(db, p, forget_row)
    lm.cancel_learning(db, a.id)
    if not lm.save(db, p, body.category, body.kind, body.value):
        raise api_error(400, "invalid_memory", "偏好值无效")
    db.commit()
    return {"ok": True}
