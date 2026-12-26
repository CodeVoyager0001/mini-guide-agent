"""Offline comparison on a separate, disposable database. No cloud keys needed."""

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def cases(data, name):
    for line in (data / "eval" / (name + ".jsonl")).read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            yield json.loads(line)


def report(name, rows):
    hits = sum(r["ok"] for r in rows)
    latency = sorted(r["ms"] for r in rows)
    summary = {
        "suite": name,
        "total": len(rows),
        "passed": hits,
        "pass_rate": round(hits / max(1, len(rows)), 4),
        "p95_ms": latency[int(0.95 * (len(rows) - 1))] if rows else 0,
    }
    if name == "reference_rag":
        summary.update({f"hit_{k}": sum(0 < r["rank"] <= k for r in rows) for k in (1, 3, 10)})
        summary["mrr_10"] = round(sum(1 / r["rank"] for r in rows if r["rank"]) / max(1, len(rows)), 4)
    print(summary, flush=True)
    return {**summary, "details": rows}


def measure(data, tmp):
    folder = data / "ecommerce_agent_dataset"
    os.environ.update(
        MINI_IGNORE_DOTENV="1",
        MYSQL_DSN="sqlite:///" + str(tmp / "shop.db"),
        DATASET_DIR=str(folder),
        UPLOAD_DIR=str(tmp / "uploads"),
        SEED_ON_START="true",
        REDIS_URL="offline://",
        NACOS_URL="",
        DASHSCOPE_API_KEY="",
        AI_API_KEY="",
        ALT_AI_API_KEY="",
        EMBED_URL="",
        IMAGE_EMBED_URL="",
        RERANK_URL="",
        MILVUS_URL="",
        MINIO_ENDPOINT="",
    )
    from fastapi.testclient import TestClient
    from sqlalchemy import delete

    from app.db import SessionLocal, engine
    from app.main import app
    from app.models import KnowledgeDoc, Product
    from app.rag import retriever
    from app.storage import (
        build_product_index,
        dataset_asset,
        open_image,
        search_similar,
    )
    from scripts.import_catalog import run

    logging.disable(logging.INFO)
    suites = []
    if engine.url.database != str(tmp / "shop.db"):
        raise RuntimeError("未连接临时库")
    with TestClient(app) as client, SessionLocal() as db:
        # Preserve the separately seeded office mouse used by the native memory suite.
        db.execute(delete(Product).where(Product.id != "p_mouse_001"))
        from app.models import KnowledgeChunk

        db.execute(delete(KnowledgeChunk))
        db.execute(delete(KnowledgeDoc))
        print(run(db, folder), flush=True)
        rows = []
        for c in cases(data, "rag_recall_cases"):
            start = time.perf_counter()
            hits = retriever.search(db, c["query"], 10)
            rank = next(
                (
                    i
                    for i, r in enumerate(hits, 1)
                    if r["source"] in c["expected_product_ids"]
                    or r["chunk_id"] in c["expected_chunk_ids"]
                ),
                0,
            )
            rows.append(
                dict(
                    id=c["id"],
                    ok=bool(rank),
                    rank=rank,
                    ms=round((time.perf_counter() - start) * 1000, 1),
                )
            )
        suites.append(report("reference_rag", rows))
        idx = build_product_index(db)
        print("image index", len(idx))
        rows = []
        for c in cases(data, "image_search_cases"):
            if "ecommerce_agent_dataset/" not in c.get("image_url", ""):
                continue
            start = time.perf_counter()
            path = dataset_asset(c["image_url"])
            hits = search_similar(db, open_image(path.read_bytes()), c.get("top_k", 5))
            expected = path.stem.removesuffix("_live")
            ids = [r["product_id"] for r in hits]
            rows.append(
                dict(
                    id=c["id"],
                    ok=expected in ids,
                    ids=ids,
                    ms=round((time.perf_counter() - start) * 1000, 1),
                )
            )
        suites.append(report("reference_image", rows))
        login = client.post(
            "/api/v1/auth/login", json={"username": "demo", "password": "demo123456"}
        ).raise_for_status()
        client.headers["Authorization"] = "Bearer " + login.json()["token"]
        for name in ("agent_e2e_20_scenarios", "agent_no_inventory_cases"):
            rows = []
            for c in cases(data, name):
                sid = (
                    client.post("/api/v1/agent/sessions", json={})
                    .raise_for_status()
                    .json()["session_id"]
                )
                start = time.perf_counter()
                response = client.post(
                    f"/api/v1/agent/sessions/{sid}/messages:stream",
                    json={"content": c["query"], "attachments": c.get("attachments", [])},
                ).raise_for_status()
                events = [json.loads(s[5:]) for s in response.text.splitlines() if s.startswith("data:")]
                end = events[-1]
                answer = end.get("content", "")
                ids = [v for block in end.get("blocks", []) for v in block.get("product_ids", [])]
                ok = not any(e["type"] == "error" for e in events) and not any(
                    t in answer for t in c.get("forbidden_terms", [])
                )
                if c.get("expected_ack_terms"):
                    ok &= any(t in answer for t in c["expected_ack_terms"])
                if c.get("expected_no_product_refs"):
                    ok &= not ids and "<item>" not in answer
                rows.append(
                    dict(
                        id=c["id"],
                        ok=ok,
                        product_ids=ids,
                        ms=round((time.perf_counter() - start) * 1000, 1),
                    )
                )
            suites.append(report(name, rows))
    engine.dispose()
    return suites


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("../project01/quality/data"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        result = measure(args.data.resolve(), Path(folder))
    now = datetime.now(timezone.utc)
    path = ROOT / "eval" / "reports" / now.strftime("reference_%Y%m%d_%H%M%S.json")
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        json.dumps({"generated_at": now.isoformat(), "reports": result}, indent=2), encoding="utf-8"
    )
    print(path)
