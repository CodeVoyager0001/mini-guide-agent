"""商品图片、本地或 MinIO 文件、图像向量和 dHash 降级。"""

import io
import json
import os
import threading
import uuid
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image
from sqlalchemy.orm import Session

from .catalog import visible
from .config import ROOT as PROJECT_ROOT
from .models import Product
from .rag import vector

ROOT = Path(__file__).resolve().parents[1]
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR") or ROOT / "uploads")
DATASET = Path(os.getenv("DATASET_DIR") or PROJECT_ROOT / "local-data" / "ecommerce_agent_dataset")
INDEX_LOCK = threading.Lock()
BUCKET = os.getenv("MINIO_BUCKET", "mini-guide")


@lru_cache
def client():
    from minio import Minio

    store = Minio(
        os.environ["MINIO_ENDPOINT"],
        access_key=os.environ["MINIO_ACCESS_KEY"],
        secret_key=os.environ["MINIO_SECRET_KEY"],
        secure=os.getenv("MINIO_SECURE", "false").lower() == "true",
    )
    if not store.bucket_exists(BUCKET):
        store.make_bucket(BUCKET)
    return store


def read_bytes(path):
    if not str(path).startswith("minio:"):
        return Path(path).read_bytes()
    response = client().get_object(BUCKET, path[6:])
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def dataset_asset(path):
    relative = unquote(path).replace("\\", "/").split("ecommerce_agent_dataset/", 1)[-1]
    p = (DATASET / relative).resolve()
    if (
        not p.is_relative_to(DATASET.resolve())
        or p.suffix.lower() not in (".png", ".webp", ".jpeg", ".jpg")
        or not p.is_file()
    ):
        raise ValueError("图片不存在")
    return p


def product_image(product):
    if "ecommerce_agent_dataset/" in product.image_url:
        return open_image(dataset_asset(product.image_url).read_bytes(), max_pixels=25000000)
    ensure_dirs()
    cache_path = CACHE_DIR / f"{product.id}.img"
    if not cache_path.resolve().is_relative_to(CACHE_DIR.resolve()):
        raise ValueError("编号无效")
    if not cache_path.exists():
        parsed = urlsplit(product.image_url)
        if parsed.scheme != "https" or parsed.hostname != "images.unsplash.com":
            raise ValueError("外链未列入商品图片白名单")
        import httpx

        with httpx.stream("GET", product.image_url, timeout=4, follow_redirects=False) as response:
            response.raise_for_status()
            buf = bytearray()
            for piece in response.iter_bytes():
                buf.extend(piece)
                if len(buf) > MAX_IMAGE_BYTES:
                    raise ValueError("商品图片过大")
            open_image(buf)
            cache_path.write_bytes(buf)
    return open_image(cache_path.read_bytes())


CACHE_DIR = UPLOAD_DIR / "cache"
INDEX_FILE = CACHE_DIR / "product_hash_index.json"

MAX_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_MIME = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def ensure_dirs() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def open_image(data: bytes, max_pixels: int = 20000000) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    if image.width * image.height > max_pixels or image.format not in {"JPEG", "WEBP", "PNG"}:
        raise ValueError("图片格式或分辨率超出限制")
    image.load()
    return image


def save_bytes(data: bytes, ext: str) -> Path | str:
    ensure_dirs()
    path = UPLOAD_DIR / f"file_{uuid.uuid4().hex}{ext}"
    if os.getenv("MINIO_ENDPOINT"):
        client().put_object(BUCKET, path.name, io.BytesIO(data), len(data))
        return "minio:" + path.name
    path.write_bytes(data)
    return path


def dhash(image: Image.Image, size: int = 8) -> int:
    gray = image.convert("L").resize((size + 1, size), Image.LANCZOS)
    pixels = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
    bits = 0
    for row in range(size):
        for col in range(size):
            left = pixels[row * (size + 1) + col]
            right = pixels[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _load_index_meta() -> dict:
    if INDEX_FILE.exists():
        try:
            return json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def _save_index_meta(meta: dict) -> None:
    ensure_dirs()
    INDEX_FILE.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def build_product_index(db: Session) -> dict:
    """为所有 active 商品图片计算 dHash（图片下载到本地缓存，失败则跳过）。"""
    ensure_dirs()
    meta = _load_index_meta()
    products = db.scalars(visible().where(Product.stock > 0)).all()
    valid = {}
    for product in products:
        if product.id in meta and meta[product.id]["image_url"] == product.image_url:
            valid[product.id] = meta[product.id]
            continue
        if not product.image_url:
            continue
        try:
            img = product_image(product)
            valid[product.id] = {"hash": dhash(img), "image_url": product.image_url}
        except Exception:
            continue
    meta = valid
    _save_index_meta(meta)
    return meta


def search_similar(
    db: Session, image: Image.Image, top_k: int = 3, max_distance: int = 18
) -> list[dict]:
    hits = vector.nearest("images", image, max(top_k * 4, 10))
    if hits:
        available = {
            p.id: p for p in db.scalars(visible().where(Product.id.in_(hits.keys()), Product.stock > 0))
        }
        ranked = [
            dict(
                product_id=pid,
                name=available[pid].name,
                price=float(available[pid].price),
                image_url=available[pid].image_url,
                distance=round(1 - sim, 5),
            )
            for pid, sim in hits.items()
            if pid in available and sim >= float(os.getenv("IMAGE_MIN_SCORE", ".84"))
        ]
        if ranked:
            return ranked[:top_k]
    with INDEX_LOCK:
        meta = build_product_index(db)
    query_hash = dhash(image)
    scored = []
    for product_id, item in meta.items():
        distance = hamming(query_hash, int(item["hash"]))
        if distance <= max_distance:
            scored.append((distance, product_id))
    scored.sort()
    results = []
    for distance, product_id in scored[:top_k]:
        product = db.get(Product, product_id)
        if product and product.status == "active":
            results.append(
                {
                    "product_id": product.id,
                    "name": product.name,
                    "price": float(product.price),
                    "image_url": product.image_url,
                    "distance": distance,
                }
            )
    return results
