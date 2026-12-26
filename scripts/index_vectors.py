"""Batch upsert vectors. SQL visibility is checked again at read time."""

import argparse
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select

from app import catalog, storage
from app.agent.tools import text_of
from app.db import SessionLocal
from app.models import KnowledgeChunk, KnowledgeDoc
from app.rag import vector


def build(db, kind):
    if not vector.endpoint():
        raise ValueError("请先配置 MILVUS_URL")
    vectors = []
    skipped = []
    if kind == "images":
        for p in db.scalars(catalog.visible()):
            try:
                img = storage.product_image(p)
            except (ValueError, OSError, httpx.HTTPError):
                skipped.append(p.id)
                continue
            vectors.append((p.id, vector.image_vector(img)))
    else:
        if kind == "knowledge":
            rows = [
                (c.id, d.title + " " + c.text)
                for c, d in db.execute(select(KnowledgeChunk, KnowledgeDoc).join(KnowledgeDoc))
            ]
        else:
            rows = [(p.id, text_of(p)) for p in db.scalars(catalog.visible())]
        for i in range(0, len(rows), 8):
            batch = rows[i : i + 8]
            vectors.extend(
                zip([key for key, _ in batch], vector.embed([text for _, text in batch]), strict=True)
            )
    count = vector.index(kind, vectors)
    catalog.changed(db)
    db.commit()
    return dict(kind=kind, indexed=count, skipped=skipped)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=["products", "knowledge", "images", "all"], default="all")
    args = parser.parse_args()
    with SessionLocal() as db:
        for name in ["products", "knowledge", "images"] if args.kind == "all" else [args.kind]:
            print(json.dumps(build(db, name)))
