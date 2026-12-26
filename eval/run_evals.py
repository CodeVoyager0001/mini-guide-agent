"""评测 harness：意图 / RAG 召回 / 工具策略三套离线评测。

设计原则（与参考项目 quality/evals 一致）：
- 评测直接调用线上同一套函数（decide / retriever.search / tool_policy.is_allowed），
  不做 HTTP 转发 —— 保证评测与线上行为同源，不漂移
- 数据集放 eval/data/*.jsonl，报告落 eval/reports/*.json

用法：
    .venv\\Scripts\\python.exe eval\\run_evals.py            # 三套全跑
    .venv\\Scripts\\python.exe eval\\run_evals.py --intent   # 只跑意图
"""

import argparse
import json
import sys
import os

# Explicit opt-in avoids spending tokens when running a local regression suite.
if __name__ == "__main__" and "--live" not in sys.argv:
    os.environ.update(
        DASHSCOPE_API_KEY="",
        AI_API_KEY="",
        ALT_AI_API_KEY="",
        RERANK_URL="",
        MILVUS_URL="",
        EMBED_URL="",
    )

from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent import llm  # noqa: E402
from app.agent.planner import decide  # noqa: E402
from app.agent.tool_policy import is_allowed  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.rag import retriever  # noqa: E402

DATA_DIR = ROOT / "eval" / "data"
REPORT_DIR = ROOT / "eval" / "reports"


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_intent() -> dict:
    cases = load_jsonl(DATA_DIR / "intent_cases.jsonl")
    details = []
    passed = 0
    for case in cases:
        plan = decide(case["query"])
        ok = plan.intent == case.get("intent")
        # 类目/预算只在导购意图下有语义；非导购意图模型附带这些字段不算错
        if ok and case.get("intent") == "guide":
            ok = plan.category_name == case.get("category_name") and plan.budget == case.get("budget")
        passed += int(ok)
        details.append(
            {
                "query": case["query"],
                "ok": ok,
                "expected": {k: case.get(k) for k in ("intent", "category_name", "budget")},
                "actual": {
                    "intent": plan.intent,
                    "category_name": plan.category_name,
                    "budget": plan.budget,
                    "source": plan.source,
                },
            }
        )
    return {
        "suite": "intent",
        "total": len(cases),
        "passed": passed,
        "pass_rate": round(passed / len(cases), 4) if cases else 0.0,
        "details": details,
    }


def run_rag() -> dict:
    cases = load_jsonl(DATA_DIR / "rag_cases.jsonl")
    details = []
    hit = 0
    with SessionLocal() as db:
        for case in cases:
            results = retriever.search(db, case["query"], settings.rag_top_k)
            titles = [item["title"] for item in results]
            ok = case["expected_title"] in titles
            hit += int(ok)
            details.append(
                {
                    "query": case["query"],
                    "ok": ok,
                    "expected_title": case["expected_title"],
                    "top_titles": titles,
                    "top_scores": [item["score"] for item in results],
                }
            )
    return {
        "suite": "rag_recall",
        "total": len(cases),
        "hit": hit,
        "hit_rate": round(hit / len(cases), 4) if cases else 0.0,
        "details": details,
    }


def run_tool_policy() -> dict:
    cases = load_jsonl(DATA_DIR / "tool_policy_cases.jsonl")
    details = []
    passed = 0
    for case in cases:
        actual = is_allowed(case["intent"], case["tool"])
        ok = actual == case["expected"]
        passed += int(ok)
        details.append(
            {
                "intent": case["intent"],
                "tool": case["tool"],
                "ok": ok,
                "expected": case["expected"],
                "actual": actual,
            }
        )
    return {
        "suite": "tool_policy",
        "total": len(cases),
        "passed": passed,
        "pass_rate": round(passed / len(cases), 4) if cases else 0.0,
        "details": details,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="允许使用已配置的外部模型和向量服务")
    parser.add_argument("--intent", action="store_true")
    parser.add_argument("--rag", action="store_true")
    parser.add_argument("--policy", action="store_true")
    args = parser.parse_args()
    run_all = not (args.intent or args.rag or args.policy)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    reports = []
    if run_all or args.intent:
        reports.append(run_intent())
    if run_all or args.rag:
        reports.append(run_rag())
    if run_all or args.policy:
        reports.append(run_tool_policy())

    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "llm_enabled": llm.enabled(),
        "planner_mode": "llm" if llm.enabled() else "rules",
        "reports": reports,
    }
    report_path = REPORT_DIR / f"eval_{stamp}.json"
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    for report in reports:
        if report["suite"] == "rag_recall":
            print(
                f"[{report['suite']}] hit {report['hit']}/{report['total']}  hit_rate={report['hit_rate']}"
            )
        else:
            print(
                f"[{report['suite']}] pass {report['passed']}/{report['total']}  pass_rate={report['pass_rate']}"
            )
        failures = [item for item in report["details"] if not item["ok"]]
        for item in failures[:5]:
            print("  FAIL:", json.dumps(item, ensure_ascii=False)[:200])
    print(f"planner_mode={summary['planner_mode']} report={report_path}")
    return int(any(not x["ok"] for r in reports for x in r["details"]))


if __name__ == "__main__":
    sys.exit(main())
