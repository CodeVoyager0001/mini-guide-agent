"""本地文件存储 + 图片相似检索（dHash 感知哈希）。

参考项目用 MinIO + 向量 embedding + Milvus；这里用本地磁盘 + 64 位感知哈希
做"以图找同款"的最小实现：汉明距离越小越相似。接口保持可替换。
"""
import io
import json
import uuid
import urllib.request
from pathlib import Path

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Product

ROOT = Path(__file__).resolve().parents[1]
UPLOAD_DIR = ROOT / "uploads"
CACHE_DIR = UPLOAD_DIR / "cache"
INDEX_FILE = CACHE_DIR / "product_hash_index.json"

MAX_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_MIME = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def ensure_dirs() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def open_image(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def save_bytes(data: bytes, ext: str) -> Path:
    ensure_dirs()
    path = UPLOAD_DIR / f"file_{uuid.uuid4().hex}{ext}"
    path.write_bytes(data)
    return path


def dhash(image: Image.Image, size: int = 8) -> int:
    gray = image.convert("L").resize((size + 1, size), Image.LANCZOS)
    pixels = list(gray.getdata())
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
    products = db.execute(select(Product).where(Product.status == "active")).scalars().all()
    for product in products:
        if product.id in meta:
            continue
        url = product.image_url
        if not url:
            continue
        cache_path = CACHE_DIR / f"{product.id}.img"
        try:
            if not cache_path.exists():
                with urllib.request.urlopen(url, timeout=10) as response:
                    cache_path.write_bytes(response.read())
            image = Image.open(cache_path)
            image.load()
            meta[product.id] = {"hash": dhash(image), "image_url": url}
        except Exception:  # noqa: BLE001 —— 图片不可达则跳过该商品
            continue
    _save_index_meta(meta)
    return meta


def search_similar(db: Session, image: Image.Image, top_k: int = 3, max_distance: int = 18) -> list[dict]:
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
            results.append({
                "product_id": product.id,
                "name": product.name,
                "price": float(product.price),
                "image_url": product.image_url,
                "distance": distance,
            })
    return results
