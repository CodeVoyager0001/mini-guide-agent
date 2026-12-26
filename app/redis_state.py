"""Redis 状态外置：限流窗口与运行取消标记跨实例共享。

设计要点：
- 固定窗口按整分钟对齐（rate:{key}:{minute}），多实例天然共享同一计数
- 取消标记 SETEX 600s，跨实例可见；生成器轮询成本 ~0.1ms（本机）
- Redis 不可用时自动降级进程内存（与项目"外部依赖必须可降级"的原则一致）
"""

import json
import logging
import time

import redis as redis_lib

from .config import settings

logger = logging.getLogger("mini_agent.redis_state")

WINDOW_SECONDS = 60
CANCEL_TTL_SECONDS = 600

_client = None
_inited = False
_mem_buckets: dict[str, tuple[int, float]] = {}
_mem_cancels: dict[str, float] = {}


def _client_or_none():
    global _client, _inited
    if _inited:
        return _client
    _inited = True
    if not settings.redis_url or settings.redis_url == "offline://":
        return None
    try:
        client = redis_lib.Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            decode_responses=True,
        )
        client.ping()
        _client = client
        logger.info("redis connected")
    except Exception as exc:  # noqa: BLE001
        _client = None
        logger.warning("redis unavailable, fallback to memory state: %s", type(exc).__name__)
    return _client


def backend() -> str:
    return "redis" if _client_or_none() else "memory"


def allow_rate(key: str, limit: int) -> bool:
    client = _client_or_none()
    if client is not None:
        try:
            bucket = int(time.time() // WINDOW_SECONDS)
            redis_key = f"rate:{key}:{bucket}"
            pipe = client.pipeline()
            pipe.incr(redis_key)
            pipe.expire(redis_key, WINDOW_SECONDS + 2)
            count, _ = pipe.execute()
            return int(count) <= limit
        except Exception:  # noqa: BLE001 —— Redis 抖动时降级内存，不阻断请求
            pass
    now = time.time()
    count, started = _mem_buckets.get(key, (0, now))
    if now - started > WINDOW_SECONDS:
        _mem_buckets[key] = (1, now)
        return True
    if count >= limit:
        return False
    _mem_buckets[key] = (count + 1, started)
    return True


def request_cancel(run_id: str) -> None:
    client = _client_or_none()
    if client is not None:
        try:
            client.set(f"cancel:{run_id}", "1", ex=CANCEL_TTL_SECONDS)
            return
        except Exception:  # noqa: BLE001
            pass
    _mem_cancels[run_id] = time.time() + CANCEL_TTL_SECONDS


def is_canceled(run_id: str) -> bool:
    client = _client_or_none()
    if client is not None:
        try:
            return client.exists(f"cancel:{run_id}") == 1
        except Exception:  # noqa: BLE001
            pass
    expire_at = _mem_cancels.get(run_id)
    if expire_at is None:
        return False
    if expire_at < time.time():
        _mem_cancels.pop(run_id, None)
        return False
    return True


def clear_cancel(run_id: str) -> None:
    client = _client_or_none()
    if client is not None:
        try:
            client.delete(f"cancel:{run_id}")
        except Exception:  # noqa: BLE001
            pass
    _mem_cancels.pop(run_id, None)


def get_json(key: str):
    client = _client_or_none()
    if client is None:
        return None
    try:
        raw = client.get(key)
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


def set_json(key: str, value, ttl: int = 60) -> None:
    client = _client_or_none()
    if client is None:
        return
    try:
        client.set(key, json.dumps(value, ensure_ascii=False), ex=max(1, int(ttl)))
    except Exception:  # noqa: BLE001
        pass
