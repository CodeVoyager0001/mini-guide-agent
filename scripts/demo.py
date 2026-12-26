"""Start a local Python demonstration without reusing a configured business DB."""

import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8910)
    parser.add_argument("--dataset", type=Path, help="Local ecommerce_agent_dataset folder")
    parser.add_argument("--init-only", action="store_true")
    args = parser.parse_args()
    folder = ROOT / "local-data" / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    catalog_file = folder / "catalog-path.txt"
    dataset = (
        args.dataset.resolve()
        if args.dataset
        else (
            Path(catalog_file.read_text(encoding="utf8"))
            if catalog_file.is_file()
            else ROOT / "local-data" / "ecommerce_agent_dataset"
        )
    )
    os.environ.update(
        MINI_IGNORE_DOTENV="1",
        MYSQL_DSN="sqlite:///" + (folder / "shop.sqlite").as_posix(),
        UPLOAD_DIR=str(folder / "uploads"),
        REDIS_URL="offline://",
        SEED_ON_START="true",
        DATASET_DIR=str(dataset),
        MILVUS_URL="",
        NACOS_URL="",
        MINIO_ENDPOINT="",
        DASHSCOPE_API_KEY="",
        AI_API_KEY="",
        ALT_AI_API_KEY="",
        EMBED_URL="",
        IMAGE_EMBED_URL="",
        RERANK_URL="",
        XUNFEI_APP_ID="",
        TTS_PROVIDER="disabled",
        INGEST_HOSTS="",
    )
    import uvicorn
    from app.main import app, Base, engine, SessionLocal, ensure_schema, seed, OPS_DIR
    from scripts.import_catalog import run

    Base.metadata.create_all(engine)
    ensure_schema()
    with SessionLocal() as db:
        seed(db)
        if args.dataset:
            print(run(db, dataset), flush=True)
            catalog_file.write_text(str(dataset), encoding="utf8")
    if args.init_only:
        engine.dispose()
        return
    print(f"用户端 http://127.0.0.1:{args.port}/app/", flush=True)
    if (OPS_DIR / "index.html").exists():
        print(f"运营端 http://127.0.0.1:{args.port}/ops/", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
