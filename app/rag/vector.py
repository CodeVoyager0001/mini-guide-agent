"""可选向量召回。离线使用特征哈希，配置独立 embedding 服务后使用语义向量。"""

import base64
import hashlib
import io
import logging
import math
import os
import re
from collections import Counter

import httpx
from PIL import Image

log = logging.getLogger("mini_agent.vector")


def endpoint():
    return os.getenv("MILVUS_URL", "").rstrip("/")


def collection(kind):
    prefix = os.getenv("VECTOR_PREFIX", "mini_guide")
    if not re.fullmatch(r"[a-zA-Z_]\w{0,60}", prefix):
        raise ValueError("向量集合前缀不合法")
    provider = "remote" if os.getenv("IMAGE_EMBED_URL" if kind == "images" else "EMBED_URL") else "local"
    return f"{prefix}_{kind}_{provider}"


def api(path, kind, **params):
    token = os.getenv("MILVUS_TOKEN", "")
    headers = {"Authorization": "Bearer " + token} if token else {}
    data = (
        httpx.post(
            endpoint() + "/v2/vectordb/" + path,
            headers=headers,
            json={"collectionName": collection(kind), **params},
            timeout=10,
            trust_env=False,
        )
        .raise_for_status()
        .json()
    )
    if data["code"] != 0:
        raise RuntimeError(str(data.get("message", "Milvus error"))[:200])
    return data.get("data")


def normalize(v):
    length = math.sqrt(sum(x * x for x in v)) or 1
    return [x / length for x in v]


def local_vector(text):
    v = [0.0] * 512
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower())
    features = words + [a + b for a, b in zip(words, words[1:])]
    for term, n in Counter(features).items():
        key = int.from_bytes(hashlib.blake2s(term.encode(), digest_size=4).digest(), "big")
        v[key % len(v)] += (1 if key & 512 else -1) * math.sqrt(n)
    return normalize(v)


def embed(texts):
    url = os.getenv("EMBED_URL")
    if not url:
        return [local_vector(s) for s in texts]
    response = httpx.post(
        url,
        headers={"Authorization": "Bearer " + os.getenv("EMBED_API_KEY", "")},
        json={"model": os.getenv("EMBED_MODEL", "text-embedding-v3"), "input": texts},
        timeout=20,
    ).raise_for_status()
    return [normalize(r["embedding"]) for r in sorted(response.json()["data"], key=lambda r: r["index"])]


def image_vector(image):
    url = os.getenv("IMAGE_EMBED_URL")
    if url:
        b = io.BytesIO()
        image.convert("RGB").save(b, "JPEG")
        src = "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()
        res = httpx.post(
            url,
            headers={"Authorization": "Bearer " + os.getenv("IMAGE_EMBED_KEY", "")},
            json={
                "model": os.getenv("IMAGE_EMBED_MODEL", "multimodal-embedding-v1"),
                "input": {"contents": [{"image": src}]},
            },
            timeout=15,
        ).raise_for_status()
        return normalize(res.json()["output"]["embeddings"][0]["embedding"])
    rgb = image.convert("RGB").resize((64, 64), Image.Resampling.LANCZOS)
    # 2×2 空间直方图，每个区域 3 通道、每通道 16 个分箱。
    values = []
    for y in (0, 32):
        for x in (0, 32):
            hist = rgb.crop((x, y, x + 32, y + 32)).histogram()
            values.extend(sum(hist[i : i + 16]) for i in range(0, 768, 16))
    return normalize(values)


def index(kind, rows):
    if not endpoint():
        raise ValueError("未配置 MILVUS_URL")
    if not rows:
        return 0
    if not api("collections/has", kind)["has"]:
        api(
            "collections/create",
            kind,
            dimension=len(rows[0][1]),
            idType="VarChar",
            autoId=False,
            primaryFieldName="id",
            vectorFieldName="embedding",
            metricType="COSINE",
            params={"max_length": 128},
        )
    api("collections/load", kind)
    for i in range(0, len(rows), 100):
        api("entities/upsert", kind, data=[{"id": k, "embedding": v} for k, v in rows[i : i + 100]])
    return len(rows)


def nearest(kind, query, limit=40):
    if not endpoint():
        return {}
    try:
        v = image_vector(query) if kind == "images" else embed([query])[0]
        hits = api(
            "entities/search",
            kind,
            data=[v],
            annsField="embedding",
            limit=limit,
            outputFields=["id"],
            consistencyLevel="Strong",
        )
        return {x["id"]: float(x["distance"]) for x in hits}
    except (httpx.HTTPError, ValueError, RuntimeError, KeyError, IndexError, TypeError) as exc:
        log.warning("向量查询降级 %s %s", kind, type(exc).__name__)
        return {}


def status():
    data = []
    for kind in ("products", "knowledge", "images"):
        item = {
            "kind": kind,
            "name": collection(kind),
            "row_count": 0,
            "load_state": "disabled",
            "primary_key": "id",
            "vector_key": "embedding",
            "metric_type": "COSINE",
            "dimension": 0,
        }
        if endpoint():
            try:
                desc = api("collections/describe", kind)
                item["row_count"] = int(api("collections/get_stats", kind)["rowCount"])
                item["load_state"] = desc.get("load", "available")
                for field in desc.get("fields", []):
                    if field["name"] == "embedding":
                        params = {kv["key"]: kv["value"] for kv in field.get("params", [])}
                        item["dimension"] = int(
                            params.get("dim") or str(field["type"]).split("(")[-1].rstrip(")")
                        )
            except (httpx.HTTPError, RuntimeError, TypeError, ValueError, KeyError):
                item["load_state"] = "unavailable"
        data.append(item)
    return {
        "enabled": bool(endpoint()),
        "address": endpoint(),
        "collections": data,
        "embedding_provider": "remote" if os.getenv("EMBED_URL") else "local_hash",
    }


def rerank(query, candidates):
    """可选外部精排。候选按调用方输入的顺序返回附加分数。"""
    url = os.getenv("RERANK_URL")
    if not url or not candidates:
        return {}
    try:
        res = httpx.post(
            url,
            json={
                "model": os.getenv("RERANK_MODEL", "bge-reranker-v2-m3"),
                "query": query,
                "documents": candidates,
            },
            headers={"Authorization": "Bearer " + os.getenv("RERANK_KEY", "")},
            timeout=6,
        )
        return {
            r["index"]: float(r["relevance_score"]) for r in res.raise_for_status().json()["results"]
        }
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        log.warning("重排服务不可用，使用本地排序")
        return {}
