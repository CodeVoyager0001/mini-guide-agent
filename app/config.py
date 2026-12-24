import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    mysql_dsn: str = field(default_factory=lambda: os.getenv(
        "MYSQL_DSN",
        "mysql+pymysql://root:root@127.0.0.1:3306/mini_shop?charset=utf8mb4",
    ))
    api_port: int = field(default_factory=lambda: int(os.getenv("API_PORT", "8900")))
    rate_limit_per_minute: int = field(default_factory=lambda: int(os.getenv("RATE_LIMIT_PER_MINUTE", "120")))
    body_limit_bytes: int = field(default_factory=lambda: int(os.getenv("BODY_LIMIT_BYTES", str(12 * 1024 * 1024))))
    seed_on_start: bool = field(default_factory=lambda: os.getenv("SEED_ON_START", "true").lower() == "true")
    # —— LLM（DashScope/OpenAI 兼容）—— 无 Key 时自动降级为规则实现
    ai_api_key: str = field(default_factory=lambda: os.getenv("DASHSCOPE_API_KEY", os.getenv("AI_API_KEY", "")))
    ai_base_url: str = field(default_factory=lambda: os.getenv(
        "AI_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1",
    ).rstrip("/"))
    ai_small_model: str = field(default_factory=lambda: os.getenv("AI_SMALL_MODEL", "qwen3.5-flash"))
    ai_large_model: str = field(default_factory=lambda: os.getenv("AI_LARGE_MODEL", "qwen3.6-plus"))
    ai_timeout_seconds: float = field(default_factory=lambda: float(os.getenv("AI_TIMEOUT_SECONDS", "20")))
    # —— RAG ——
    rag_top_k: int = field(default_factory=lambda: int(os.getenv("RAG_TOP_K", "3")))


settings = Settings()
