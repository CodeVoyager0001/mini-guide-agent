import json
import time
from typing import Iterator

from sqlalchemy.orm import Session

from ..db import new_id
from ..models import AgentRun, AgentTraceEvent, Message
from . import tools
from .planner import Plan, decide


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


def _stream_text_and_end(db: Session, run: AgentRun, trace: TraceWriter, answer: str,
                         blocks: list[dict], followups: list[str]) -> Iterator[str]:
    for piece in chunk_text(answer):
        yield sse_frame("text_delta", {"type": "text_delta", "run_id": run.id, "delta": piece})
        time.sleep(0.01)

    run.reply = answer
    db.commit()
    trace.write("answer", "final", length=len(answer))
    db.add(Message(
        id=new_id("msg"), session_id=run.session_id, account_id=run.account_id,
        client_message_id=None, role="assistant", content=answer, run_id=run.id,
    ))
    db.commit()
    yield sse_frame("message_end", {
        "type": "message_end", "run_id": run.id, "content": answer,
        "blocks": blocks, "followups": followups,
    })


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


def _stream_guide(db: Session, run: AgentRun, plan: Plan, trace: TraceWriter) -> Iterator[str]:
    # ReAct 第 1 步：检索商品
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "正在检索商品库"})
    yield _thinking(run.id, "tool.search_products", "检索商品库", "running", 2)
    result = tools.search_products(
        db, category_name=plan.category_name, keywords=plan.keywords, budget=plan.budget,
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
        detail = tools.get_product(db, product_id=items[0]["product_id"])
        trace.write("tool", "tool_call", tool="get_product", args={"product_id": items[0]["product_id"]})
        trace.write("tool", "tool_observation", tool="get_product", found=detail.ok)
        yield _thinking(run.id, "tool.get_product", "读取首选商品详情", "done", 3)

    answer, followups = _compose_answer(plan, items)
    blocks = [{"type": "product_cards", "items": items}]
    yield sse_frame("block_delta", {"type": "block_delta", "run_id": run.id, "block": blocks[0]})
    yield from _stream_text_and_end(db, run, trace, answer, blocks, followups)


def _stream_add_to_cart(db: Session, run: AgentRun, user_message: Message, trace: TraceWriter) -> Iterator[str]:
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "tools", "text": "正在定位要加购的商品"})
    product = tools.find_product_in_text(db, user_message.content)
    if product is None:
        answer = "没有识别出要加入购物车的商品，可以说得更具体一些，比如「把 轻语 Run 3 加入购物车」。"
        yield from _stream_text_and_end(db, run, trace, answer, [], ["推荐一双 500 元以内的运动鞋"])
        return

    yield _thinking(run.id, "tool.add_to_cart", f"加入购物车：{product.name}", "running", 2)
    trace.write("tool", "tool_call", tool="add_to_cart", args={"product_id": product.id, "quantity": 1})
    result = tools.add_to_cart(db, account_id=run.account_id, product_id=product.id, quantity=1)
    trace.write("tool", "tool_observation", tool="add_to_cart", ok=result.ok, data=result.data)
    yield _thinking(run.id, "tool.add_to_cart", f"加入购物车：{product.name}", "done", 2)

    if result.ok:
        answer = f"已经把「{product.name}」加入购物车，当前共 {result.data['quantity']} 件。"
    else:
        answer = "加购失败：商品库存不足或已下架。"
    yield from _stream_text_and_end(db, run, trace, answer, [], ["再推荐一双 500 元以内的运动鞋"])


def run_stream(db: Session, run: AgentRun, user_message: Message) -> Iterator[str]:
    trace = TraceWriter(db, run)
    plan = decide(user_message.content)
    run.intent = plan.intent
    db.commit()
    trace.write("planner", "plan", intent=plan.intent, category=plan.category_name,
                budget=plan.budget, keywords=plan.keywords)

    yield sse_frame("message_start", {"type": "message_start", "run_id": run.id,
                                      "session_id": run.session_id, "trace_id": run.trace_id})
    yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "planner", "text": "正在理解你的需求"})
    yield _thinking(run.id, "planner", "分析需求并制定计划", "running", 1)
    yield _thinking(run.id, "planner", "分析需求并制定计划", "done", 1)

    try:
        if plan.intent == "add_to_cart":
            yield from _stream_add_to_cart(db, run, user_message, trace)
        elif plan.intent == "chit_chat":
            answer = "我是迷你导购小助手：告诉我预算和场景，比如「帮我找一双适合夏天通勤的运动鞋，500 元以内」。"
            yield from _stream_text_and_end(db, run, trace, answer, [], ["推荐一款 300 元以内的面霜"])
        else:
            yield from _stream_guide(db, run, plan, trace)
        run.status = "succeeded"
        db.commit()
        trace.write("run", "end", status="succeeded")
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        run.status = "failed"
        run.reply = f"执行失败：{exc}"
        db.commit()
        trace.write("run", "error", error=str(exc))
        yield sse_frame("status", {"type": "status", "run_id": run.id, "stage": "error", "text": "执行失败"})
        yield sse_frame("message_end", {"type": "message_end", "run_id": run.id, "content": run.reply,
                                        "blocks": [], "followups": []})
