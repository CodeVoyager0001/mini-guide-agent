import json
import time
from dataclasses import asdict
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import configcenter, prompts, redis_state, token_budget
from ..config import settings
from ..db import new_id
from ..models import AgentRun, AgentTraceEvent, Message, Product, StoredFile
from ..rag import retriever
from . import llm, memory, tool_gateway, tool_schemas, tools
from .guard import AnswerGuard
from .planner import Plan, decide

# —— 运行取消：标记存 Redis（跨实例共享），Redis 不可用时自动降级内存 ——


def request_cancel(run_id: str) -> None:
    redis_state.request_cancel(run_id)


def is_canceled(run_id: str) -> bool:
    return redis_state.is_canceled(run_id)


def clear_cancel(run_id: str) -> None:
    redis_state.clear_cancel(run_id)


def sse_frame(event: str, payload: dict) -> str:
    """SSE 分帧：event + data 两行，空行结束。前端/curl -N 都按这个协议解析。"""
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def chunk_text(text: str, size: int = 28) -> Iterator[str]:
    for index in range(0, len(text), size):
        yield text[index:index + size]


class TraceWriter:
    def __init__(self, db: Session, run: AgentRun):
        self.db = db
        self.run = run
        self.seq = 0

    def write(self, stage: str, event_type: str, **payload) -> None:
        self.seq += 1
        self.db.add(AgentTraceEvent(
            run_id=self.run.id, seq=self.seq, stage=stage, event_type=event_type, payload=payload,
        ))
        self.db.commit()


def _thinking(run_id: str, step_id: str, title: str, status: str, order: int) -> str:
    return sse_frame("thinking_delta", {
        "type": "thinking_delta",
        "run_id": run_id,
        "step": {"id": step_id, "title": title, "status": status, "order": order},
    })


def _call_tool(db, /, trace: TraceWriter, intent: str, name: str, func, **kwargs):
    """所有工具调用唯一入口：策略→缓存→超时/重试→结构化错误，全部在网关内完成。

    db 声明为位置专属（/）：调用方 kwargs 里的 db=db 会原样透传给工具函数，不会与它冲突。
    """
    cache_params = {key: value for key, value in kwargs.items() if key != "db"}
    return tool_gateway.call(
        db=db, trace=trace, intent=intent, name=name,
        cache_params=cache_params, runner=lambda: func(**kwargs),
    )


def _history_prompt(history: list[dict]) -> str:
    if not history:
        return ""
    return f"对话历史（最近在前，JSON）：{json.dumps(history, ensure_ascii=False, separators=(',', ':'))}\n"


def _persist_and_end(db: Session, run: AgentRun, trace: TraceWriter, answer: str,
                     blocks: list[dict], followups: list[str], model: str) -> Iterator[str]:
    run.reply = answer
    run.reply_blocks = blocks
    db.commit()
    trace.write("answer", "final", length=len(answer), model=model)
    db.add(Message(
        id=new_id("msg"), session_id=run.session_id, account_id=run.account_id,
        client_message_id=None, role="assistant", content=answer, run_id=run.id,
    ))
    db.commit()
    yield sse_frame("message_end", {
        "type": "message_end", "run_id": run.id, "content": answer,
        "blocks": blocks, "followups": followups,
    })


def _stream_text_and_end(db: Session, run: AgentRun, trace: TraceWriter, answer: str,
                         blocks: list[dict], followups: list[str]) -> Iterator[str]:
    """模板回答路径（无模型 Key 时的兜底）：分块流式输出。"""
    emitted: list[str] = []
    for piece in chunk_text(answer):
        if is_canceled(run.id):
            break
        emitted.append(piece)
        yield sse_frame("text_delta", {"type": "text_delta", "run_id": run.id, "delta": piece})
        time.sleep(0.01)
    final_text = "".join(emitted)
    yield from _persist_and_end(db, run, trace, final_text, blocks, followups, model="template")


