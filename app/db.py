import secrets

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

engine = create_engine(settings.mysql_dsn, pool_pre_ping=True, pool_recycle=3600)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def ensure_schema() -> None:
    """仅为已存在的 v1 表补列，保留已有数据。新表由 create_all 创建。"""
    from sqlalchemy.schema import CreateColumn

    with engine.begin() as conn:
        schema = inspect(conn)
        for table in Base.metadata.sorted_tables:
            if not schema.has_table(table.name):
                continue
            columns = {item["name"] for item in schema.get_columns(table.name)}
            for col in table.columns:
                if col.name in columns:
                    continue
                if not col.nullable and col.server_default is None:
                    raise RuntimeError(f"需要手工迁移 {table.name}.{col.name}")
                ddl = str(CreateColumn(col).compile(dialect=conn.dialect))
                conn.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {ddl}")
        if conn.dialect.name == "sqlite" and any(
            x["column_names"] == ["account_id", "product_id"]
            for x in schema.get_unique_constraints("cart_items")
        ):
            # SQLite cannot drop a UNIQUE table constraint using ALTER TABLE.
            from sqlalchemy.schema import CreateTable

            cart = Base.metadata.tables["cart_items"]
            ddl = str(CreateTable(cart).compile(dialect=conn.dialect))
            conn.exec_driver_sql(
                ddl.replace("CREATE TABLE cart_items", "CREATE TABLE cart_items_sku_upgrade", 1)
            )
            names = ", ".join(c.name for c in cart.columns)
            conn.exec_driver_sql(
                f"INSERT INTO cart_items_sku_upgrade ({names}) SELECT {names} FROM cart_items"
            )
            conn.exec_driver_sql("DROP TABLE cart_items")
            conn.exec_driver_sql("ALTER TABLE cart_items_sku_upgrade RENAME TO cart_items")
            for index in cart.indexes:
                index.create(conn)
        if conn.dialect.name == "mysql":
            indexes = {i["name"] for i in schema.get_indexes("cart_items")}
            if "uq_cart_account_product" in indexes:
                if "uq_cart_sku" not in indexes:
                    conn.exec_driver_sql(
                        "CREATE UNIQUE INDEX uq_cart_sku ON cart_items(account_id,product_id,sku_id)"
                    )
                conn.exec_driver_sql("ALTER TABLE cart_items DROP INDEX uq_cart_account_product")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"
