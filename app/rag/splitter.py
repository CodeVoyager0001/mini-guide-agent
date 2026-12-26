"""文档切块：把入库文本切成带重叠的小片段（chunk）。

参考项目的 splitter 支持递归/FAQ 等策略；这里保留最小可用版本：
按最大字数切、块间留 overlap，避免关键句被切断在边界。
"""


def split_document(content: str, max_chars: int = 120, overlap: int = 15) -> list[str]:
    if max_chars <= 0 or not 0 <= overlap < max_chars:
        raise ValueError("分块长度必须大于重叠长度")
    text = " ".join(content.split())
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = max(0, end - overlap)
    return chunks
