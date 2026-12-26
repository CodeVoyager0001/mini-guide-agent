"""BM25 + 向量 RRF 融合 + 标题/词项覆盖重排。仅在当前可见文档中选取证据。"""

import re
from collections import Counter
from functools import lru_cache
from math import log

from sqlalchemy import select

from ..models import KnowledgeChunk, KnowledgeDoc, Merchant, Product
from . import vector


@lru_cache(maxsize=8192)
def terms(text):
    parts = re.findall(r"[a-zA-Z0-9]+", text.lower())
    for block in re.findall(r"[\u4e00-\u9fff]+", text):
        parts.extend(block[i : i + 2] for i in range(len(block) - 1))
    return tuple(parts)


def tokenize(text):
    return set(terms(text))


def bm25(query, documents):
    n = len(documents)
    avg = sum(len(d) for d in documents) / max(n, 1) or 1
    frequencies = [Counter(x) for x in documents]
    idf = {
        t: log(1 + (n - df + 0.5) / (df + 0.5))
        for t in query
        if (df := sum(t in f for f in frequencies))
    }
    return [
        sum(idf[t] * f[t] * 2.2 / (f[t] + 1.2 * (0.25 + 0.75 * len(d) / avg)) for t in idf if t in f)
        for d, f in zip(documents, frequencies)
    ]


def search(db, query, top_k=3):
    tokens = tokenize(query)
    if not tokens or top_k < 1:
        return []
    stmt = (
        select(KnowledgeChunk, KnowledgeDoc)
        .join(KnowledgeDoc)
        .where(
            (KnowledgeDoc.product_id == "")
            | KnowledgeDoc.product_id.in_(
                select(Product.id).where(Product.status == "active", Product.stock > 0)
            ),
            (KnowledgeDoc.merchant_id == "")
            | KnowledgeDoc.merchant_id.in_(select(Merchant.id).where(Merchant.status == "active")),
        )
    )
    rows = db.execute(stmt).all()
    if not rows:
        return []
    # FAQ titles often omit the product name. Index public catalogue metadata
    # alongside the passage, but keep the quoted passage itself unchanged.
    product_ids = {d.product_id for _, d in rows if d.product_id}
    metadata = {}
    if product_ids:
        for p in db.scalars(select(Product).where(Product.id.in_(product_ids))):
            attrs = p.attributes or {}
            metadata[p.id] = terms(" ".join([p.brand, p.name, str(attrs.get("sub_category", ""))]))
    documents = [terms(d.title) * 2 + terms(c.text) + metadata.get(d.product_id, ()) for c, d in rows]
    scores = bm25(tokens, documents)
    sparse = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])[
        : max(60, top_k)
    ]
    dense = vector.nearest("knowledge", query, max(60, top_k))
    positions = {ident: i for i, (ident, sim) in enumerate(dense.items()) if sim > 0.36}
    ranked = {i: 1 / (40 + pos) for pos, i in enumerate(sparse)}
    for i, (chunk, doc) in enumerate(rows):
        if chunk.id in positions:
            ranked[i] = ranked.get(i, 0) + 1 / (40 + positions[chunk.id])
    ordered = sorted(ranked, key=lambda i: -ranked[i])[: max(40, top_k)]
    # A general policy or sizing question should also surface store-wide
    # guidance, even when many model-specific FAQs contain the same words.
    topics = {
        "尺码": r"尺码|脚宽|宽脚|脚型|鞋码|半码|大一码",
        "退换": r"退换|退货|换货",
        "保修": r"保修|质保",
        "发票": r"发票|开票",
    }
    general = [topic for topic, pattern in topics.items() if re.search(pattern, query)]
    if general:
        ordered += [
            i
            for i, (_, d) in enumerate(rows)
            if not d.product_id
            and not d.merchant_id
            and any(t in d.title for t in general)
            and scores[i] > 0
            and i not in ordered
        ][:3]
    learned = vector.rerank(query, [rows[i][1].title + " " + rows[i][0].text for i in ordered])
    result = []
    for pos, i in enumerate(ordered):
        chunk, doc = rows[i]
        overlap = len(tokens.intersection(documents[i])) / len(tokens)
        title = len(tokens.intersection(terms(doc.title))) / len(tokens)
        score = 0.4 * overlap + 0.2 * title + 8 * ranked.get(i, 0) + 0.5 * learned.get(pos, 0)
        if not doc.product_id and not doc.merchant_id and any(t in doc.title for t in general):
            score += 0.21
        result.append(
            dict(
                doc_id=doc.id,
                chunk_id=chunk.id,
                chunkId=chunk.id,
                title=doc.title,
                text=chunk.text,
                snippet=chunk.text,
                source=doc.product_id or doc.id,
                score=round(score, 5),
                bm25=round(scores[i], 4),
                vector=dense.get(chunk.id),
            )
        )
    # Avoid filling the shortlist with near-identical reviews from a single SKU.
    ordered_results = sorted(result, key=lambda x: -x["score"])
    seen = set()
    first, extra = [], []
    for item in ordered_results:
        key = item["source"]
        if key in product_ids and key in seen:
            extra.append(item)
        else:
            first.append(item)
            seen.add(key)
    return (first + extra)[: min(top_k, 100)]
