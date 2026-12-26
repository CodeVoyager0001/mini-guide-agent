"""最小 MCP Client：spawn Server 子进程 → initialize → tools/list → tools/call。

协议三步走一遍，就是 Host 侧"把 MCP 工具转成自己工具注册表"的雏形。

示例包含商品搜索和知识检索。
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class McpClient:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "mcp_server.py")],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self._next_id = 0

    def rpc(self, method: str, params: dict | None = None, notify: bool = False) -> dict | None:
        """发一条 JSON-RPC；notify=True 时不带 id、不等响应。"""
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self._next_id += 1
            message["id"] = self._next_id
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        if notify:
            return None
        return json.loads(self.proc.stdout.readline())

    def close(self) -> None:
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


def main() -> None:
    client = McpClient()

    init = client.rpc(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "mini-guide-agent", "version": "1.0.0"},
        },
    )
    print("[1] server:", init["result"]["serverInfo"])
    client.rpc("notifications/initialized", notify=True)

    listed = client.rpc("tools/list")
    print("[2] tools:", [tool["name"] for tool in listed["result"]["tools"]])

    result = client.rpc(
        "tools/call",
        {
            "name": "search_products",
            "arguments": {"category": "运动鞋服", "budget": 500},
        },
    )
    text = result["result"]["content"][0]["text"]
    print("[3] search_products 返回(前120字):", text[:120])

    knowledge = client.rpc(
        "tools/call",
        {
            "name": "search_knowledge",
            "arguments": {"query": "运动鞋尺码怎么选", "top_k": 1},
        },
    )
    print("[4] search_knowledge 返回(前120字):", knowledge["result"]["content"][0]["text"][:120])
    # ─────────────────────────────────────────────────────────────

    client.close()


if __name__ == "__main__":
    main()
