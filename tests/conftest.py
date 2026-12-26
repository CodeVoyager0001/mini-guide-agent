import os

# Set before application imports. Tests never read the developer's service credentials.
os.environ.update(
    MINI_IGNORE_DOTENV="1",
    MYSQL_DSN="sqlite://",
    RAG_TOP_K="3",
    RATE_LIMIT_PER_MINUTE="120",
    REDIS_URL="offline://",
    DASHSCOPE_API_KEY="",
    AI_API_KEY="",
    SEED_ON_START="true",
    MILVUS_URL="",
    NACOS_URL="",
    MINIO_ENDPOINT="",
    ALT_AI_API_KEY="",
    EMBED_URL="",
    RERANK_URL="",
    IMAGE_EMBED_URL="",
    XUNFEI_APP_ID="",
    XUNFEI_TTS_APP_ID="",
    TTS_PROVIDER="xunfei",
    INGEST_HOSTS="",
)
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401 确保模型注册进 metadata
from app.db import Base


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
