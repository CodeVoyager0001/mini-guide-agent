from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import storage
from ..auth import require_roles
from ..db import get_db, new_id
from ..errors import api_error
from ..models import Account, StoredFile

router = APIRouter(prefix="/api/v1", tags=["files"])

require_any = require_roles("user", "merchant", "admin")


@router.post("/files")
async def upload_file(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    account: Account = Depends(require_any),
):
    data = await file.read()
    if len(data) > storage.MAX_IMAGE_BYTES:
        raise api_error(413, "payload_too_large", "图片不能超过 5MB")
    ext = storage.ALLOWED_MIME.get(file.content_type or "")
    if ext is None:
        raise api_error(400, "unsupported_type", "仅支持 jpeg/png/webp 图片")
    try:
        image = storage.open_image(data)
    except Exception:  # noqa: BLE001
        raise api_error(400, "invalid_image", "图片解析失败")
    path = storage.save_bytes(data, ext)
    row = StoredFile(
        id=new_id("file"),
        account_id=account.id,
        filename=file.filename or "",
        mime=file.content_type or "",
        size_bytes=len(data),
        path=str(path),
    )
    db.add(row)
    db.commit()
    return {"file_id": row.id, "url": f"/api/v1/files/{row.id}", "width": image.width, "height": image.height}


@router.get("/files/{file_id}")
def get_file(file_id: str, db: Session = Depends(get_db)):
    # 公开读：Web 端 <img> 无法携带 Authorization 头。
    # 生产可改为签名 URL（参考项目用 MinIO 预签名），这里保留最简可用实现。
    row = db.get(StoredFile, file_id)
    if not row:
        raise api_error(404, "file_not_found", "文件不存在")
    path = Path(row.path)
    if not path.exists():
        raise api_error(404, "file_not_found", "文件内容不存在")
    return FileResponse(path, media_type=row.mime or "application/octet-stream")


class ImageSearchIn(BaseModel):
    file_id: str


@router.post("/search/image")
def search_image(payload: ImageSearchIn, db: Session = Depends(get_db), account: Account = Depends(require_any)):
    row = db.get(StoredFile, payload.file_id)
    if not row:
        raise api_error(404, "file_not_found", "文件不存在")
    try:
        image = storage.open_image(Path(row.path).read_bytes())
    except Exception:  # noqa: BLE001
        raise api_error(400, "invalid_image", "图片解析失败")
    items = storage.search_similar(db, image, top_k=3)
    return {"items": items}
