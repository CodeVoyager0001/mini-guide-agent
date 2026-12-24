"""端到端验收脚本：health → 登录 → 商品 → 会话 → SSE 导购 → SSE 加购 → trace → 购物车。

用法：.venv\\Scripts\\python.exe scripts\\e2e_check.py
说明：所有请求体用 ensure_ascii 编码为纯 ASCII 的 JSON，避免 Windows 终端编码干扰。
"""
import io
import json
import sys
import urllib.request

from PIL import Image as PILImage

BASE = "http://127.0.0.1:8900"


def call(method: str, path: str, token: str | None = None, payload: dict | None = None):
    data = json.dumps(payload, ensure_ascii=True).encode() if payload is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def stream(path: str, token: str, payload: dict):
    """读取 SSE 流，返回 (事件类型序列, 拼接后的正文, run_id)。"""
    data = json.dumps(payload, ensure_ascii=True).encode()
    request = urllib.request.Request(BASE + path, data=data, method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("Authorization", f"Bearer {token}")

    events: list[str] = []
    text = ""
    run_id = ""
    with urllib.request.urlopen(request, timeout=120) as response:
        for raw_line in response:
            line = raw_line.decode("utf-8").rstrip("\r\n")
            if line.startswith("event: "):
                events.append(line[len("event: "):])
            elif line.startswith("data: "):
                item = json.loads(line[len("data: "):])
                if item.get("run_id"):
                    run_id = item["run_id"]
                if item.get("type") == "text_delta":
                    text += item.get("delta", "")
    return events, text, run_id


def main() -> int:
    health = call("GET", "/api/v1/health")
    print("[1] health:", health)

    login = call("POST", "/api/v1/auth/login", payload={"username": "demo", "password": "demo123456"})
    token = login["token"]
    print("[2] login:", login["account"]["display_name"], "role=", login["account"]["role"])

    products = call("GET", "/api/v1/products")
    print("[3] products:", len(products["items"]), "件")

    session = call("POST", "/api/v1/agent/sessions", token, {"title": "e2e-demo"})
    session_id = session["session_id"]
    print("[4] session:", session_id)

    events, text, run_id = stream(
        f"/api/v1/agent/sessions/{session_id}/messages:stream", token,
        {"client_message_id": "e2e-guide-1", "content": "帮我找一双适合夏天通勤的运动鞋，500 元以内"},
    )
    print("[5] guide SSE events:", " -> ".join(events))
    print("    answer:", text.replace("\n", " | ")[:160])
    print("    run_id:", run_id)

    events, text, _ = stream(
        f"/api/v1/agent/sessions/{session_id}/messages:stream", token,
        {"client_message_id": "e2e-cart-1", "content": "把轻语 Run 3 加入购物车"},
    )
    print("[6] add_to_cart SSE events:", " -> ".join(events))
    print("    answer:", text)

    trace = call("GET", f"/api/v1/agent/runs/{run_id}/trace", token)
    stages = [f"{item['stage']}.{item['event_type']}" for item in trace["items"]]
    print("[7] trace:", " -> ".join(stages))

    cart = call("GET", "/api/v1/cart", token)
    print("[8] cart items:", cart["items"], "total=", cart["total"])

    duplicate_events, duplicate_text, _ = stream(
        f"/api/v1/agent/sessions/{session_id}/messages:stream", token,
        {"client_message_id": "e2e-guide-1", "content": "帮我找一双适合夏天通勤的运动鞋，500 元以内"},
    )
    print("[9] duplicate guard:", " -> ".join(duplicate_events), "|", duplicate_text[:40])

    knowledge_events, knowledge_text, knowledge_run = stream(
        f"/api/v1/agent/sessions/{session_id}/messages:stream", token,
        {"client_message_id": "e2e-knowledge-1", "content": "运动鞋尺码怎么选？"},
    )
    print("[10] knowledge SSE events:", " -> ".join(knowledge_events))
    print("     answer:", knowledge_text.replace("\n", " | ")[:160])
    knowledge_trace = call("GET", f"/api/v1/agent/runs/{knowledge_run}/trace", token)
    print("     trace:", " -> ".join(f"{item['stage']}.{item['event_type']}" for item in knowledge_trace["items"]))

    # [11] 图片上传 + 以图搜同款
    buffer = io.BytesIO()
    PILImage.new("RGB", (64, 64), (200, 30, 30)).save(buffer, format="PNG")
    boundary = "----miniagentboundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="test.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode() + buffer.getvalue() + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(BASE + "/api/v1/files", data=body, method="POST")
    request.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        uploaded = json.loads(response.read().decode())
    print("[11] upload:", uploaded["file_id"], "size=", uploaded["width"], "x", uploaded["height"])
    image_search = call("POST", "/api/v1/search/image", token, {"file_id": uploaded["file_id"]})
    print("[12] image search items:", len(image_search["items"]))

    # [13] 语音能力配置
    speech = call("GET", "/api/v1/speech/config", token)
    print("[13] speech:", speech["asr"]["engine"], "/", speech["tts"]["engine"])

    # [14] 动态配置中心（管理员）
    admin = call("POST", "/api/v1/auth/login", payload={"username": "admin", "password": "admin123456"})["token"]
    configs = call("GET", "/api/v1/admin/configs", admin)
    print("[14] configs:", [item["key"] for item in configs["items"]])
    patched = call("PATCH", "/api/v1/admin/configs/rag.top_k", admin, {"value": 2})
    print("[15] patch rag.top_k ->", patched["value"])
    call("PATCH", "/api/v1/admin/configs/rag.top_k", admin, {"value": 3})
    return 0


if __name__ == "__main__":
    sys.exit(main())
