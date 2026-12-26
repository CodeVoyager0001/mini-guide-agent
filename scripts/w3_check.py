import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8900"


def call(method, path, token=None, payload=None):
    data = json.dumps(payload, ensure_ascii=True).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def stream(path, token, payload):
    data = json.dumps(payload, ensure_ascii=True).encode()
    req = urllib.request.Request(BASE + path, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + token)
    events, text, run_id = [], "", ""
    with urllib.request.urlopen(req, timeout=180) as response:
        for raw in response:
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("event: "):
                events.append(line[7:])
            elif line.startswith("data: "):
                item = json.loads(line[6:])
                run_id = item.get("run_id") or run_id
                if item.get("type") == "text_delta":
                    text += item.get("delta", "")
    return events, text, run_id


demo = call("POST", "/api/v1/auth/login", payload={"username": "demo", "password": "demo123456"})[1]["token"]
admin = call("POST", "/api/v1/auth/login", payload={"username": "admin", "password": "admin123456"})[1]["token"]
session = call("POST", "/api/v1/agent/sessions", demo, {"title": "w3"})[1]

print("=== 1) Function Calling 模式 ===")
call("PATCH", "/api/v1/admin/configs/agent.tool_mode", admin, {"value": "fc"})
events, text, run_id = stream(
    f"/api/v1/agent/sessions/{session['session_id']}/messages:stream", demo,
    {"client_message_id": "w3-fc-1", "content": "帮我找一双适合夏天通勤的运动鞋，500 元以内"},
)
trace = call("GET", f"/api/v1/agent/runs/{run_id}/trace", demo)[1]
stages = [f"{i['stage']}.{i['event_type']}" for i in trace["items"]]
print("  events:", " -> ".join(events[:8]), "...")
print("  trace:", " -> ".join(stages))
fc_calls = [i["payload"] for i in trace["items"] if i["stage"] == "fc" and i["event_type"] == "tool_call"]
print("  fc 工具调用:", [(c["name"], c["args"]) for c in fc_calls])
print("  回答:", text.replace("\n", " | ")[:120])

print()
print("=== 2) 结果缓存（classic 模式，同参数跑两次）===")
call("PATCH", "/api/v1/admin/configs/agent.tool_mode", admin, {"value": "classic"})
cache_query = "推荐一款手机，预算3500以内"
for index in (1, 2):
    events, text, run_id = stream(
        f"/api/v1/agent/sessions/{session['session_id']}/messages:stream", demo,
        {"client_message_id": f"w3-cache-{index}", "content": cache_query},
    )
    trace = call("GET", f"/api/v1/agent/runs/{run_id}/trace", demo)[1]
    cache_events = [(i["event_type"], i["payload"].get("tool")) for i in trace["items"] if i["stage"] == "cache"]
    modes = [i["payload"].get("mode") for i in trace["items"] if i["event_type"] == "tool_mode"]
    print(f"  第{index}次: tool_mode={modes} cache={cache_events}")

print()
print("=== 3) classic 回归 ===")
events, text, run_id = stream(
    f"/api/v1/agent/sessions/{session['session_id']}/messages:stream", demo,
    {"client_message_id": "w3-classic-1", "content": "运动鞋尺码怎么选"},
)
trace = call("GET", f"/api/v1/agent/runs/{run_id}/trace", demo)[1]
print("  stages:", " -> ".join(f"{i['stage']}.{i['event_type']}" for i in trace["items"]))
print("  回答:", text.replace("\n", " | ")[:80])
