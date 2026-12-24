"""工具策略白名单：意图 → 允许调用的工具集合。

对应参考项目的 tool_policy.go。目的：即使模型"想"越权调用（比如导购意图去查知识库），
运行时也会在真正执行前拒绝并留下 policy.deny 的 trace。
"""
TOOL_POLICY: dict[str, set[str]] = {
    "guide": {"search_products", "get_product"},
    "knowledge_qa": {"search_knowledge"},
    "add_to_cart": {"add_to_cart"},
    "image_search": {"search_by_image"},
    "chit_chat": set(),
}


def allowed_tools(intent: str) -> set[str]:
    return TOOL_POLICY.get(intent, set())


def is_allowed(intent: str, tool: str) -> bool:
    return tool in allowed_tools(intent)
