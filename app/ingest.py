"""Turn merchant-owned sources into searchable, deduplicated documents."""

import hashlib
import json
import os
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from . import catalog
from .commerce import check, iso
from .db import new_id
from .models import KnowledgeChunk, KnowledgeDoc, Merchant, Product
from .rag.splitter import split_document


class Ingestion(BaseModel):
    title: str = Field(min_length=1, max_length=128)
    merchant_id: str = Field("", max_length=40)
    product_id: str = Field("", max_length=40)
    doc_type: str = Field("", max_length=32)
    source_type: Literal["html", "json", "text"] = "text"
    content: str = ""
    html: str = ""
    json_text: str = ""
    source_url: str = Field("", max_length=512)
    force_reindex: bool = False


class Extractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skipped = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "noscript", "template"):
            self.skipped += 1

    def handle_endtag(self, tag):
        if tag in ("style", "script", "noscript", "template"):
            self.skipped = max(0, self.skipped - 1)

    def handle_data(self, data):
        if not self.skipped:
            self.parts.append(data.strip())


def flatten(value):
    if isinstance(value, dict):
        for key, v in value.items():
            yield str(key)
            yield from flatten(v)
    elif isinstance(value, list):
        for v in value:
            yield from flatten(v)
    elif value is not None:
        yield str(value)


def fetch(url):
    hosts = {h.strip().lower() for h in os.getenv("INGEST_HOSTS", "").split(",") if h.strip()}
    try:
        parsed = urlsplit(url)
        check(
            parsed.scheme == "https"
            and parsed.hostname in hosts
            and not parsed.username
            and parsed.port in (None, 443),
            "未授权的来源域名",
        )
        with httpx.stream("GET", url, timeout=5, follow_redirects=False, trust_env=False) as response:
            response.raise_for_status()
            buf = bytearray()
            for part in response.iter_bytes():
                buf.extend(part)
                check(len(buf) <= 2_000_000, "网页过大")
            return buf.decode("utf-8")
    except (httpx.HTTPError, ValueError):
        check(False, "无法读取来源页面")


def doc_view(db, d):
    count = db.scalar(select(func.count()).select_from(KnowledgeChunk).filter_by(doc_id=d.id))
    return dict(
        document_id=d.id,
        merchant_id=d.merchant_id,
        product_id=d.product_id,
        title=d.title,
        doc_type=d.doc_type,
        status="indexed",
        chunk_count=count,
        source_url=d.source_url or "",
        content_hash=d.content_hash,
        created_at=iso(d.created_at),
    )


def ingest(db, data, mid):
    if data.product_id:
        p = db.get(Product, data.product_id)
        check(p and (not mid or p.merchant_id == mid), "商品不存在或不属于该商家")
        mid = p.merchant_id
    if mid:
        check(db.get(Merchant, mid), "商家不存在")
    raw = data.html or data.json_text or data.content
    if not raw and data.source_url:
        raw = fetch(data.source_url)
    try:
        if data.source_type == "html" or data.html:
            parser = Extractor()
            parser.feed(raw)
            parser.close()
            raw = " ".join(parser.parts)
        elif data.source_type == "json" or data.json_text:
            raw = " ".join(flatten(json.loads(raw)))
    except (ValueError, RecursionError):
        check(False, "无法解析文档")
    body = " ".join(raw.split())
    check(body and len(body.encode()) <= 64000 and data.title.strip(), "正文为空或超过 64000 字节")
    digest = hashlib.sha256(body.encode()).hexdigest()
    d = db.scalar(
        select(KnowledgeDoc)
        .filter_by(merchant_id=mid, product_id=data.product_id, content_hash=digest)
        .with_for_update()
    )
    duplicate = bool(d)
    if not d or data.force_reindex:
        if d:
            db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == d.id))
        else:
            d = KnowledgeDoc(
                id=new_id("doc"), merchant_id=mid, product_id=data.product_id, content_hash=digest
            )
        d.title, d.content, d.doc_type, d.source_url = (
            data.title.strip(),
            body,
            data.doc_type or data.source_type,
            data.source_url,
        )
        db.add(d)
        db.flush()
        for i, part in enumerate(split_document(body)):
            db.add(KnowledgeChunk(id=new_id("chunk"), doc_id=d.id, seq=i, text=part))
        catalog.changed(db)
        db.commit()
    return {"document": doc_view(db, d), "duplicate": duplicate, "text_runes": len(body)}
