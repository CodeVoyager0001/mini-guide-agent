from app.db import new_id
from app.models import KnowledgeChunk, KnowledgeDoc
from app.rag import retriever


def _seed(db):
    invoice_doc = KnowledgeDoc(id=new_id("kdoc"), title="发票开具说明",
                               content="支持电子发票，订单完成后可在详情页申请开具。")
    return_doc = KnowledgeDoc(id=new_id("kdoc"), title="退换货政策",
                              content="未拆封商品支持7天无理由退货，运费由买家承担。")
    db.add_all([invoice_doc, return_doc])
    db.add_all([
        KnowledgeChunk(id=new_id("kc"), doc_id=invoice_doc.id, seq=0, text=invoice_doc.content),
        KnowledgeChunk(id=new_id("kc"), doc_id=return_doc.id, seq=0, text=return_doc.content),
    ])
    db.commit()


def test_search_hits_expected_doc_with_score(db):
    _seed(db)
    results = retriever.search(db, "电子发票怎么开", top_k=2)
    assert results, "应有命中结果"
    assert results[0]["title"] == "发票开具说明"
    assert results[0]["score"] > 0


def test_search_unmatched_query_returns_empty(db):
    _seed(db)
    assert retriever.search(db, "完全无关的词汇组合", top_k=2) == []


def test_single_char_query_has_no_bigram_tokens(db):
    # 已知边界：单字 query 无法产生 2-gram，检索会空
    assert retriever.tokenize("鞋") == set()
    _seed(db)
    assert retriever.search(db, "鞋", top_k=2) == []
