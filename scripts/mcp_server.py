"""最小 MCP Server（stdio + JSON-RPC 2.0），把项目 4 个只读工具标准化暴露。

协议要点（对应 MCP 规范核心）：
- initialize / notifications/initialized 握手与能力协商
- tools/list 返回 {name, description, inputSchema}
- tools/call 返回 {content:[{type:"text",text:...}], isError}
- stdout 只能输出协议报文（一行一个 JSON），日志一律走 stderr

手工调试：echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python scripts/mcp_server.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import tools, tool_schemas  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.rag import retriever  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"

TOOLS = [
    {
        "name": name,
        "description": schema["function"]["description"],
        "inputSchema": schema["function"]["parameters"],
    }
    for name, schema in tool_schemas.SCHEMAS.items()
    if name != "add_to_cart"
]


def log(message: str) -> None:
    print(f"[mcp-server] {message}", file=sys.stderr)


def call_tool(name: str, arguments: dict) -> tuple[list[dict], bool]:
    if name not in {tool["name"] for tool in TOOLS}:
        raise ValueError("unknown_tool")
    arguments = tool_schemas.validate(name, arguments)
    with SessionLocal() as db:
        if name == "search_products":
            result = tools.search_products(
                db,
                query=arguments.get("query") or "",
                negative=arguments.get("negative", []),
                category_name=arguments.get("category"),
                keywords=arguments.get("keywords") or None,
                budget=arguments.get("budget"),
            )
            return [
                {"type": "text", "text": json.dumps(result.data, ensure_ascii=False)}
            ], not result.ok
        if name == "get_product":
            result = tools.get_product(
                db, product_id=str(arguments.get("product_id", ""))
            )
            return [
                {"type": "text", "text": json.dumps(result.data, ensure_ascii=False)}
            ], not result.ok
        if name == "search_knowledge":
            items = retriever.search(
                db,
                str(arguments.get("query", "")),
                int(arguments.get("top_k") or 3),
            )
            return [
                {"type": "text", "text": json.dumps(items, ensure_ascii=False)}
            ], False
        if name == "search_by_image":
            result = tools.search_by_image(
                db,
                file_path=str(arguments.get("file_path", "")),
                top_k=int(arguments.get("top_k") or 3),
            )
            return [
                {"type": "text", "text": json.dumps(result.data, ensure_ascii=False)}
            ], not result.ok
    raise ValueError(f"unknown tool: {name}")


def handle(request: dict) -> dict | None:
    method = request.get("method", "")
    request_id = request.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "mini-shop-tools", "version": "0.1.0"},
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = request.get("params") or {}
        try:
            content, is_error = call_tool(
                params.get("name", ""), params.get("arguments", {})
            )
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": content, "isError": is_error},
            }
        except Exception as exc:  # noqa: BLE001 —— 工具错误按协议回给客户端，不崩进程
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": f"invalid_arguments: {exc}"
                            if isinstance(exc, tool_schemas.InvalidArguments)
                            else "tool error",
                        }
                    ],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main() -> None:
    log("started (stdio)")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line, object_pairs_hook=tool_schemas.unique_fields)
        except (ValueError, RecursionError):
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "Invalid JSON"},
                    }
                ),
                flush=True,
            )
            continue
        if not isinstance(request, dict):
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Invalid Request"},
                    }
                ),
                flush=True,
            )
            continue
        response = handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    log("stdin closed, exit")


if __name__ == "__main__":
    main()
