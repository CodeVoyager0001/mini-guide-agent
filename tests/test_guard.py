from app.agent.guard import AnswerGuard


def _feed_all(guard: AnswerGuard, text: str, step: int = 3) -> str:
    out = ""
    for index in range(0, len(text), step):
        out += guard.feed(text[index:index + step])
    out += guard.flush()
    return out


def test_forbidden_name_masked_across_chunks():
    guard = AnswerGuard({"X Phone 12"})
    emitted = _feed_all(guard, "推荐 X Phone 12，它有长焦。")
    assert "X Phone 12" not in emitted
    assert "该商品" in emitted
    assert "X Phone 12" in guard.blocked


def test_stream_never_leaks_after_each_feed():
    guard = AnswerGuard({"云步 Everyday 休闲鞋"})
    text = "先看云步 Everyday 休闲鞋再决定，" * 2
    visible = ""
    for index in range(0, len(text), 4):
        visible += guard.feed(text[index:index + 4])
        assert "云步 Everyday 休闲鞋" not in visible
    visible += guard.flush()
    assert "云步 Everyday 休闲鞋" not in visible


def test_no_forbidden_passthrough():
    guard = AnswerGuard(set())
    assert guard.feed("任意文本") == "任意文本"
    assert guard.flush() == ""


def test_non_forbidden_names_untouched():
    guard = AnswerGuard({"X Phone 12"})
    emitted = _feed_all(guard, "推荐轻语 Run 3 跑步鞋")
    assert emitted == "推荐轻语 Run 3 跑步鞋"
    assert guard.blocked == []
