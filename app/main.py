import hashlib
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import catalog, configcenter, prompts, redis_state
from .config import settings
from .db import Base, SessionLocal, engine, ensure_schema
from .routers import (
    admin_routes,
    agent_routes,
    auth_routes,
    cart_routes,
    file_routes,
    memory_routes,
    observability,
    operations,
    product_routes,
    speech_routes,
)
from .seed import seed

ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "static"

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("mini_agent")


class RateLimiter:
    """限流入口：状态在 redis_state（跨实例共享）；Redis 不可用时自动降级内存。"""

    def allow(self, key: str, limit: int) -> bool:
        return redis_state.allow_rate(key, limit)


rate_limiter = RateLimiter()


def error_response(
    status: int, code: str, message: str, request_id: str
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": request_id},
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    ensure_schema()
    configcenter.load()
    prompts.load()
    with SessionLocal() as db:
        catalog.ensure_legacy_catalog(db)
        if settings.seed_on_start:
            seed(db)
    import threading

    from .memory_worker import worker

    stop = threading.Event()
    task = threading.Thread(target=worker, args=(stop,), daemon=True)
    task.start()
    try:
        yield
    finally:
        stop.set()
        task.join(timeout=2)


app = FastAPI(title="Mini Agent Shop", lifespan=lifespan)


@app.middleware("http")
async def request_pipeline(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or secrets.token_hex(12)
    request.state.request_id = request_id

    if request.method in {"POST", "PUT", "PATCH"}:
        length = request.headers.get("Content-Length")
        if length and length.isdigit() and int(length) > settings.body_limit_bytes:
            return error_response(
                413, "payload_too_large", "请求体超过大小限制", request_id
            )

    path = request.url.path
    if (
        request.method != "OPTIONS"
        and path != "/api/v1/health"
        and not path.startswith("/api/v1/eval/")
    ):
        key = request.headers.get("Authorization") or (
            request.client.host if request.client else "unknown"
        )
        limit = configcenter.get_int(
            "rate.limit_per_minute", settings.rate_limit_per_minute
        )
        # Static catalogue thumbnails should not exhaust the chat/login quota.
        if request.method in {"GET","HEAD"} and path.startswith("/api/v1/assets/ecommerce_agent_dataset/"):
            key = "catalog-images:" + (request.client.host if request.client else "unknown")
            limit = configcenter.get_int("rate.catalog_images_per_minute", 600)
        if not rate_limiter.allow(hashlib.sha256(key.encode()).hexdigest(), limit):
            return error_response(
                429, "rate_limited", "请求过于频繁，请稍后再试", request_id
            )

    started = time.perf_counter()
    response = await call_next(request)
    duration_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        json.dumps(
            {
                "event": "http_request",
                "request_id": request_id,
                "method": request.method,
                "path": path,
                "status": response.status_code,
                "duration_ms": duration_ms,
                "client_ip": request.client.host if request.client else "",
            }
        )
    )
    response.headers["X-Request-ID"] = request_id
    return response


# CORS 最后添加 → 位于最外层，401/429 等错误响应也带跨域头
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    detail = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        code, message = detail.get("code", "error"), detail.get("message", "")
    else:
        code, message = "http_error", str(detail)
    return error_response(
        exc.status_code, code, message, getattr(request.state, "request_id", "")
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return error_response(
        400, "bad_request", "请求参数不合法", getattr(request.state, "request_id", "")
    )


app.include_router(auth_routes.router)
app.include_router(auth_routes.profile)
app.include_router(product_routes.router)
app.include_router(cart_routes.router)

app.include_router(memory_routes.router)
app.include_router(agent_routes.router)
app.include_router(admin_routes.router)
app.include_router(operations.router)
app.include_router(observability.router)
app.include_router(file_routes.router)
app.include_router(speech_routes.router)


# Web 用户端（静态单页聊天 UI）：http://127.0.0.1:8900/app/
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/app", StaticFiles(directory=str(STATIC_DIR), html=True), name="app-ui")

OPS_DIR = ROOT / ".clients" / "frontend" / "dist"
if (OPS_DIR / "index.html").exists():
    app.mount(
        "/ops", StaticFiles(directory=str(OPS_DIR), html=True), name="operations-ui"
    )


@app.get("/")
def index():
    return RedirectResponse("/app/")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=settings.api_port)
