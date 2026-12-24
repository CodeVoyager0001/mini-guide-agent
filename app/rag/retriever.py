"""知识检索（RAG 的 R）：中文 2-gram 切分 + 重叠度打分。

这是参考项目"混合检索"的最小版：先全量扫描用 2-gram 命中打分，取 top_k。
数据量大时替换为 Milvus 向量召回 + 重排，接口（search 签名）保持不变。
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KnowledgeChunk, KnowledgeDoc


def tokenize(text: str) -> set[str]:
    tokens: set[str] = set(re.findall(r"[a-zA-Z0-9]+", text.lower()))
    for block in re.findall(r"[\u4e00-\u9fff]+", text):
        for index in range(len(block) - 1):
            tokens.add(block[index:index + 2])
    return tokens


def search(db: Session, query: str, top_k: int = 3) -> list[dict]:
    query_tokens = tokenize(query)
    if not query_tokens:
        return []
    rows = db.execute(select(KnowledgeChunk)).scalars().all()
    scored: list[tuple[float, KnowledgeChunk]] = []
    for chunk in rows:
        overlap = len(query_tokens & tokenize(chunk.text))
        if overlap:
            scored.append((overlap / len(query_tokens), chunk))
    scored.sort(key=lambda item: item[0], reverse=True)

    results: list[dict] = []
    for score, chunk in scored[:top_k]:
        doc = db.get(KnowledgeDoc, chunk.doc_id)
        results.append({
            "doc_id": chunk.doc_id,
            "title": doc.title if doc else "",
            "text": chunk.text,
            "score": round(score, 3),
        })
    return results