def _stream_answer(db: Session, run: AgentRun, trace: TraceWriter, *, system: str, user_prompt: str,
                   fallback_answer: str, blocks: list[dict], followups: list[str],
                   guard: AnswerGuard | None = None) -> Iterator[str]:
    """回答路径：有 Key 走大模型流式生成（带输出守卫）；无 Key / 上游失败时降级模板。"""
    if not llm.enabled():
        yield from _stream_text_and_end(db, run, trace, fallback_answer, blocks, followups)
        return

    collected: list[str] = []
    try:
        for delta in llm.chat_stream(system, user_prompt):
            if is_canceled(run.id):
                break
            piece = guard.feed(delta) if guard else delta
            if piece:
                collected.append(piece)
                yield sse_frame("text_delta", {"type": "text_delta", "run_id": run.id, "delta": piece})
        if guard:
            tail = guard.flush()
            if tail:
                collected.append(tail)
                yield sse_frame("text_delta", {"type": "text_delta", "run_id": run.id, "delta": tail})
    except Exception as exc:  # noqa: BLE001
        trace.write("answer", "llm_error", error=str(exc))
        if guard:
            tail = guard.flush()
            if tail:
                collected.append(tail)
                yield sse_frame("text_delta", {"type": "text_delta", "run_id": run.id, "delta": tail})
        if not collected:
            # 一个字都没流出：整段降级模板
            yield from _stream_text_and_end(db, run, trace, fallback_answer, blocks, followups)
            return

    if guard and guard.blocked:
        trace.write("answer", "guard_blocked", blocked=sorted(set(guard.blocked)))
    answer = "".join(collected).strip() or fallback_answer
    yield from _persist_and_end(db, run, trace, answer, blocks, followups,
                                model=configcenter.get("ai.chat_model", settings.ai_large_model))


def _compose_answer(plan: Plan, items: list[dict]) -> tuple[str, list[str]]:
    if not items:
        hint = "换个关键词或放宽预算再试试"
        if plan.category_name:
            hint = f"没有找到符合预算的{plan.category_name}商品，可以放宽预算或换个关键词"
        return f"暂时没有找到匹配的商品。{hint}。", ["帮我推荐 500 元以内的商品"]

    lines = [f"为你找到 {len(items)} 件符合条件的商品："]
    for index, item in enumerate(items, start=1):
        points = "、".join(item["selling_points"][:2]) if item["selling_points"] else ""
        suffix = f"（{points}）" if points else ""
        lines.append(f"{index}. {item['name']} ¥{item['price']:.0f}{suffix}")
    if plan.budget:
        lines.append(f"以上都在 {plan.budget:.0f} 元预算内。")
    lines.append("需要的话，我可以把其中一件加入购物车。")

    followups = ["把第一件加入购物车"]
    if len(items) > 1:
        followups.append(f"对比一下 {items[0]['name']} 和 {items[1]['name']}")
    return "\n".join(lines), followups


def _guard_for_items(db: Session, items: list[dict]) -> AnswerGuard | None:
    """构建输出守卫：禁止模型提到候选列表之外的商品名。"""
    catalog = db.execute(select(Product).where(Product.status == "active")).scalars().all()
    catalog_names = {row.name for row in catalog}
    allowed_names = {item["name"] for item in items}
    return AnswerGuard(forbidden_names=catalog_names - allowed_names)


