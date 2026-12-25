from app.rag.splitter import split_document

LONG_TEXT = (
    "未拆封商品支持7天无理由退货，运费由买家承担。已拆封的个人护理类商品不支持无理由退货。"
    "质量问题请在签收后48小时内联系商家并提供照片，可选择换货或退款。退款将在商家确认后1-3个工作日原路返回。"
) * 3


def test_empty_content():
    assert split_document("") == []


def test_short_content_single_chunk():
    chunks = split_document("短文本")
    assert len(chunks) == 1


def test_long_content_chunk_count_and_overlap():
    chunks = split_document(LONG_TEXT, max_chars=120, overlap=15)
    assert len(chunks) == 3
    assert all(len(chunk) <= 120 for chunk in chunks)
    # 重叠校验：上一块结尾 15 字 == 下一块开头 15 字
    assert chunks[0][-15:] == chunks[1][:15]
    assert chunks[1][-15:] == chunks[2][:15]
