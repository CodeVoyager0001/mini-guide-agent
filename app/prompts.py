"""Prompt 管理：落库 + 版本化 + 发布/回滚 + 内存缓存。

对应参考项目的 agent_prompts / publish_records。运行时通过 get() 读最新版本，
管理端 PUT 发布后立即生效（无需重启）；历史版本可回滚（回滚也记一条新版本）。
"""

import time

from sqlalchemy import select

from .db import SessionLocal
from .models import AgentPrompt, AgentPromptHistory

DEFAULTS: dict[str, str] = {
    "intent.compare_decide": "比较候选在用户关心的维度上的差别，给出有取舍的选择建议。",
    "intent.product_deep": "逐一核实用户关心的规格与使用条件，明确说明缺少的信息。",
    "intent.category_shop_no_brand": "按品类和用途筛选，说明候选的优势和适用人群。",
    "intent.category_shop_brand": "限定用户指定品牌，仅从实际命中的商品中推荐。",
    "intent.category_shop_complex": "核实预算、规格、排除项和库存，指出尚未验证的条件。",
    "intent.open_explore": "给出几个不同的购物方向，再询问用户希望优先考虑的方向。",
    "intent.outfit_styling": "围绕场合、风格和已有单品，说明搭配思路与替代方案。",
    "intent.scene_solution": "按使用场景区分必需品和可选品，并核算预算和取舍。",
    "planner_system": (
        "你是电商导购系统的意图路由，只输出一个 JSON 对象，不要输出其它内容。\n"
        "字段定义：\n"
        '- intent: "guide"（想买/想找/想推荐商品，含询问某商品价格、有没有某类商品）| '
        '"add_to_cart"（要求把商品加入购物车）| '
        '"knowledge_qa"（政策/尺码/保修/退货/用法/材质/发票等说明类问题）| '
        '"chit_chat"（寒暄、指代不明或与购物无关）\n'
        '- category_name: "运动鞋服" | "手机数码" | "护肤美妆" | null\n'
        "- budget: 数字（单位元）或 null\n"
        "- keywords: 中文关键词数组\n"
        '- guide_type: "product" | "compare"（对比两款）| "outfit"（搭配/穿搭）| "browse"（随便逛逛）| null\n'
        "判断要点：\n"
        "1. 含「有没有」「适合…吗」「多少钱」的找货/问价问题一律是 guide，不是 knowledge_qa\n"
        "2. knowledge_qa 只用于询问政策、使用说明、保修、尺码选择方法等知识问题\n"
        "3. 「这个/它」等指代不明、无法确定商品的问题，判为 chit_chat\n"
        "4. 加入购物车动作优先于其它意图\n"
        "示例输入：有没有适合敏感肌的面霜\n"
        '示例输出：{"intent":"guide","category_name":"护肤美妆","budget":null,"keywords":["敏感肌"],"guide_type":"product"}'
    ),
    "guide_system": (
        "你是「小猪小狗」电商导购助手。只依据用户问题里提供的商品资料回答，禁止编造不存在的商品或参数。"
        "回答用简体中文、80 字以内：先给结论，再给一句推荐理由，最后给一句下一步建议。"
    ),
    "knowledge_system": (
        "你是电商客服知识助手。只依据提供的资料片段回答，回答末尾注明来源标题；"
        "资料不足时直接说明不知道，不要编造。"
    ),
}

_cache: dict[str, str] = {}
_versions: dict[str, int] = {}
_loaded = False
_refresh_at = 0.0


def load() -> None:
    global _loaded, _refresh_at
    _refresh_at = time.monotonic() + 15
    with SessionLocal() as db:
        rows = db.execute(select(AgentPrompt)).scalars().all()
        existing = {row.key for row in rows}
        for key, content in DEFAULTS.items():
            if key not in existing:
                db.add(AgentPrompt(key=key, content=content, version=1, updated_by="system"))
                db.add(
                    AgentPromptHistory(
                        key=key, version=1, content=content, action="seed", actor="system"
                    )
                )
        db.commit()
        rows = db.execute(select(AgentPrompt)).scalars().all()
        _cache.clear()
        _versions.clear()
        for row in rows:
            _cache[row.key] = row.content
            _versions[row.key] = row.version
    _loaded = True


def get(key: str, default: str | None = None) -> str:
    if not _loaded or time.monotonic() >= _refresh_at:
        try:
            load()
        except Exception:  # noqa: BLE001 —— 无数据库环境（如单测）时退回内置默认值
            pass
    return _cache.get(key) or DEFAULTS.get(key, default or "")


def publish(key: str, content: str, actor: str = "") -> int:
    content = content.strip()
    if key not in DEFAULTS:
        raise KeyError(key)
    if len(content) < 20:
        raise ValueError("prompt 内容过短")
    with SessionLocal() as db:
        row = db.get(AgentPrompt, key, with_for_update=True)
        if row is None:
            row = AgentPrompt(key=key, content=content, version=1, updated_by=actor)
            db.add(row)
            new_version = 1
        else:
            row.version += 1
            row.content = content
            row.updated_by = actor
            new_version = row.version
        db.add(
            AgentPromptHistory(
                key=key, version=new_version, content=content, action="publish", actor=actor
            )
        )
        db.commit()
    _cache[key] = content
    _versions[key] = new_version
    return new_version


def rollback(key: str, version: int, actor: str = "") -> int:
    if key not in DEFAULTS:
        raise KeyError(key)
    with SessionLocal() as db:
        target = (
            db.execute(
                select(AgentPromptHistory).where(
                    AgentPromptHistory.key == key,
                    AgentPromptHistory.version == version,
                )
            )
            .scalars()
            .first()
        )
        if target is not None:
            content = target.content
        elif version == 1:
            # 兼容：老库在 seed 历史机制上线前创建的 v1，直接回退到内置默认值
            content = DEFAULTS[key]
        else:
            raise ValueError("目标版本不存在")
        row = db.get(AgentPrompt, key)
        row.version += 1
        row.content = content
        row.updated_by = actor
        db.add(
            AgentPromptHistory(
                key=key, version=row.version, content=content, action="rollback", actor=actor
            )
        )
        db.commit()
        new_version = row.version
    _cache[key] = content
    _versions[key] = new_version
    return new_version


def all_items() -> list[dict]:
    items = []
    with SessionLocal() as db:
        rows = db.execute(select(AgentPrompt).order_by(AgentPrompt.key)).scalars().all()
        for row in rows:
            items.append(
                {
                    "key": row.key,
                    "version": row.version,
                    "updated_by": row.updated_by,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else "",
                    "prompt_id": row.key,
                    "prompt_key": row.key,
                    "title": row.key,
                    "content": row.content,
                    "status": "active",
                    "description": "",
                    "published_at": row.updated_at.isoformat(),
                    "created_at": row.updated_at.isoformat(),
                    "preview": _cache.get(row.key, row.content)[:60],
                }
            )
    return items


def history(key: str) -> list[dict]:
    with SessionLocal() as db:
        rows = (
            db.execute(
                select(AgentPromptHistory)
                .where(AgentPromptHistory.key == key)
                .order_by(AgentPromptHistory.id.desc())
                .limit(20)
            )
            .scalars()
            .all()
        )
        return [
            {
                "version": row.version,
                "action": row.action,
                "actor": row.actor,
                "created_at": row.created_at.isoformat(),
                "preview": row.content[:60],
            }
            for row in rows
        ]