def _stream_guide_fc(db: Session, run: AgentRun, user_message: Message, plan: Plan,
                     history: list[dict], trace: TraceWriter) -> Iterator[str]:
    """原生 Function Calling 模式：模型自己选工具、自己传参（含 2 步上限）。"""
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "模型正在选择工具"})
    yield _thinking(run.id, "fc.plan", "模型选择工具", "running", 2)
    schemas = tool_schemas.schemas_for_intent("guide")
    system_prompt = prompts.get("guide_system") + \
        "\n你可以调用工具查询商品库；最多调用 2 步，信息足够后停止调用并直接回答用户。"
    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message.content},
    ]
    trace.write("fc", "request", tools=[schema["function"]["name"] for schema in schemas],
                model=configcenter.get("ai.planner_model", settings.ai_small_model))
    products: list[dict] = []
    used_tools: list[str] = []

    for step in range(1, 4):
        try:
            assistant = llm.chat_tools(messages, schemas)
        except Exception as exc:  # noqa: BLE001
            trace.write("fc", "llm_error", error=str(exc))
            break
        tool_calls = assistant.get("tool_calls") or []
        if not tool_calls:
            messages.append({"role": "assistant", "content": assistant.get("content") or ""})
            break
        messages.append({"role": "assistant", "content": assistant.get("content") or "",
                         "tool_calls": tool_calls})
        for call in tool_calls:
            name = (call.get("function") or {}).get("name", "")
            raw_args = (call.get("function") or {}).get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
            except json.JSONDecodeError:
                args = {}
            yield _thinking(run.id, f"fc.tool.{name}", f"调用工具 {name}", "running", 2 + step)
            trace.write("fc", "tool_call", step=step, name=name, args=args)
            used_tools.append(name)
            if name in tool_schemas.SCHEMAS:
                runner = tool_gateway.fc_executor(name)
                result = tool_gateway.call(
                    db=db, trace=trace, intent="guide", name=name,
                    cache_params=args, runner=lambda runner=runner, args=args: runner(db, args),
                )
            else:
                result = tools.ToolResult(False, {"error": {
                    "code": "unknown_tool", "message": f"未知工具 {name}", "retryable": False}})
                trace.write("tool", "error", tool=name, error="unknown_tool")
            if result.ok and name == "search_products":
                products = result.data.get("items", [])
            messages.append({
                "role": "tool", "tool_call_id": call.get("id", ""),
                "content": json.dumps(result.data, ensure_ascii=False)[:4000],
            })
            yield _thinking(run.id, f"fc.tool.{name}", f"调用工具 {name}", "done", 2 + step)

    trace.write("fc", "done", tools=used_tools)
    yield _thinking(run.id, "fc.plan", "模型选择工具", "done", 2)

    if not products:
        result = _call_tool(db, trace, "guide", "search_products", tools.search_products,
                            db=db, category_name=plan.category_name, keywords=plan.keywords,
                            budget=plan.budget,
                            limit=configcenter.get_int("catalog.search_limit", 5))
        if result.ok:
            products = result.data.get("items", [])

    fitted = token_budget.fit_context(
        system=system_prompt, history=history, evidence=products,
        max_tokens=configcenter.get_int("context.max_tokens", 8000),
    )
    trace.write("context", "trim", dropped_history=fitted.dropped_history,
                dropped_evidence=fitted.dropped_evidence,
                estimated_tokens=fitted.estimated_tokens,
                system_over_budget=fitted.system_over_budget)
    items = fitted.evidence
    fallback_answer, followups = _compose_answer(plan, items)
    blocks = [{"type": "product_cards", "items": items}]
    yield sse_frame("block_delta", {"type": "block_delta", "run_id": run.id, "block": blocks[0]})

    final_messages = messages + [{
        "role": "user",
        "content": "请基于以上工具结果，用简体中文、80字以内回答用户：先结论，再一句理由，"
                   "最后一句下一步建议。禁止提及工具结果之外的商品。",
    }]
    guard = _guard_for_items(db, items)
    collected: list[str] = []
    try:
        for delta in llm.stream_messages(final_messages):
            if is_canceled(run.id):
                break
            piece = guard.feed(delta) if guard else delta
            if piece:
                collected.append(piece)
                yield sse_frame("text_delta", {"type": "text_delta", "run_id": run.id, "delta": piece})
        if guard:
            tail = guard.flush()
            if tail:
                collected.append(tail)
                yield sse_frame("text_delta", {"type": "text_delta", "run_id": run.id, "delta": tail})
    except Exception as exc:  # noqa: BLE001
        trace.write("answer", "llm_error", error=str(exc))
        if not collected:
            yield from _stream_text_and_end(db, run, trace, fallback_answer, blocks, followups)
            return
    if guard and guard.blocked:
        trace.write("answer", "guard_blocked", blocked=sorted(set(guard.blocked)))
    answer = "".join(collected).strip() or fallback_answer
    yield from _persist_and_end(db, run, trace, answer, blocks, followups,
                                model=configcenter.get("ai.chat_model", settings.ai_large_model))


