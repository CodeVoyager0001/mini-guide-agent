"""动态配置中心：DB 持久化 + 内存缓存 + 热更新。

对应参考项目的 Nacos 配置中心 + 管理端修改。默认值在启动时落库；
运行时通过 get()/get_int() 读取，PATCH 后立即生效，无需重启。
"""

import json
import logging
import os
import threading
import time

import httpx
from sqlalchemy import select

from .config import settings
from .db import SessionLocal
from .models import AppConfig

DEFAULTS: dict[str, tuple[object, str]] = {
    "ai.active_provider": ("primary", "模型端点 primary 或 alternate，密钥仅从环境变量读取"),
    "ai.planner_model": (settings.ai_small_model, "意图路由/规划模型（LLM 启用时生效）"),
    "ai.chat_model": (settings.ai_large_model, "回答生成模型（LLM 启用时生效）"),
    "agent.parallelism": (4, "单轮只读工具最大并行数，1 至 6"),
    "agent.dag_timeout_seconds": (30, "单批工具图总超时，最多 120 秒"),
    "agent.loop_window": (8, "循环检测滑动窗口，3 至 64"),
    "agent.reflection_enabled": (True, "根据同会话的检索修复结果调整后续 FC 约束"),
    "agent.max_steps": (2, "模型工具调用总数，上限 6"),
    "risk.blocked_terms": ("刷券,套现,绕过登录,优惠券漏洞", "风险关键词，逗号分隔"),
    "agent.followups_enabled": (True, "生成追问"),
    "rag.top_k": (settings.rag_top_k, "知识检索返回片段数"),
    "catalog.search_limit": (5, "商品检索返回条数"),
    "rate.limit_per_minute": (settings.rate_limit_per_minute, "限流：每窗口请求上限"),
    "context.max_tokens": (8000, "上下文 token 预算（含输出预留）"),
    "agent.tool_mode": ("classic", "工具调度模式：classic（规则两跳）| fc（模型 function calling）"),
    "tool.timeout_seconds": (5, "单个工具执行超时（秒）"),
    "tool.cache_ttl_seconds": (60, "只读工具结果缓存 TTL（秒）"),
}

_cache: dict[str, object] = {}
_loaded = False


def _coerce(value, default):
    if isinstance(default, bool):
        return str(value).lower() in {"true", "1", "yes", "on"}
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
    refresh()


_lock = threading.RLock()
_refresh_at = 0.0
log = logging.getLogger("mini_agent.config")


def validated(key, value):
    default = DEFAULTS[key][0]
    if value is None or isinstance(value, (list, dict)):
        raise ValueError(key)
    if isinstance(default, bool) and str(value).lower() not in {
        "true",
        "false",
        "1",
        "0",
        "on",
        "off",
        "yes",
        "no",
    }:
        raise ValueError(key)
    result = _coerce(value, default)
    if key == "agent.tool_mode" and result not in {"classic", "fc"}:
        raise ValueError(key)
    if key == "ai.active_provider" and result not in {"primary", "alternate"}:
        raise ValueError(key)
    if type(default) is int and result <= 0:
        raise ValueError(key)
    if key=="agent.loop_window" and not 3<=result<=64:
        raise ValueError(key)
    if key=="agent.dag_timeout_seconds" and result>120:
        raise ValueError(key)
    if key in {"catalog.search_limit","rag.top_k"} and result>50:
        raise ValueError(key)
    if key in {"agent.max_steps","agent.parallelism"} and result > 6:
        raise ValueError(key)
    if isinstance(result, str) and len(result) > 4096:
        raise ValueError(key)
    return result


def nacos_config():
    return os.getenv("NACOS_URL", "").rstrip("/") + "/v1/cs/configs", {
        "group": os.getenv("NACOS_GROUP", "MINI_GUIDE"),
        "dataId": os.getenv("NACOS_DATA_ID", "mini-guide.json"),
    }


def refresh():
    global _refresh_at
    with _lock:
        _refresh_at = time.monotonic() + 15
        try:
            with SessionLocal() as db:
                values = {
                    r.key: validated(r.key, r.value)
                    for r in db.scalars(select(AppConfig))
                    if r.key in DEFAULTS
                }
            if os.getenv("NACOS_URL"):
                url, params = nacos_config()
                resp = httpx.get(url, params=params, timeout=2, trust_env=False)
                if resp.status_code != 404:
                    config = resp.raise_for_status().json()
                    values.update({k: validated(k, v) for k, v in config.items() if k in DEFAULTS})
            _cache.update(values)
        except (httpx.HTTPError, TypeError, ValueError, AttributeError) as exc:
            log.warning("配置刷新失败，保留上次快照 %s", type(exc).__name__)


def get(key: str, default=None):
    if not _loaded:
        load()
    elif time.monotonic() >= _refresh_at:
        refresh()
    return _cache.get(key, default)


def get_int(key: str, default: int) -> int:
    try:
        return int(get(key, default))
    except (TypeError, ValueError):
        return default


def set_value(key: str, value, updated_by: str = "") -> None:
    if key not in DEFAULTS:
        raise KeyError(key)
    coerced = validated(key, value)
    with _lock, SessionLocal() as db:
        row = db.get(AppConfig, key)
        if not row:
            raise KeyError(key)
        row.value = coerced
        row.updated_by = updated_by
        if os.getenv("NACOS_URL"):
            url, params = nacos_config()
            snapshot = {k: _cache.get(k, default) for k, (default, _) in DEFAULTS.items()}
            snapshot[key] = coerced
            resp = httpx.post(
                url,
                data={**params, "type": "json", "content": json.dumps(snapshot, ensure_ascii=False)},
                timeout=3,
                trust_env=False,
            )
            if resp.raise_for_status().text.strip() != "true":
                raise httpx.RequestError("Nacos publish failed")
        db.commit()
        _cache[key] = coerced


def all_items() -> list[dict]:
    with SessionLocal() as db:
        rows = db.execute(select(AppConfig).order_by(AppConfig.key)).scalars().all()
        return [
            {
                "key": row.key,
                "domain": row.key.split(".")[0],
                "config_key": row.key,
                "is_secret": False,
                "config_value": str(_cache.get(row.key, row.value))
                if type(row.value) is not bool
                else str(_cache.get(row.key, row.value)).lower(),
                "value_type": {bool: "bool", int: "int"}.get(type(row.value), "string"),
                "value": _cache.get(row.key, row.value),
                "description": row.description,
                "updated_by": row.updated_by,
                "updated_at": row.updated_at.isoformat() if row.updated_at else "",
            }
            for row in rows
        ]
