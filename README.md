# Mini Guide Agent · Python AI 导购商城

Python 3.12、FastAPI 和 SQLAlchemy 实现的导购与交易服务。用户可以用文字、图片或浏览器语音选商品，在对话中改购物车和确认下单。商家可以上架、发货，管理员可以管理配置、Prompt、评测、风险状态和运行轨迹。

接口对照 [xzxg-shop 的 fcd509b 版本](https://github.com/LYP-leo/xzxg-shop/tree/fcd509b37fed4adba1c888fa7766b25bc22f070e)。仓库包含 Python 服务、独立 Web 用户端和客户端适配脚本。原项目 React、Android 源码与数据集由使用者在本地提供，导出文件放在被 Git 忽略的 `.clients/`。

## 先运行本地演示

在项目根目录使用 PowerShell。以下命令创建独立的 SQLite 数据库，绕开业务数据库和云模型配置。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/demo.py
```

打开 [用户端](http://127.0.0.1:8910/app/) 或 [接口文档](http://127.0.0.1:8910/docs)。演示数据保存在 `local-data/demo/`，重复启动保留账号、库存与订单。可用 `--port` 改端口。首启有 7 件示例商品、5 篇知识、优惠券和满减活动。

| 身份 | 初始账号 | 初始密码 | 页面 |
| --- | --- | --- | --- |
| 用户 | demo | demo123456 | /app/ |
| 评测用户 | user | user123456 | /app/ |
| 商家 | merchant | merchant123456 | /ops/ |
| 管理员 | admin | admin123456 | /ops/ |

这些账号用于本机测试。对外部署前关闭 `SEED_ON_START`，自行配置账号与商家，并更换已经存在的演示凭据。**付款为模拟余额支付，没有真实扣款。**

### 导入完整样例并打开原版后台

需要 Git、Node.js 和本地参考仓库。假设两个项目在同一父目录，参考仓库目录名是 `project01`。如需获取参考项目，可在有权使用的范围内运行 `git clone https://github.com/LYP-leo/xzxg-shop.git ../project01`。脚本从固定提交导出两端文件，忽略未提交内容，重跑时会更新 Vite 和 Gradle 的服务地址配置。

```powershell
.\.venv\Scripts\python.exe scripts/clients.py --source ..\project01 --api http://127.0.0.1:8910 --android-api http://10.0.2.2:8910
npm.cmd --prefix .clients/frontend ci
npm.cmd --prefix .clients/frontend run build
.\.venv\Scripts\python.exe scripts/demo.py --dataset ..\project01\quality\data\ecommerce_agent_dataset
```

启动时发现构建产物就会挂载 [React 运营后台](http://127.0.0.1:8910/ops/)。导入工具从 JSON 读取 294 个商品、973 个 SKU 和 1,962 个知识片段。商品图片按原路径读取，请保留原数据目录。首次导入的 SKU 默认库存为 30，重复导入会刷新商品描述和价格并保留已有库存。演示脚本记住数据目录，下次直接运行 `scripts/demo.py` 即可。

Android Studio 打开 `.clients/android-native`，使用 Android SDK 35 和匹配项目 Gradle 的 JDK。模拟器用 `10.0.2.2` 访问宿主机。真机需通过 `--android-api` 配置可达的服务地址。脚本导出的客户端只供本地构建，本仓库不分发 APK。

### 验收一笔订单

1. 用户在对话里输入“推荐 500 元内的通勤跑鞋”“把第一件加入购物车”“把购物车第一件改成 2 件”。进入购物车核对商品、数量与优惠。
2. 输入“确认下单”，在订单页点击“模拟支付”。在另一个浏览器窗口以商家身份进入运营后台，找到同一笔订单并发货。
3. 用户刷新订单列表，确认收货后评价。管理员在调试观测中根据 run ID 检查意图、工具决策和引用证据。
4. 在新会话推荐手机，上传跑鞋图片，再把第一件加入购物车，核对新增商品 ID。输入“推荐恒温花洒”，当前样例无货时应提示未找到，不返回无关商品。

## 技术与代码入口

| 模块 | 主要实现 |
| --- | --- |
| [Agent 运行时](app/agent/runtime.py) | SSE、会话恢复、取消、请求去重、上下文预算、导购子意图、规则调度与原生 Function Calling、流式商品名过滤、Trace |
| [动作与记忆](app/agent/actions.py) | 文字和图片共用商品卡引用，按轮次、类目和序号定位。服务域处理购物车、订单、评价、优惠与页面导航 |
| [工具网关](app/agent/tool_gateway.py) | 21 项内部工具。白名单、只读检索超时和重试、带目录版本号的缓存。写操作由当前指令授权，随请求事务提交。MCP stdio 另暴露 4 项只读工具 |
| [交易服务](app/commerce.py) | 规格、选中项、按商家拆单、满减和优惠券、条件扣库存、幂等、模拟付款、超时关闭、取消返库返券、收货评价 |
| [检索](app/rag/retriever.py) | 文档切块、BM25、商品元数据、向量与稀疏结果 RRF 融合、可选外部精排、同商品片段去重 |
| [文件与图片](app/storage.py) | 本地或 MinIO、图片格式与尺寸验证、头像、私有文件权限、dHash 与图像向量检索 |
| [商家和后台](app/routers/operations.py) | 角色授权、商家资源归属、商品与规格、活动、评价审核、账号和商品风险状态、文本/HTML/JSON 入库与去重 |
| [运维](app/routers/observability.py) | 运行记录、评测工具与报告、Milvus 集合状态。[配置中心](app/configcenter.py) 支持 DB、可选 Nacos、模型切换与热更新。[提示词](app/prompts.py) 支持草稿、发布、版本与回滚 |
| [语音](app/routers/speech_routes.py) | 浏览器 Web Speech、讯飞 WebSocket 听写、讯飞/豆包/兼容 HTTP 语音合成适配器 |

接口前缀为 `/api/v1`，使用 Bearer Token。原版 v3 文档的 75 个 HTTP 方法和路径均有对应入口。保留旧版 `POST /orders`、`GET /categories` 等兼容路径。字段、供应商行为和客户端边缘场景还需分项验证。

- 发消息使用 `POST /agent/sessions/{sid}/messages:stream`，请求带 `content` 和本轮唯一的 `client_message_id`。引用历史卡片可以指定 `reference_run_id`。图片先通过 `POST /files` 上传，再传入 `attachments` 数组中的 `file_id`。
- 结算使用 `POST /orders:checkout`，客户端可传 `Idempotency-Key` 或 `client_request_id`，重试复用同一值。订单 30 分钟未支付，在查询或处理订单时检查过期并释放库存。
- 模型模式在管理员配置里切换 `agent.tool_mode` 为 `fc`。模型自主调用上限由 `agent.max_steps` 控制，默认 2，最高 6。规则兜底查询单独执行。没有密钥时使用规则与模板。

## 正常服务和中间件

常规启动读取环境变量和项目根目录的 `.env`，以环境变量为先。参数见 [.env.example](.env.example)。首次连接旧版数据库前请备份，启动时会创建新增表、补列，并更新旧购物车唯一约束以支持多规格。

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8900
```

基础 Compose 包含 MySQL 8.4、Redis 7 和 API。扩展 Compose 加入 Milvus、etcd、MinIO 和 Nacos。两条启动命令选择一条，服务地址为 [http://127.0.0.1:8902/app/](http://127.0.0.1:8902/app/)。容器使用开发默认凭据，未包含外部客户端文件。

```powershell
docker compose up -d --build
docker compose -f docker-compose.yml -f docker-compose.full.yml up -d --build
```

完整部署时可把本地数据目录挂载到 `/app/local-data/ecommerce_agent_dataset`。等待数据库、API 和向量服务就绪后运行以下命令。

```powershell
docker compose exec api python scripts/import_catalog.py
docker compose exec api python scripts/index_vectors.py --kind all
```

直接运行脚本时使用同一份数据库和 `DATASET_DIR` 配置。商品或文档发生变更后再次运行索引命令。商品状态、商家状态与库存仍会通过 SQL 校验。

| 环境设置 | 作用 |
| --- | --- |
| `MYSQL_DSN`、`REDIS_URL` | 主库和共享状态。无 Redis 时限流、取消使用进程内状态 |
| `DASHSCOPE_API_KEY` 或 `AI_API_KEY`、`AI_BASE_URL` | OpenAI 兼容规划和回答。第二端点用 `ALT_AI_BASE_URL` 和 `ALT_AI_API_KEY`，后台选择 `ai.active_provider=alternate` |
| `MINIO_ENDPOINT`、`MINIO_ACCESS_KEY`、`MINIO_SECRET_KEY` | 对象存储。端点填写主机和端口。未设置时保存在本地 |
| `MILVUS_URL`、`VECTOR_PREFIX` | Milvus REST v2。默认本地文本特征哈希和图像直方图，可配置 `EMBED_URL`、`IMAGE_EMBED_URL` 与 `RERANK_URL`。更换模型或维度后换集合前缀并重建索引 |
| `NACOS_URL`、`NACOS_GROUP`、`NACOS_DATA_ID` | 使用独立 JSON 配置集，同步允许的非密钥字段。进程按访问约每 15 秒刷新，异常时保留上次快照 |
| `INGEST_HOSTS` | 允许服务器抓取的 HTTPS 域名，逗号分隔，默认关闭远程抓取 |
| `XUNFEI_*`、`TTS_PROVIDER` | 可选听写与合成。合成取值 `xunfei`、`doubao`、`compatible`，需配置对应服务和授权 |

## 测试与评测

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe eval/reference.py --data ..\project01\quality\data
.\.venv\Scripts\python.exe eval/native.py --source ..\project01
```

- Pytest 使用独立临时库，覆盖 SSE 回放、图片指代、越权、库存、拆单、优惠、履约、草稿和旧库升级等。
- `eval/reference.py` 在临时 SQLite 导入样例，输出命中率、MRR、P95 和失败编号，报告保存到 `eval/reports/`。知识命中按题集期望的片段 ID 或所属商品 ID 计算。
- `eval/native.py` 会在临时服务上调用所指定本地仓库的 Node.js 评测脚本，请使用可信的参考仓库。原版 101 题使用旧标签 `EVAL_INTENT_SCHEMA=legacy`，30 道服务域题使用 v3 细分标签。商品检索脚本传入题集中的品牌与类目条件。20 道端到端题主要检查回复关键词，另有数据库断言验证实际交易变化。
- `eval/run_evals.py` 面向当前已初始化的数据库，默认关闭模型与外部向量服务。显式传 `--live` 时允许调用已配置的供应商，可能产生费用。`scripts/mcp_client.py` 可验证 stdio 工具握手、商品和知识检索。
- 真实云端模型、语音供应商和 Android 真机效果仍需在对应环境验证。检索模板与模拟付款适合开发和演示。

## 跨会话购物记忆

更新后重启 API，启动时自动创建 user_profiles、user_memories、user_behavior_events 和 memory_change_logs 四张表。容器运行需重建 API 镜像。既有聊天和订单保留，不自动回填旧对话。

1. 登录普通用户，在聊天中发送「请记住我穿42码，喜欢耐克，不喜欢红色，跑鞋预算500元」。
2. 新建会话发送「推荐一双跑鞋」，在「我的资料」查看召回次数，或输入「查看购物偏好」。长期偏好参与排序和回答，不保证库存或尺码匹配。明确要求仍应写在本轮问题里。
3. 输入「这次帮朋友买鞋」跳过本轮长期记忆，或「记住我穿43码」修正鞋码。「忘记我的鞋码」移除单项，「清空记忆」同时关闭自动学习。以上仅影响长期偏好，原始聊天、已有订单和同会话最近历史仍独立保留。
4. 「我的资料」可增删改查、关闭长期记忆或单独开启自动学习。自动学习默认关闭。开启后分析导购互动类别和近期订单品牌，使用稳定表述提取偏好。示例「我平时喜欢轻便透气的跑鞋，请推荐几款」。删除来源会话会移除仍关联该会话的偏好和事件。编辑后的偏好作为独立手动记录保存。

### 运行机制与边界

- [记忆管理](app/long_memory.py) 按当前账号、品类和有效期筛选最近 100 项。Milvus 在授权 ID 范围查询，按相关度、重要性、时效、可信度和频次排序。最多取六条事实，另加少量行为信号。提示截断到 180 字符后进入原有上下文预算。记忆只参与文本导购，不用于授权购物车、下单或跨会话序号引用。
- 同品类鞋码、预算单值覆盖，相反喜好互相替换，显式保存优先。推断预算保留 90 天，其他推断偏好 180 天，手动偏好保留至修改或删除。行为画像使用近 90 天最多 100 个互动和最近 50 项已支付订单明细。行为信号仅用于软排序。Redis 按账号和版本缓存聚合结果 60 秒。清空后重新开启自动学习仍可能从已有订单重新推导品牌。
- [后台任务](app/memory_worker.py) 使用 SQL 变更队列和应用内线程。配置 MILVUS_URL 后新写入的记忆异步索引到独立 memories 集合，未配置或查询失败时使用 SQL。删除立即从 SQL 候选移除，向量清理由后台完成，失败后约 60 秒重试。首次开启 Milvus 不自动回填离线旧记录。切换集合、服务地址或长期停用向量服务前应单独处理旧索引。
- MEMORY_LLM=1、已有模型可用且用户开启自动学习时，后台可将符合条件的导购消息发给模型提取白名单商品特性。配置远程 EMBED_URL 后记忆向量化会发送偏好及查询文本。请先确认外部数据使用范围。敏感词、否定句和代购场景通过规则识别，存在误判，勿提交敏感信息。
- [管理 API](app/routers/memory_routes.py) 使用现有普通用户认证。GET /api/v1/memory 查看，POST 新增，PATCH 设置 enabled 与 learn，DELETE 清空。单条更新删除使用 /api/v1/memory/{id}。新增和修改字段为 category、kind、value。品类使用通用或鞋、手机等标准名，类型支持 size、budget、like、avoid、feature。
- 运行 python -m pytest -q 做回归测试。运行 python -m eval.memory_benchmark 在独立 SQLite 进程中测固定样例的精确匹配、微平均 Precision@6、Recall@6 与本地单次召回耗时。该小样本结果不代表生产性能或真实用户推荐转化。

## 扩充到 300 件演示商品

使用 [xzxg-shop 固定版本的参考目录](https://github.com/LYP-leo/xzxg-shop/tree/fcd509b37fed4adba1c888fa7766b25bc22f070e/quality/data/ecommerce_agent_dataset)。新增 294 件，含图片、973 个 SKU、商品说明、FAQ、样例评价与规格知识。价格和评价用于演示，非实时市场报价或本站真实交易反馈。库存默认为每个新规格 30 件。已有库的最终数量取决于原有记录及重复 ID。

在已初始化的同一数据库环境中执行。请先备份数据库并确认 m_demo 商家存在。数据集与可访问图片均留在 local-data 下，API 与脚本须共享 DATASET_DIR。仓库不提交数据库、用户数据或第三方原始图片。

~~~powershell
# 已有本地数据集时可跳过下载，将下一行的输入目录换成本地目录
python scripts/fetch_catalog.py
python scripts/expand_catalog.py local-data/reference-source --stock 30
# 与 API 进程保持相同的向量服务、前缀及嵌入配置
$env:MILVUS_URL="http://127.0.0.1:19530"
python scripts/index_vectors.py --kind all
python -c "from app.db import SessionLocal;from app.storage import build_product_index;db=SessionLocal();print(len(build_product_index(db)));db.close()"
~~~

下载器从固定版本归档中只解包商品目录，并校验规范化文件摘要。追加脚本按商品 ID 跳过已有记录，拒绝覆盖不同内容的图片，依据真实文件格式生成可访问地址。保留 local-data/ecommerce_agent_dataset 下的文件，迁移服务器时将这个目录和数据库一同迁移。索引命令对商品、知识、图片执行批量 upsert，不清空用户记忆集合。更换向量模型时请切换新前缀并规划原有记忆索引迁移。

**验收方法**　用无偏好的测试账号新建会话，输入「推荐一双跑鞋」，记录商品卡顺序。输入「记住我喜欢HOKA的跑鞋」，退出重新登录，新建会话重复原问题。输入「忘记HOKA」，再次新建会话比较。本人明确输入的预算优先，偏好只影响排序。查询「Nike Pegasus 41 跑鞋有哪些尺码和规格？」时，单一匹配商品的规格枚举直接读取在售 SKU，按组合与价格展示。商品页可按商品名、品牌、分类及最高价筛选。商品图片按 IP 单独限流，配置项 rate.catalog_images_per_minute 默认 600。

## 导购上下文预算与排查

`context.max_tokens` 默认 8000，包含预留的 900 个输出 token。输入计数包含消息角色和本次调用携带的工具定义。

| 层级 | 内容与处理 |
| --- | --- |
| P0 | 保留系统规则、当前请求和必要的工具定义。无法容纳时停止该次模型调用，走本地降级。 |
| P1 | 同账号同会话的成功导购记录保存结构化任务状态，包括预算、品类、排除项和本轮明确指向的商品。指定商品优先保留 ID、价格和库存，操作仍需业务校验。 |
| P2 | 商品与知识先缩短长字段，再按低分优先移除。同分时先移除原排名靠后的记录。 |
| P3 | 单独召回相关长期偏好，普通历史裁完后再从低优先级开始移除偏好。 |
| P4 | 普通历史从最早一条开始裁剪。 |
| P5 | 工具轨迹保留裁剪前的商品和知识字段快照，采用字段白名单。调试轨迹不自动拼入提示词。 |

可用“预算改为 500 元”“预算不限”“重置条件”调整任务。切换品类时重新解析约束。通过管理员接口 `GET /api/v1/admin/agent/runs/{run_id}/trace` 查看 `tool_observation.archive` 和上下文裁剪事件。重点检查 `reason`，其中 `no_match` 表示无匹配，`tool_error` 表示查询异常，`evidence_exhausted` 表示关键资料被裁尽，`mandatory_overflow` 表示 P0 或 P1 超限。后两种情况仍可展示已取回的商品卡。

部署时可在环境变量 `MODEL_TOKENIZERS` 中按完整模型名指定本地分词器，示例路径需替换为服务进程能读取的文件。

```dotenv
MODEL_TOKENIZERS='{"qwen3.5-flash":"E:/models/qwen3.5-flash/tokenizer.json","qwen3.6-plus":"E:/models/qwen3.6-plus/tokenizer.json"}'
```

未匹配或加载失败时使用启发式估算。即使使用匹配分词器，服务端聊天模板也可能带来偏差。普通和流式响应返回 usage 时，按模型和是否携带工具分别校准后续输入估算。校准系数仅在当前进程有效，可在 `token_usage` 日志查看。对不支持流式用量的网关可设置 `LLM_STREAM_USAGE=0`。

### 任务更新、证据回查与模型统计

- 导购规划在原 JSON 响应中附带 `extraction`。模型可提出当前主体原文、排除操作和背景摘录。后端验证原文与适用范围，明确规则优先。多主体且能定位本人需求时，优先检索本人对应的品类和预算。普通请求选择一个检索焦点。明确要求分别推荐时按下方规则分组。
- `task_update.operations` 记录排除条件变更。“不要白色”对应 ADD，“白色还是不行”在已有排除时对应 KEEP，“取消排除白色”对应 REMOVE，“清空排除”对应 CLEAR。单独提及不会删除原有条件。
- 同账号同会话的成功导购会增量更新场景、对象、需求、原因、规格五类摘要。每类保留一个最近的原文摘录及消息 ID，作为历史背景参与预算裁剪。摘要不替代 P1 硬约束。换品类、临时任务和无痕请求有独立边界。
- 知识资料按句子和换行切分，保护首尾句、条件和例外及相邻句。保护内容过长时保留原段，必要时整体退出模型上下文。工具消息在 JSON 序列化后复检 3500 字符上限，超限逐级缩减，极端情况下返回 `tool_payload_omitted`。
- 管理员从 trace 的 `task_update.background` 获取消息 ID，通过 `GET /api/v1/admin/agent/runs/{rid}/sources/{mid}` 查阅同一任务引用的用户原话。从 `tool_observation.raw_seq` 获取快照序号，通过 `GET /api/v1/admin/agent/runs/{rid}/observations/{seq}` 回查当时只读商品、知识、图片搜索工具成功返回的完整数据。快照与运行轨迹一起保存，增加数据库占用，不追溯旧版本未保存的字段。普通 trace 不直接返回完整快照。
- `planner`、`fc`、`answer` 的 `token_usage` 事件分别记录模型用量、`cached_tokens`、`ttft_ms` 和 `duration_ms`。TTFT 计至首次非空正文或工具调用增量，不计角色和思考片段。网关未上报缓存时记为 null。关闭规划与工具流式调用可设置 `LLM_STAGE_STREAM=0`，此时 TTFT 为 null。Qwen3.5/3.6 的这三个流式阶段默认请求关闭深度思考，可分别用 `LLM_PLANNER_THINKING=1`（规划和工具）和 `LLM_ANSWER_THINKING=1`（回答）恢复服务端默认行为。

### 规格筛选和分组导购

- “推荐 500 元以内黑色 42 码的跑鞋”会检查同一在售 SKU 的颜色、尺码、价格和库存。长期鞋码只参与规格优选。已知颜色排除条件优先匹配可核实的规格，配色缺失时标注待确认。商品卡上的库存是查询时快照，加购会重新校验。无法确定规格时请在详情选择。
- “推荐头戴式耳机”后继续说“预算降到 150 元”，会保留头戴式限制。支持鞋、耳机、电脑、鼠标、咖啡、外套的常用子类。规格识别目前覆盖常见中文颜色、数字鞋码、GB/TB 存储、毫升和英寸，依赖商品字段质量。
- “分别推荐，我自己要 500 元内的跑鞋，同事要 300 元内的休闲鞋”可以分组展示。支持 2 至 4 个可识别对象，每人一个品类。可以接着说“同事的预算改为 100 元”。只有自己的分组调用个人偏好。加购请注明对象，如“把同事的第一件加入购物车”。
- 管理员请求 `GET /api/v1/admin/agent/model-usage?limit=500` 可查看最近最多 5000 条模型调用事件的分阶段统计。TTFT 和总时长按有效样本计算 P50/P95，Token 按模型分别求和，缺失项显示 null 并给出样本量。
- 准备参考目录后运行 `python -m eval.ranking_benchmark local-data/reference-source`。脚本导入内存 SQLite，关闭外部向量和重排服务，按目录中的品类和品牌生成偏好。以同品牌同品类商品为相关项，对比有无品牌加权的 MRR@5 和 NDCG@5。它检验排序机制，不代表真实用户点击或成交效果。

## 工具调度与自动纠错

默认 `agent.tool_mode=classic`。切换到 `fc` 并启用模型后，模型可以在一轮中提出多项只读调用。两种模式都使用 DAG 调度器。购物车、下单等写操作留在原业务事务中，模型和 MCP 不能直接调用。

- 参数校验使用 Pydantic 2。模型、MCP 和服务端共享参数定义，服务端单独校验内部字段。拒绝未知字段、重复 JSON 键、非法类型和越界数值。
- 每批最多 32 个节点，先检查依赖和环。商品检索与知识检索可并行，依赖检索结果的详情查询等待上游完成。各分支使用独立数据库会话，按声明顺序合并。失败只阻断依赖分支。
- FC 在单次运行内按规范化参数检测重复调用和周期序列，同时检查连续错误及重复结果。触发后停止模型循环，保留可用结果并按需执行有限回退。
- Reflection 只调整预设检索策略。FC 商品查空时按用户原约束重查，售后问答缺少主题证据时可用同义词重查一次。按账号、会话和任务范围读取成功运行的评估记录。连续两次纠错找回证据后优先采用修正策略，失效回退，连续使用两次后重新试探原策略。评估依据是检索结果，不代表用户满意度。不会训练模型或改写系统提示。

| 配置 | 默认值 | 范围和用途 |
| --- | --- | --- |
| `agent.parallelism` | 4 | 每批 1–6 个并发节点，进程内共享 6 个调度线程 |
| `agent.dag_timeout_seconds` | 30 | 每批 1–120 秒。超时取消排队任务并丢弃迟到结果，已运行的读取可能继续到工具自身超时 |
| `agent.loop_window` | 8 | 3–64 次调用，窗口不跨运行 |
| `agent.max_steps` | 2 | FC 每次运行最多 1–6 次模型工具调用。较长周期需要足够的调用预算和窗口 |
| `agent.reflection_enabled` | true | 控制跨轮策略学习和知识重查，关闭后仍保留基础商品兜底 |

运行轨迹中可查看 `dag.node`、`fc.invalid_arguments`、`fc.loop_detected` 和 `reflection.evaluation`。执行 `python -m pytest -q tests/test_orchestration.py tests/test_flow.py` 验证调度、纠错和购物流程。