def _stream_guide(db: Session, run: AgentRun, user_message: Message, plan: Plan,
                  history: list[dict], trace: TraceWriter) -> Iterator[str]:
    mode = configcenter.get("agent.tool_mode", "classic")
    trace.write("planner", "tool_mode", mode=mode)
    if mode == "fc" and llm.enabled():
        yield from _stream_guide_fc(db, run, user_message, plan, history, trace)
        return
    # ReAct 第 1 步：检索商品
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "正在检索商品库"})
    yield _thinking(run.id, "tool.search_products", "检索商品库", "running", 2)
    result = _call_tool(
        db, trace, plan.intent, "search_products", tools.search_products,
        db=db, category_name=plan.category_name, keywords=plan.keywords, budget=plan.budget,
        limit=configcenter.get_int("catalog.search_limit", 5),
    )
    trace.write("tool", "tool_call", tool="search_products",
                args={"category": plan.category_name, "keywords": plan.keywords, "budget": plan.budget})
    trace.write("tool", "tool_observation", tool="search_products", count=result.data.get("count", 0))
    yield _thinking(run.id, "tool.search_products", "检索商品库", "done", 2)
    items = result.data.get("items", [])

    # ReAct 第 2 步：读取首选商品详情（演示多步工具循环）
    if items:
        yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "正在读取商品详情"})
        yield _thinking(run.id, "tool.get_product", "读取首选商品详情", "running", 3)
        detail = _call_tool(
            db, trace, plan.intent, "get_product", tools.get_product,
            db=db, product_id=items[0]["product_id"],
        )
        trace.write("tool", "tool_call", tool="get_product", args={"product_id": items[0]["product_id"]})
        trace.write("tool", "tool_observation", tool="get_product", found=detail.ok)
        yield _thinking(run.id, "tool.get_product", "读取首选商品详情", "done", 3)

    # 上下文预算：system 保底，history 旧的先丢，商品证据低分先丢
    system_prompt = prompts.get("guide_system")
    fitted = token_budget.fit_context(
        system=system_prompt, history=history, evidence=items,
        max_tokens=configcenter.get_int("context.max_tokens", 8000),
    )
    trace.write("context", "trim", dropped_history=fitted.dropped_history,
                dropped_evidence=fitted.dropped_evidence,
                estimated_tokens=fitted.estimated_tokens,
                system_over_budget=fitted.system_over_budget)
    items = fitted.evidence
    fallback_answer, followups = _compose_answer(plan, items)
    blocks = [{"type": "product_cards", "items": items}]
    yield sse_frame("block_delta", {"type": "block_delta", "run_id": run.id, "block": blocks[0]})
    user_prompt = (
        f"{_history_prompt(fitted.history)}"
        f"用户问题：{user_message.content}\n"
        f"商品资料（JSON）：{json.dumps(items, ensure_ascii=False)}"
    )
    yield from _stream_answer(
        db, run, trace, system=system_prompt, user_prompt=user_prompt,
        fallback_answer=fallback_answer, blocks=blocks, followups=followups,
        guard=_guard_for_items(db, items),
    )


def _stream_knowledge(db: Session, run: AgentRun, user_message: Message,
                      history: list[dict], trace: TraceWriter) -> Iterator[str]:
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "正在检索知识库"})
    yield _thinking(run.id, "tool.search_knowledge", "检索知识库", "running", 2)
    knowledge_result = _call_tool(
        db, trace, "knowledge_qa", "search_knowledge",
        lambda **kw: tools.ToolResult(True, {"items": retriever.search(db, kw["query"], kw["top_k"])}),
        query=user_message.content, top_k=configcenter.get_int("rag.top_k", settings.rag_top_k),
    )
    results = knowledge_result.data.get("items", [])
    trace.write("tool", "tool_call", tool="search_knowledge",
                args={"query": user_message.content, "top_k": configcenter.get_int("rag.top_k", settings.rag_top_k)})
    trace.write("tool", "tool_observation", tool="search_knowledge", count=len(results),
                docs=[item["title"] for item in results], scores=[item["score"] for item in results])
    yield _thinking(run.id, "tool.search_knowledge", "检索知识库", "done", 2)

    # 上下文预算：知识证据同样按分数裁剪
    system_prompt = prompts.get("knowledge_system")
    fitted = token_budget.fit_context(
        system=system_prompt, history=history, evidence=results,
        max_tokens=configcenter.get_int("context.max_tokens", 8000),
    )
    trace.write("context", "trim", dropped_history=fitted.dropped_history,
                dropped_evidence=fitted.dropped_evidence,
                estimated_tokens=fitted.estimated_tokens,
                system_over_budget=fitted.system_over_budget)
    results = fitted.evidence

    if results:
        fallback_answer = "根据知识库资料：\n" + "\n".join(
            f"- {item['text']}（来源：《{item['title']}》）" for item in results
        )
    else:
        fallback_answer = "知识库里暂时没有找到相关内容，可以换个问法，或让我推荐商品。"
    user_prompt = (
        f"{_history_prompt(fitted.history)}"
        f"用户问题：{user_message.content}\n"
        f"资料片段（JSON）：{json.dumps(results, ensure_ascii=False)}"
    )
    yield from _stream_answer(
        db, run, trace, system=system_prompt, user_prompt=user_prompt,
        fallback_answer=fallback_answer, blocks=[],
        followups=["支持退货吗", "帮我推荐 300 元以内的面霜"],
    )


