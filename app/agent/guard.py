"""流式输出守卫：禁止模型提到本轮候选之外的商品。

原理（对应参考项目的 streamTextFilter）：
- 维护一个"保留尾部"缓冲区，长度 = 最长违禁词 - 1
- 每来一段 delta：先把缓冲里出现的违禁商品名替换为「该商品」，再对外发出安全前缀
- 因为违禁词完整出现时必然落在缓冲内（尾部足够长），客户端永远看不到完整违禁词
"""


class AnswerGuard:
    def __init__(self, forbidden_names: set[str] | None = None):
        self.forbidden = sorted(
            [name for name in (forbidden_names or set()) if name],
            key=len, reverse=True,
        )
        self.maxlen = max((len(name) for name in self.forbidden), default=0)
        self._buffer = ""
        self.blocked: list[str] = []

    def feed(self, delta: str) -> str:
        """喂入一段模型输出，返回可以安全发给客户端的前缀。"""
        if not self.forbidden:
            return delta
        self._buffer += delta
        for name in self.forbidden:
            if name in self._buffer:
                self._buffer = self._buffer.replace(name, "该商品")
                self.blocked.append(name)
        keep = max(self.maxlen - 1, 0)
        if keep == 0:
            out, self._buffer = self._buffer, ""
            return out
        if len(self._buffer) <= keep:
            return ""
        out = self._buffer[:-keep]
        self._buffer = self._buffer[-keep:]
        return out

    def flush(self) -> str:
        out, self._buffer = self._buffer, ""
        return out
