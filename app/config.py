import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_env_file() -> None:
    """读取项目根目录 .env（KEY=VALUE 每行一条），不覆盖已存在的环境变量。

    零依赖实现：只支持注释、空行、KEY=VALUE 和简单引号，够用即可。
    """
    path = ROOT / ".env"
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


if os.getenv("MINI_IGNORE_DOTENV") != "1":
    _load_env_file()


@dataclass(frozen=True)
class Settings:
    mysql_dsn: str = field(
        default_factory=lambda: os.getenv(
            "MYSQL_DSN",
            "mysql+pymysql://root:root@127.0.0.1:3306/mini_shop?charset=utf8mb4",
        )
    )
    api_port: int = field(default_factory=lambda: int(os.getenv("API_PORT", "8900")))
    rate_limit_per_minute: int = field(
        default_factory=lambda: int(os.getenv("RATE_LIMIT_PER_MINUTE", "120"))
    )
    body_limit_bytes: int = field(
        default_factory=lambda: int(os.getenv("BODY_LIMIT_BYTES", str(12 * 1024 * 1024)))
    )
    seed_on_start: bool = field(
        default_factory=lambda: os.getenv("SEED_ON_START", "true").lower() == "true"
    )
    redis_url: str = field(default_factory=lambda: os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"))
    # —— LLM（DashScope/OpenAI 兼容）—— 无 Key 时自动降级为规则实现
    ai_api_key: str = field(
        default_factory=lambda: os.getenv("DASHSCOPE_API_KEY") or os.getenv("AI_API_KEY", "")
    )
    ai_base_url: str = field(
        default_factory=lambda: os.getenv(
            "AI_BASE_URL",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        ).rstrip("/")
    )
    ai_small_model: str = field(default_factory=lambda: os.getenv("AI_SMALL_MODEL", "qwen-plus"))
    ai_large_model: str = field(default_factory=lambda: os.getenv("AI_LARGE_MODEL", "qwen3.6-plus"))
    ai_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("AI_TIMEOUT_SECONDS", "20"))
    )
    # —— RAG ——
    rag_top_k: int = field(default_factory=lambda: int(os.getenv("RAG_TOP_K", "3")))


settings = Settings()