def _stream_add_to_cart(db: Session, run: AgentRun, user_message: Message,
                        trace: TraceWriter) -> Iterator[str]:
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "正在定位要加购的商品"})
    product = tools.find_product_in_text(db, user_message.content)
    used_memory = False
    if product is None:
        # 多轮记忆：用"第一件/它/上一件"指代上一轮推荐的商品
        items = memory.last_products(db, run.session_id)
        index = memory.match_ordinal(user_message.content)
        if index is not None and index < len(items):
            product = tools.get_product_entity(db, items[index]["product_id"])
            used_memory = product is not None
            trace.write("memory", "resolve_ordinal", index=index, used_memory=used_memory)

    if product is None:
        answer = "没有识别出要加入购物车的商品，可以说得更具体一些，比如「把 轻语 Run 3 加入购物车」。"
        yield from _stream_text_and_end(db, run, trace, answer, [], ["推荐一双 500 元以内的运动鞋"])
        return

    yield _thinking(run.id, "tool.add_to_cart", f"加入购物车：{product.name}", "running", 2)
    result = _call_tool(
        db, trace, "add_to_cart", "add_to_cart", tools.add_to_cart,
        db=db, account_id=run.account_id, product_id=product.id, quantity=1,
    )
    trace.write("tool", "tool_call", tool="add_to_cart", args={"product_id": product.id, "quantity": 1})
    trace.write("tool", "tool_observation", tool="add_to_cart", ok=result.ok, data=result.data)
    yield _thinking(run.id, "tool.add_to_cart", f"加入购物车：{product.name}", "done", 2)

    if result.ok:
        prefix = "（根据上一轮推荐）" if used_memory else ""
        answer = f"{prefix}已经把「{product.name}」加入购物车，当前共 {result.data['quantity']} 件。"
    else:
        answer = "加购失败：商品库存不足或已下架。"
    yield from _stream_text_and_end(db, run, trace, answer, [], ["再推荐一双 500 元以内的运动鞋"])


def _stream_image_search(db: Session, run: AgentRun, user_message: Message,
                         attachments: list[dict], history: list[dict], trace: TraceWriter) -> Iterator[str]:
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "正在分析图片"})
    yield _thinking(run.id, "tool.search_by_image", "以图找同款", "running", 2)

    file_id = ""
    if attachments:
        file_id = str(attachments[0].get("file_id", "")).strip()
    record = db.get(StoredFile, file_id) if file_id else None
    if record is None:
        answer = "没有拿到有效的图片，请先上传商品图片，再对我说「帮我找同款」。"
        yield from _stream_text_and_end(db, run, trace, answer, [], ["帮我推荐一款手机"])
        return

    trace.write("tool", "tool_call", tool="search_by_image", args={"file_id": file_id})
    result = _call_tool(
        db, trace, "image_search", "search_by_image", tools.search_by_image,
        db=db, file_path=record.path, top_k=3,
    )
    items = result.data.get("items", [])
    trace.write("tool", "tool_observation", tool="search_by_image", count=len(items),
                distances=[item.get("distance") for item in items])
    yield _thinking(run.id, "tool.search_by_image", "以图找同款", "done", 2)

    if items:
        fallback_answer = "以图找同款的结果：\n" + "\n".join(
            f"{index}. {item['name']} ¥{item['price']:.0f}（相似距离 {item['distance']}）"
            for index, item in enumerate(items, start=1)
        ) + "\n需要的话，我可以把第一件加入购物车。"
        followups = ["把第一件加入购物车"]
    else:
        fallback_answer = "没有找到足够相似的商品，可以换一张主体更清晰、背景更干净的商品图试试。"
        followups = ["帮我推荐一款手机"]

    blocks = [{"type": "product_cards", "items": items}] if items else []
    if blocks:
        yield sse_frame("block_delta", {"type": "block_delta", "run_id": run.id, "block": blocks[0]})
    user_prompt = (
        f"{_history_prompt(history)}"
        f"用户问题：{user_message.content}（附带一张商品图片，走以图找同款）\n"
        f"候选商品（JSON，distance 越小越相似）：{json.dumps(items, ensure_ascii=False)}"
    )
    yield from _stream_answer(
        db, run, trace, system=prompts.get("guide_system"), user_prompt=user_prompt,
        fallback_answer=fallback_answer, blocks=blocks, followups=followups,
        guard=_guard_for_items(db, items),
    )


