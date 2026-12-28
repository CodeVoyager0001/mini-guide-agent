from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import storage
from ..auth import current_account
from ..commerce import check
from ..db import get_db, new_id
from ..errors import api_error
from ..models import Account, StoredFile

router = APIRouter(prefix="/api/v1", tags=["files"])
DB = Annotated[Session, Depends(get_db)]
User = Annotated[Account, Depends(current_account)]


@router.post("/files")
@router.post("/uploads/avatar")
def upload(request: Request, db: DB, a: User, file: UploadFile = File(...)):
    data = file.file.read(storage.MAX_IMAGE_BYTES + 1)
    check(len(data) <= storage.MAX_IMAGE_BYTES, "图片不能超过 5MB", "payload_too_large", 413)
    try:
        image = storage.open_image(data)
    except Exception:
        raise api_error(400, "invalid_image", "仅接受 JPEG、PNG、WebP 图片")
    mime = "image/" + image.format.lower()
    avatar = request.url.path.endswith("/avatar")
    record = StoredFile(
        id=new_id("file"),
        account_id=a.id,
        filename=(file.filename or "")[:125],
        mime=mime,
        size_bytes=len(data),
        path=str(storage.save_bytes(data, storage.ALLOWED_MIME[mime])),
        purpose="avatar" if avatar else "private",
    )
    url = "/api/v1/" + ("uploads/avatar/" if avatar else "files/") + record.id
    if avatar:
        a.avatar_url = url
    db.add(record)
    db.commit()
    return dict(
        file_id=record.id,
        url=url,
        avatar_url=url if avatar else "",
        width=image.width,
        height=image.height,
        mime_type=mime,
        size_bytes=len(data),
        filename=record.filename,
    )


def owned(db, a, fid):
    f = db.get(StoredFile, fid)
    check(f and (a.role == "admin" or f.account_id == a.id), "图片不存在", "file_not_found", 404)
    return f


def serve(f):
    try:
        return Response(
            storage.read_bytes(f.path),
            media_type=f.mime,
            headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"},
        )
    except OSError:
        raise api_error(404, "file_not_found", "图片不存在")


@router.get("/files/{fid}")
def download(fid: str, db: DB, a: User):
    return serve(owned(db, a, fid))


@router.get("/uploads/avatar/{fid}")
def avatar(fid: str, db: DB):
    f = db.get(StoredFile, fid)
    check(f and f.purpose == "avatar", "头像不存在", "not_found", 404)
    return serve(f)


@router.get("/assets/ecommerce_agent_dataset/{path:path}")
def asset(path: str):
    try:
        return FileResponse(storage.dataset_asset(path), headers={"Cache-Control": "public, max-age=3600"})
    except ValueError:
        raise api_error(404, "asset_not_found", "图片不存在")


class ImageSearchIn(BaseModel):
    file_id: str
    top_k: int = Field(3, ge=1, le=20)


@router.post("/search/image")
def similar(payload: ImageSearchIn, db: DB, a: User):
    f = owned(db, a, payload.file_id)
    image = storage.open_image(storage.read_bytes(f.path))
    items = storage.search_similar(db, image, payload.top_k)
    return {"items": items, "relevance_status": "matched" if items else "no_match"}
