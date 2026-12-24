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


settings = Settings()