def run_stream(db: Session, run: AgentRun, user_message: Message,
               attachments: list[dict] | None = None) -> Iterator[str]:
    trace = TraceWriter(db, run)
    attachments = attachments or []
    # 多轮记忆：取最近对话 + 上一轮推荐商品（在规划之前，供指代消解）
    history = memory.recent_turns(db, run.session_id)
    last_items = memory.last_products(db, run.session_id)
    trace.write("memory", "retrieve", turns=len(history), last_product_count=len(last_items),
                attachments=len(attachments))

    # 先发首帧再规划：LLM 规划可能耗时数秒，客户端应立即拿到 run_id 与连接反馈
    yield sse_frame("message_start", {"type": "message_start", "run_id": run.id,
                                      "session_id": run.session_id, "trace_id": run.trace_id})
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "planner", "text": "正在理解你的需求"})
    yield _thinking(run.id, "planner", "分析需求并制定计划", "running", 1)

    planner_started = time.perf_counter()
    plan = decide(user_message.content, history, attachments)
    planner_ms = int((time.perf_counter() - planner_started) * 1000)
    run.intent = plan.intent
    run.plan_json = asdict(plan)
    db.commit()
    trace.write("planner", "plan", intent=plan.intent, category=plan.category_name,
                budget=plan.budget, keywords=plan.keywords, source=plan.source,
                guide_type=plan.guide_type, duration_ms=planner_ms)
    yield _thinking(run.id, "planner", "分析需求并制定计划", "done", 1)

    # 规划阶段被取消：直接收尾（此时还没有任何业务副作用）
    if is_canceled(run.id):
        clear_cancel(run.id)
        run.status = "canceled"
        db.commit()
        trace.write("run", "end", status="canceled")
        yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "canceled", "text": "执行已取消"})
        yield sse_frame("message_end", {"type": "message_end", "run_id": run.id, "content": "",
                                        "blocks": [], "followups": []})
        return

    try:
        if plan.intent == "add_to_cart":
            yield from _stream_add_to_cart(db, run, user_message, trace)
        elif plan.intent == "knowledge_qa":
            yield from _stream_knowledge(db, run, user_message, history, trace)
        elif plan.intent == "image_search":
            yield from _stream_image_search(db, run, user_message, attachments, history, trace)
        elif plan.intent == "chit_chat":
            answer = "我是迷你导购小助手：告诉我预算和场景，比如「帮我找一双适合夏天通勤的运动鞋，500 元以内」。"
            yield from _stream_text_and_end(db, run, trace, answer, [], ["推荐一款 300 元以内的面霜"])
        else:
            yield from _stream_guide(db, run, user_message, plan, history, trace)

        if is_canceled(run.id):
            clear_cancel(run.id)
            run.status = "canceled"
            db.commit()
            yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "canceled", "text": "执行已取消"})
            trace.write("run", "end", status="canceled")
        else:
            run.status = "succeeded"
            db.commit()
            trace.write("run", "end", status="succeeded")
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        clear_cancel(run.id)
        run.status = "failed"
        run.reply = f"执行失败：{exc}"
        db.commit()
        trace.write("run", "error", error=str(exc))
        yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "error", "text": "执行失败"})
        yield sse_frame("message_end", {"type": "message_end", "run_id": run.id, "content": run.reply,
                                        "blocks": [], "followups": []})
