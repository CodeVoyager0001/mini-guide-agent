"""工具网关：所有工具调用的唯一执行入口（策略 → 缓存 → 超时/重试 → 结构化错误）。

设计（对应经验贴"封装不是包函数"）：
- 策略：意图白名单（tool_policy），越权直接 deny 并留 trace
- 缓存：只读且可缓存工具按"归一化参数"做 Redis 缓存（TTL 可配），命中留 cache.hit
- 超时：线程池 + future.result(timeout)；超时返回结构化错误（线程无法强杀，已知边界）
- 重试：只有只读工具允许重试（网络/超时类错误），写工具绝不重试
- 错误：任何失败都转成结构化 ToolResult，供模型自我修正 / 上层降级
"""

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Callable

from .. import configcenter, redis_state
from . import tool_policy, tools

READ_ONLY = {
    "search_products": True,
    "get_product": True,
    "search_knowledge": True,
    "search_by_image": True,
    "add_to_cart": False,
}
CACHEABLE = {"search_products", "get_product", "search_knowledge"}
RETRYABLE_ERRORS = (ConnectionError, TimeoutError)

_executor = ThreadPoolExecutor(max_workers=8)


def _cache_key(name: str, params: dict) -> str:
    normalized = {
        key: params[key] for key in sorted(params) if params[key] not in (None, "", []) and key != "db"
    }
    digest = hashlib.sha1(
        json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return f"toolcache:{name}:{digest}"


def _structured_error(code: str, message: str, retryable: bool = False) -> tools.ToolResult:
    return tools.ToolResult(False, {"error": {"code": code, "message": message, "retryable": retryable}})


def call(
    *, db, trace, intent: str, name: str, cache_params: dict, runner: Callable[[], tools.ToolResult]
) -> tools.ToolResult:
    if not tool_policy.is_allowed(intent, name):
        trace.write("policy", "deny", tool=name, intent=intent)
        return _structured_error("policy_denied", f"工具 {name} 不被意图 {intent} 允许")
    trace.write("policy", "allow", tool=name, intent=intent)

    if name not in READ_ONLY or not READ_ONLY[name]:
        # 写操作必须在请求事务内同步完成，不能让已超时的后台线程继续提交。
        try:
            return runner()
        except Exception as exc:
            from fastapi import HTTPException

            if db is not None:
                db.rollback()
            if isinstance(exc, HTTPException):
                return _structured_error(exc.detail["code"], exc.detail["message"])
            trace.write("tool", "error", tool=name, error=type(exc).__name__)
            return _structured_error("tool_unavailable", "操作没有完成，请刷新后核对")
    cache_key = ""
    live_stock = name == "search_products" and (
        cache_params.get("requirements") or cache_params.get("negative")
        or any(k=="size" for k,_ in cache_params.get("preferences") or [])
    )
    if name in CACHEABLE and not live_stock:
        if db is not None:
            from ..models import DataVersion

            version = db.get(DataVersion, "catalog")
            cache_params = {
                **cache_params,
                "_ver": version.version if version else 0,
                "_scope": db.bind.url.database,
            }
        cache_key = _cache_key(name, cache_params)
        cached = redis_state.get_json(cache_key)
        trace.write("cache", "hit" if cached is not None else "miss", tool=name, key=cache_key[-12:])
        if cached is not None:
            return tools.ToolResult(True, cached)

    timeout_seconds = configcenter.get_int("tool.timeout_seconds", 5)
    attempts = 2 if READ_ONLY[name] else 1
    last_error = ""
    for attempt in range(1, attempts + 1):
        try:
            future = _executor.submit(runner)
            result = future.result(timeout=timeout_seconds)
        except FutureTimeout:
            last_error = f"timeout>{timeout_seconds}s"
            trace.write("tool", "timeout", tool=name, seconds=timeout_seconds, attempt=attempt)
            if attempt < attempts:
                trace.write("tool", "retry", tool=name, attempt=attempt, error=last_error)
                time.sleep(0.1 * attempt)
                continue
            return _structured_error(
                "tool_timeout", f"{name} 执行超过 {timeout_seconds}s", retryable=True
            )
        except RETRYABLE_ERRORS as exc:
            last_error = str(exc)
            trace.write("tool", "error", tool=name, error=last_error, attempt=attempt)
            if attempt < attempts:
                trace.write("tool", "retry", tool=name, attempt=attempt, error=last_error)
                time.sleep(0.1 * attempt)
                continue
            return _structured_error(
                "tool_unavailable", f"{name} 暂时不可用：{last_error}", retryable=True
            )
        except Exception as exc:  # noqa: BLE001 —— 业务异常不重试，结构化返回
            trace.write("tool", "error", tool=name, error=str(exc))
            return _structured_error("tool_error", f"{name} 执行失败：{exc}", retryable=False)

        if not result.ok:
            trace.write("tool", "error", tool=name, error=str(result.data.get("error", "")))
            return result
        if cache_key:
            redis_state.set_json(
                cache_key, result.data, ttl=configcenter.get_int("tool.cache_ttl_seconds", 60)
            )
        return result

    return _structured_error("tool_error", f"{name} 失败：{last_error}")
