from app.agent.tool_policy import allowed_tools, is_allowed


def test_allowed_matrix():
    assert is_allowed("guide", "search_products")
    assert is_allowed("guide", "get_product")
    assert not is_allowed("guide", "search_knowledge")
    assert not is_allowed("guide", "add_to_cart")
    assert is_allowed("knowledge_qa", "search_knowledge")
    assert not is_allowed("knowledge_qa", "search_products")
    assert is_allowed("add_to_cart", "add_to_cart")
    assert is_allowed("image_search", "search_by_image")
    assert not is_allowed("chit_chat", "search_products")
    assert not is_allowed("unknown_intent", "search_products")


def test_unknown_intent_has_no_tools():
    assert allowed_tools("unknown_intent") == set()
