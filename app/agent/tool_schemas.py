"""工具 JSON Schema 注册表：给原生 Function Calling 与 MCP 共用同一份定义。

说明：MCP server 里的 TOOLS 与这里语义一致（本文件是 FC 侧权威版本）。
"""

from . import tool_policy

SCHEMAS: dict[str, dict] = {
    "search_products": {
        "type": "function",
        "function": {
            "name": "search_products",
            "description": "按类目/预算/关键词检索商品库。category 取值：运动鞋服/手机数码/护肤美妆。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "商品名或需求原文"},
                    "negative": {"type": "array", "items": {"type": "string"}},
                    "category": {"type": ["string", "null"]},
                    "budget": {"type": ["number", "null"], "description": "预算上限（元）"},
                    "keywords": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
    "get_product": {
        "type": "function",
        "function": {
            "name": "get_product",
            "description": "读取单个商品详情。",
            "parameters": {
                "type": "object",
                "properties": {"product_id": {"type": "string"}},
                "required": ["product_id"],
            },
        },
    },
    "search_knowledge": {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "检索知识库片段（政策/尺码/保修等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "default": 3},
                },
                "required": ["query"],
            },
        },
    },
    "add_to_cart": {
        "type": "function",
        "function": {
            "name": "add_to_cart",
            "description": "把商品加入当前用户购物车（写操作）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string"},
                    "quantity": {"type": "integer", "default": 1},
                },
                "required": ["product_id"],
            },
        },
    },
}


def schemas_for_intent(intent: str) -> list[dict]:
    allowed = tool_policy.allowed_tools(intent)
    return [schema for name, schema in SCHEMAS.items() if name in allowed]
