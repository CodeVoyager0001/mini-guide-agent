# Mini Agent Shop（FastAPI 迷你 AI 导购后端）

一个 1200 行左右的个人项目：用 Python/FastAPI 复刻「AI 导购 Agent 后端」的最小闭环。
API 契约对齐参考项目（xzxg-shop），但实现与代码完全独立。

## 覆盖的能力

- HTTP 基础设施：request_id 贯穿、访问日志、请求体限制、固定窗口限流、统一错误体 `{code,message,request_id}`
- 鉴权：bcrypt 密码 + Bearer token + 角色（user/merchant/admin）
- 商品域：类目 / 商品列表 / 商品详情 / 购物车
- Agent 运行时：意图路由 → ReAct 工具循环（检索→读详情→作答）→ SSE 流式输出 → trace 落库
- 幂等：`client_message_id` 重复提交返回已有结果

## 架构

```
客户端 (curl / 前端 / 安卓)
   │  POST /api/v1/agent/sessions/{id}/messages:stream
   ▼
main.py 中间件：request_id → 体限 → 限流 → 访问日志
   ▼
routers/agent_routes.py  ← 鉴权、幂等去重、建 run
   ▼
agent/runtime.py  run_stream（SSE 生成器）
   ├─ agent/planner.py   规则意图：guide / add_to_cart / chit_chat
   ├─ agent/tools.py     search_products / get_product / add_to_cart
   └─ trace 写入 agent_trace_events（每步可回放）
   ▼
SSE: message_start → status → thinking_delta → text_delta → block_delta → message_end
```

## 快速开始

```powershell
cd E:\agentStu\mini-guide-agent
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8900
```

依赖 MySQL（复用本地 Docker MySQL：127.0.0.1:3306，root/root），首次启动自动建表 + 种子数据：

| 账号 | 密码 | 角色 |
|---|---|---|
| demo | demo123456 | user |
| merchant | merchant123456 | merchant |
| admin | admin123456 | admin |

建库（只需一次）：

```powershell
docker exec deployments-mysql-1 mysql -uroot -proot -e "CREATE DATABASE IF NOT EXISTS mini_shop CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
```

## API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/v1/health | 健康检查（限流豁免） |
| POST | /api/v1/auth/register | 注册（user 角色） |
| POST | /api/v1/auth/login | 登录，返回 token |
| GET | /api/v1/auth/me | 当前账号 |
| GET | /api/v1/categories | 类目列表 |
| GET | /api/v1/products | 商品列表（keyword/category_id/budget） |
| GET | /api/v1/products/{id} | 商品详情 |
| GET | /api/v1/cart | 购物车 |
| POST | /api/v1/cart/items | 加购 |
| POST | /api/v1/agent/sessions | 新建会话 |
| GET | /api/v1/agent/sessions | 会话列表 |
| POST | /api/v1/agent/sessions/{id}/messages:stream | **SSE 对话（核心）** |
| GET | /api/v1/agent/runs/{id}/trace | 执行链路回放 |

## 验证脚本

```powershell
# 一键端到端验收（health/登录/商品/SSE导购/加购/trace/幂等）
.\.venv\Scripts\python.exe scripts\e2e_check.py
```

> 编码提示：Windows Git Bash 会把命令行里的中文转成 GBK，服务端按 UTF-8 严格解析会报
> "error parsing the body"。用 PowerShell 发中文，或直接用 e2e_check.py（内部 ensure_ascii）。

手动验证（PowerShell）：
$login = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8900/api/v1/auth/login -ContentType 'application/json' -Body '{"username":"demo","password":"demo123456"}'
$h = @{ Authorization = "Bearer $($login.token)" }
$sess = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8900/api/v1/agent/sessions -Headers $h -ContentType 'application/json' -Body '{"title":"demo"}'
curl.exe -N -X POST "http://127.0.0.1:8900/api/v1/agent/sessions/$($sess.session_id)/messages:stream" -H "Authorization: Bearer $($login.token)" -H "Content-Type: application/json" -d '{\"client_message_id\":\"m1\",\"content\":\"帮我找一双适合夏天通勤的运动鞋，500 元以内\"}'
```

## 与参考项目（xzxg-shop）的对照

| 本迷你项目 | 参考项目对应物 | 差异 |
|---|---|---|
| agent/planner.py（规则） | agent/ 的 planner 小模型 | 换成 LLM 只需替换 `decide()` |
| agent/tools.py（3 个工具） | tools.go（2000+ 行工具库） | 工具注册表结构一致 |
| agent/runtime.py（SSE 生成器） | react.go 的 ReAct 循环 | 事件协议精简但兼容 |
| trace 表 + /trace 接口 | agent_trace_events + 调试观测页 | 用于学习/排障 |
| SQLAlchemy + 9 张表 | MySQL Store + 22 张表 | 保留核心域 |

## 下一步扩展（建议顺序）

1. 接真实 LLM：`planner.decide` 换成调用 DashScope/Qwen 的 OpenAI 兼容接口（只改一个函数）
2. 加 RAG：知识表 + 切块 + MySQL LIKE 检索起步，再换 Milvus
3. 加评测：参照 quality/evals 的 jsonl + 脚本模式，给意图和召回各写 20 条用例
4. 加前端：一条 SSE 流即可驱动聊天气泡 UI
