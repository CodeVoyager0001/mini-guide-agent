"""Run a local checkout's JS evaluators against a disposable instance."""

import argparse
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SUITES = [
    ("memory_retrieval_eval", "memory_retrieval_cases"),
    ("agent_e2e", "agent_e2e_20_scenarios"),
    ("agent_e2e", "agent_no_inventory_cases"),
    ("image_search_eval", "image_search_cases"),
    ("intent_eval", "non_guide_intent_cases"),
    ("intent_eval", "intent_cases"),
    ("product_search_eval", "rag_recall_cases"),
    ("rag_recall_eval", "rag_recall_cases"),
]


def evaluate(source, tmp, url):
    keys = "WINDIR SYSTEMROOT TEMP TMP PATH PATHEXT SYSTEMDRIVE USERPROFILE LOCALAPPDATA APPDATA COMSPEC".split()
    env = {k: v for k, v in os.environ.items() if k.upper() in keys}
    env.update(
        API_BASE_URL=url,
        EVAL_REPORT_DIR=str(tmp),
        EVAL_USERNAME="demo",
        EVAL_PASSWORD="demo123456",
        RAG_EVAL_DELAY_MS="0",
        MEMORY_EVAL_DELAY_MS="0",
        PRODUCT_SEARCH_EVAL_DELAY_MS="0",
        PRODUCT_SEARCH_EVAL_VARIANTS="rule",
    )
    failures = []
    for script, dataset in SUITES:
        # Two upstream intent suites use different label vocabularies.
        os.environ["EVAL_INTENT_SCHEMA"] = "legacy" if dataset == "intent_cases" else "v3"
        result = subprocess.run(
            ["node", "quality/evals/run_" + script + ".mjs", "quality/data/eval/" + dataset + ".jsonl"],
            cwd=source,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=180,
        )
        if not result.stdout.strip():
            raise RuntimeError(result.stderr[:500])
        report_path = Path(result.stdout.strip().splitlines()[-1]).resolve()
        if not report_path.is_relative_to(tmp.resolve()):
            raise ValueError("报告路径超出临时目录")
        data = json.loads(report_path.read_text(encoding="utf-8"))
        if script == "product_search_eval":
            data = data["variants"][0]
        print(
            script,
            dataset,
            os.environ["EVAL_INTENT_SCHEMA"],
            data.get("hits", data.get("correct")),
            "/",
            data["total"],
            flush=True,
        )
        if result.returncode:
            failures.append(dataset)
            print(
                "Failed IDs:",
                [
                    r["id"]
                    for r in data["results"]
                    if not r.get("correct", r.get("evaluation", {}).get("passed", False))
                ][:15],
            )
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("../project01"))
    source = parser.parse_args().source.resolve()
    with tempfile.TemporaryDirectory() as name, socket.socket() as sock:
        tmp = Path(name)
        folder = source / "quality/data/ecommerce_agent_dataset"
        os.environ.update(
            MINI_IGNORE_DOTENV="1",
            MYSQL_DSN="sqlite:///" + str(tmp / "native.db"),
            REDIS_URL="offline://",
            UPLOAD_DIR=name,
            DATASET_DIR=str(folder),
            SEED_ON_START="true",
            MILVUS_URL="",
            MINIO_ENDPOINT="",
            NACOS_URL="",
            DASHSCOPE_API_KEY="",
            AI_API_KEY="",
            ALT_AI_API_KEY="",
            EMBED_URL="",
            RERANK_URL="",
            IMAGE_EMBED_URL="",
        )
        from sqlalchemy import delete

        from app.main import SessionLocal, app, configcenter, engine
        from app.models import KnowledgeChunk, KnowledgeDoc, Product
        from scripts.import_catalog import run

        if engine.url.database != str(tmp / "native.db"):
            raise RuntimeError("未连接临时库")
        logging.disable(logging.INFO)
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        worker.start()
        try:
            for _ in range(300):
                if server.started or not worker.is_alive():
                    break
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("临时服务启动失败")
            configcenter.set_value("rate.limit_per_minute", 5000)
            with SessionLocal() as session:
                session.execute(delete(Product).where(Product.id != "p_mouse_001"))
                session.execute(delete(KnowledgeChunk))
                session.execute(delete(KnowledgeDoc))
                print(run(session, folder), flush=True)
            return evaluate(source, tmp, "http://127.0.0.1:" + str(sock.getsockname()[1]) + "/api/v1")
        finally:
            server.should_exit = True
            worker.join()
            engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
