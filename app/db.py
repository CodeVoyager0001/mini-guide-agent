import secrets

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

engine = create_engine(settings.mysql_dsn, pool_pre_ping=True, pool_recycle=3600)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def ensure_schema() -> None:
    """create_all 只建缺失的表；已存在表的新列在这里手工补齐（迷你迁移）。

    生产环境应换 Alembic；这里保留最小可讲版本：检查列存在性，缺了才 ALTER。
    """
    inspector = inspect(engine)
    if "agent_runs" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("agent_runs")}
    with engine.begin() as connection:
        if "plan_json" not in columns:
            connection.execute(text("ALTER TABLE agent_runs ADD COLUMN plan_json JSON NULL"))
        if "reply_blocks" not in columns:
            connection.execute(text("ALTER TABLE agent_runs ADD COLUMN reply_blocks JSON NULL"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"
