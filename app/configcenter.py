"""动态配置中心：DB 持久化 + 内存缓存 + 热更新。

对应参考项目的 Nacos 配置中心 + 管理端修改。默认值在启动时落库；
运行时通过 get()/get_int() 读取，PATCH 后立即生效，无需重启。
"""
from sqlalchemy import select

from .db import SessionLocal
from .models import AppConfig

DEFAULTS: dict[str, tuple[object, str]] = {
    "ai.planner_model": ("qwen-plus", "意图路由/规划模型（LLM 启用时生效）"),
    "ai.chat_model": ("qwen3.6-plus", "回答生成模型（LLM 启用时生效）"),
    "rag.top_k": (3, "知识检索返回片段数"),
    "catalog.search_limit": (5, "商品检索返回条数"),
    "rate.limit_per_minute": (120, "限流：每窗口请求上限"),
    "context.max_tokens": (8000, "上下文 token 预算（含输出预留）"),
    "agent.tool_mode": ("classic", "工具调度模式：classic（规则两跳）| fc（模型 function calling）"),
    "tool.timeout_seconds": (5, "单个工具执行超时（秒）"),
    "tool.cache_ttl_seconds": (60, "只读工具结果缓存 TTL（秒）"),
}

_cache: dict[str, object] = {}
_loaded = False


def _coerce(value, default):
    if isinstance(default, bool):
        return bool(value)
    if isinstance(default, int):
        return int(value)
    if isinstance(default, float):
        return float(value)
    return str(value)


def load() -> None:
    """启动时调用：建默认值 + 读缓存。"""
    global _loaded
    with SessionLocal() as db:
        rows = db.execute(select(AppConfig)).scalars().all()
        existing = {row.key for row in rows}
        for key, (value, description) in DEFAULTS.items():
            if key not in existing:
                db.add(AppConfig(key=key, value=value, description=description, updated_by="system"))
        db.commit()
        rows = db.execute(select(AppConfig)).scalars().all()
        _cache.clear()
        for row in rows:
            default = DEFAULTS.get(row.key, (row.value, ""))[0]
            _cache[row.key] = _coerce(row.value, default)
    _loaded = True


def get(key: str, default=None):
    if not _loaded:
        load()
    return _cache.get(key, default)


def get_int(key: str, default: int) -> int:
    try:
        return int(get(key, default))
    except (TypeError, ValueError):
        return default


def set_value(key: str, value, updated_by: str = "") -> None:
    if key not in DEFAULTS:
        raise KeyError(key)
    default = DEFAULTS[key][0]
    coerced = _coerce(value, default)
    with SessionLocal() as db:
        row = db.get(AppConfig, key)
        if row is None:
            raise KeyError(key)
        row.value = coerced
        row.updated_by = updated_by
        db.commit()
    _cache[key] = coerced


def all_items() -> list[dict]:
    with SessionLocal() as db:
        rows = db.execute(select(AppConfig).order_by(AppConfig.key)).scalars().all()
        return [
            {
                "key": row.key,
                "value": _cache.get(row.key, row.value),
                "description": row.description,
                "updated_by": row.updated_by,
                "updated_at": row.updated_at.isoformat() if row.updated_at else "",
            }
            for row in rows
        ]
