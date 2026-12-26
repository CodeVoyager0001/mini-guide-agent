# Mini Agent Shop（FastAPI 迷你 AI 导购后端）

[![ci](https://github.com/CodeVoyager0001/mini-guide-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/CodeVoyager0001/mini-guide-agent/actions/workflows/ci.yml)

一个 1200 行左右的个人项目：用 Python/FastAPI 复刻「AI 导购 Agent 后端」的最小闭环。
API 契约对齐参考项目（xzxg-shop），但实现与代码完全独立。

## 覆盖的能力

- HTTP 基础设施：request_id 贯穿、访问日志、请求体限制、固定窗口限流、统一错误体 `{code,message,request_id}`
- 鉴权：bcrypt 密码 + Bearer token + 角色（user/merchant/admin）
- 商品域：类目 / 商品列表 / 商品详情 / 购物车
- Agent 运行时：意图路由 → ReAct 工具循环（检索→读详情→作答）→ SSE 流式输出 → trace 落库
- LLM（可选）：DashScope OpenAI 兼容接口的意图路由 + 流式生成；无 Key 自动降级规则/模板
- RAG：知识库入库（管理端 API + 种子文档）→ 切块 → 2-gram 检索 → 知识问答意图与来源引用
- 多轮记忆：最近对话拼入模型 prompt；"把第一件加入购物车"可按序号解析上一轮推荐商品
- 工具策略白名单：意图 → 允许工具集合，越权调用在运行时被拒绝并留 trace（policy.deny）
- 评测 harness：意图 / RAG 召回 / 工具策略三套离线评测，报告落 eval/reports
- 图片检索：上传图片（本地存储）→ dHash 感知哈希 + 汉明距离，以图找同款；Agent 图片意图接入
- 语音：Web 端浏览器 WebSpeech（语音输入 + TTS 朗读），后端 /speech/config 描述能力便于替换云端 ASR/TTS
- Web 用户端：内置单页聊天 UI（http://127.0.0.1:8900/app/），SSE 流式渲染/商品卡片/追问/图片找同款/朗读
- 动态配置中心：app_configs 表 + 内存缓存 + 管理端 PATCH 热更新（模型名 / RAG top_k / 检索条数 / 限流阈值）
- 流式输出守卫：禁止模型提到本轮候选之外的商品（跨块缓冲 + 掩码替换 + trace 留痕）
- Prompt 管理：落库 + 版本化 + 发布/回滚 + 历史记录，运行时读最新版；意图细分 guide_type（product/compare/outfit/browse）
- 执行取消：`POST /runs/{id}/cancel`，生成器轮询取消标记，落库状态 canceled
- 下单闭环：购物车结算（单事务扣库存→建单→清空），订单列表/详情
- 工程质量：22 条 pytest 单测 + GitHub Actions CI（编译检查 + 单测）
- 状态外置：限流窗口与运行取消标记存 Redis，多实例共享；Redis 不可用自动降级进程内存
- 容器化：Dockerfile + docker-compose（api + mysql + redis），`docker compose up -d --build` 一键起全栈（宿主端口 8902）
- MCP：`scripts/mcp_server.py` 以 stdio + JSON-RPC 暴露 4 个只读工具，`scripts/mcp_client.py` 演示 initialize → tools/list → tools/call
- Token 预算器：拼上下文前估算并裁剪（system 保底 → history 旧的先丢 → evidence 低分先丢），trace 记录 context.trim
- 工具网关：策略→缓存→超时→重试→结构化错误唯一入口；只读工具才允许重试（写工具绝不重试）；只读结果 60s Redis 缓存（trace cache.hit/miss）
- 原生 Function Calling：`agent.tool_mode=fc` 时由模型自选工具与参数（含 2 步上限），classic 模式保留规则两跳；两者共用同一工具网关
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

打开 Web 用户端：<http://127.0.0.1:8900/app/>（演示账号 demo / demo123456；支持流式气泡、
商品卡片、追问、图片找同款、语音输入与朗读）。

启用真实 LLM（可选）：把 `DASHSCOPE_API_KEY` 写进项目根目录 `.env`（已被 git 忽略），
重启服务后 health 接口的 `llm` 字段为 `true` 即生效；不设置则自动走规则 + 模板，功能完整可演示。
意图路由默认用 `qwen-plus`、回答生成用 `qwen3.6-plus`（经评测选型：qwen-plus 延迟 ~0.6s 且意图准确率 23/24），两者都可在管理端配置中心热更新。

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
| POST | /api/v1/admin/knowledge | 知识入库（admin，自动切块） |
| GET | /api/v1/admin/knowledge | 知识文档列表（admin） |
| POST | /api/v1/files | 上传图片（multipart，≤5MB） |
| GET | /api/v1/files/{id} | 读取图片 |
| POST | /api/v1/search/image | 以图找同款（dHash 相似度） |
| GET | /api/v1/speech/config | 语音能力配置（ASR/TTS） |
| GET / PATCH | /api/v1/admin/configs | 动态配置查看 / 热更新（admin） |
| GET / PUT | /api/v1/admin/prompts | Prompt 列表 / 发布新版本（admin） |
| GET / POST | /api/v1/admin/prompts/{key}/history · rollback | Prompt 历史 / 回滚（admin） |
| POST | /api/v1/agent/runs/{id}/cancel | 取消执行 |
| POST / GET | /api/v1/orders | 下单（购物车结算）/ 订单列表 |
| GET | /api/v1/orders/{id} | 订单详情 |

## 验证脚本

```powershell
# 一键端到端验收（health/登录/商品/SSE导购/加购/trace/幂等/知识问答/图片/语音/配置）
.\.venv\Scripts\python.exe scripts\e2e_check.py

# 离线评测 harness（意图准确率 / RAG 命中率 / 工具策略）
.\.venv\Scripts\python.exe eval\run_evals.py

# 单元测试（pytest，sqlite 内存库，无需 MySQL；CI 跑的就是它）
.\.venv\Scripts\python.exe -m pytest -q
```

跨实例状态验证（Redis 共享限流/取消）：
两个实例共用同一 MySQL/Redis，交替请求超阈值时应出现 429；
在一个实例发起的长回答可在另一个实例取消（run.status=canceled）。

```powershell
Start-Process -FilePath ".\.venv\Scripts\python.exe" -ArgumentList "-m","uvicorn","app.main:app","--port","8901" -WorkingDirectory (Get-Location) -WindowStyle Hidden
```

## Docker 一键起全栈

```powershell
docker compose up -d --build     # api(宿主 8902) + mysql + redis
# 打开 http://127.0.0.1:8902/app/ 或 curl http://127.0.0.1:8902/api/v1/health
docker compose down              # 停容器（数据卷保留）
```

## MCP 演示（Host ↔ Server，stdio）

```powershell
.\.venv\Scripts\python.exe scripts\mcp_client.py
# [1] server info → [2] tools 列表(4 个) → [3] search_products 真实数据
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
| memory.py 最近对话 + 序号解析 | memory.go 多轮记忆检索 | 最小实现，向量化可替换 |
| tool_policy.py 白名单 | tool_policy.go 意图→工具策略 | 同款机制 |
| eval/run_evals.py 三套离线评测 | quality/evals 9 个评测脚本 | 精简版，评测与线上同源 |
| storage.py dHash 以图找同款 | imagevector + Milvus 向量检索 | 本地最小实现，接口可替换 |
| speech_routes 浏览器语音 | httpapi/speech.go 讯飞实时 ASR/TTS | 用浏览器原生能力，云端可替换 |
| configcenter.py 动态配置 | Nacos 配置中心 + 管理页 | 同职责，DB + 内存缓存 |
| static/ 单页聊天 UI | React 管理后台 + 安卓客户端 | 用户端最小实现 |
| SQLAlchemy + 13 张表 | MySQL Store + 22 张表 | 保留核心域 |

## 下一步扩展（建议顺序）

1. 接真实 LLM：`planner.decide` 换成调用 DashScope/Qwen 的 OpenAI 兼容接口（只改一个函数）
2. 加 RAG：知识表 + 切块 + MySQL LIKE 检索起步，再换 Milvus
3. 加评测：参照 quality/evals 的 jsonl + 脚本模式，给意图和召回各写 20 条用例
4. 加前端：一条 SSE 流即可驱动聊天气泡 UI
