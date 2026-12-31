"""Admin-only diagnostics and offline evaluation endpoints."""

import json
import math
import os
import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage
from ..agent import planner, tools
from ..auth import require_roles
from ..catalog import page as paginate
from ..commerce import check
from ..config import ROOT
from ..db import get_db
from ..models import AgentRun, AgentTraceEvent, Message, StoredFile
from ..rag import retriever, vector
from .agent_routes import run_view, trace_view

router = APIRouter(
    prefix="/api/v1", tags=["observability"], dependencies=[Depends(require_roles("admin"))]
)
DB = Annotated[Session, Depends(get_db)]
EVAL = ROOT / "eval"


@router.get("/admin/agent/runs")
def runs(db: DB, page: int = 1, page_size: int = 30, account_id: str = "", session_id: str = ""):
    stmt = select(AgentRun).order_by(AgentRun.created_at.desc())
    if account_id:
        stmt = stmt.filter_by(account_id=account_id)
    if session_id:
        stmt = stmt.filter_by(session_id=session_id)
    rows = paginate(db.scalars(stmt).all(), page, page_size)
    rows["items"] = [run_view(r) for r in rows["items"]]
    return rows


@router.get("/admin/agent/runs/{rid}/trace")
def trace(rid: str, db: DB):
    run = db.get(AgentRun, rid)
    check(run, "运行不存在", "not_found", 404)
    return trace_view(db, run)


@router.get("/admin/agent/runs/{rid}/observations/{seq}")
def observation(rid: str, seq: int, db: DB):
    row = db.scalar(
        select(AgentTraceEvent).filter_by(
            run_id=rid, seq=seq, event_type="raw_observation"
        )
    )
    check(row and db.get(AgentRun, rid), "原始工具资料不存在", "not_found", 404)
    return {
        "run_id": rid,
        "seq": seq,
        "tool": row.payload["tool"],
        "data": row.payload["data"],
    }


@router.get("/admin/agent/runs/{rid}/sources/{mid}")
def source(rid: str, mid: str, db: DB):
    run = db.get(AgentRun, rid)
    check(
        run
        and any(
            item["message_id"] == mid
            for item in (run.plan_json or {}).get("background", {}).values()
        ),
        "摘要来源不存在",
        "not_found",
        404,
    )
    message = db.scalar(
        select(Message).filter_by(
            id=mid, session_id=run.session_id, account_id=run.account_id, role="user"
        )
    )
    check(message, "原消息不存在", "not_found", 404)
    return {"message_id": mid, "turn_no": message.turn_no, "content": message.content}


@router.get("/admin/agent/model-usage")
def model_usage(db: DB, limit: int = 500):
    """Bounded per-stage metrics. Missing usage or streaming is not zero."""
    events = db.scalars(select(AgentTraceEvent)
        .where(AgentTraceEvent.event_type=="token_usage")
        .order_by(AgentTraceEvent.id.desc()).limit(max(1,min(limit,5000))))
    groups = {}
    for event in events:
        groups.setdefault((event.stage,event.payload.get("model")),[]).append(event.payload)
    output=[]
    for (stage,model),rows in groups.items():
        result={"stage":stage,"model":model,"calls":len(rows)}
        for key in ("ttft_ms","duration_ms","prompt_tokens","completion_tokens","cached_tokens"):
            values=sorted(row[key] for row in rows if isinstance(row.get(key),(int,float)))
            result[key+"_samples"]=len(values)
            if key.endswith("_ms"):
                for percentile in (50,95):
                    result[f"p{percentile}_{key}"]=values[math.ceil(len(values)*percentile/100)-1] if values else None
            else:
                result[key]=sum(values) if values else None
        output.append(result)
    return {"items":output}


@router.get("/admin/vector/status")
def vector_status():
    info = vector.status()
    info["ready"] = info["enabled"] and all(
        c["load_state"] not in ("unavailable", "disabled", "LoadStateNotLoad")
        for c in info["collections"]
    )
    return {**info, "updated_at": datetime.now(timezone.utc).isoformat()}


def modified(p):
    return datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat()


def reports():
    folder = EVAL / "reports"
    files = [*folder.glob("*.json"), *folder.glob("*/*.json")]
    for p in sorted(files, key=modified, reverse=True):
        if not p.resolve().is_relative_to(folder.resolve()):
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            for row in raw.get("reports", [raw]):
                kind = str(row.get("suite", row.get("type", p.stem)))
                ident = f"{p.stem}/{kind}" if p.parent == folder else f"{p.parent.name}/{p.name}"
                total = int(row.get("total", 0))
                hits = int(row.get("passed", row.get("hits", row.get("hit", 0))))
                summary = dict(
                    id=ident,
                    type=kind,
                    dataset=row.get("dataset", kind.removesuffix("_recall") + "_cases"),
                    path=p.relative_to(ROOT).as_posix(),
                    generated_at=modified(p),
                    total=total,
                    evaluated=row.get("evaluated", total),
                    hits=hits,
                    pass_rate=row.get("pass_rate", hits / max(total, 1)),
                )
                yield summary, row
        except (OSError, ValueError, TypeError, AttributeError):
            continue


@router.get("/admin/evals")
def dashboard():
    items = [row for row, _ in reports()]
    suites = []
    datasets = []
    for p in sorted((EVAL / "data").glob("*.jsonl")):
        kind = p.stem.removesuffix("_cases")
        latest = next((r["id"] for r in items if r["type"].removesuffix("_recall") == kind), "")
        suites.append(
            dict(
                id=kind,
                name=kind,
                scope="tool",
                dataset_id=p.stem,
                latest_report_id=latest,
                command="python eval/run_evals.py",
            )
        )
        datasets.append(
            dict(
                id=p.stem,
                type=kind,
                name=p.stem,
                path=p.relative_to(ROOT).as_posix(),
                case_count=sum(bool(x.strip()) for x in p.read_bytes().splitlines()),
                updated_at=modified(p),
            )
        )
    return {"tools": suites, "datasets": datasets, "reports": items}


@router.get("/admin/evals/reports/{run_id}/{report_name}")
def report_detail(run_id: str, report_name: str):
    for summary, raw in reports():
        if summary["id"] == run_id + "/" + report_name:
            return dict(
                id=summary["id"],
                path=summary["path"],
                summary=summary,
                raw=raw,
                results=raw.get("details", raw.get("results", [])),
            )
    check(False, "报告不存在", "not_found", 404)


class Query(BaseModel):
    query: str = Field("", max_length=4096)
    keyword: str = Field("", max_length=4096)
    top_k: int = Field(5, ge=1, le=50)
    limit: int = Field(10, ge=1, le=50)
    budget: float | None = None
    negative: list[str] = []
    brands: list[str] = []
    rerank: bool = True
    rerank_model_enabled: bool | None = None
    constraints: dict[str, list[str]] = Field(default_factory=dict)

    def text(self):
        q = (self.query or self.keyword).strip()
        check(q, "请输入查询内容")
        return q


@router.post("/eval/intent")
def classify(payload: Query):
    q = payload.text()
    plan = planner.decide(q)
    route, intent = planner.classify_route(plan, q, os.getenv("EVAL_INTENT_SCHEMA") == "legacy")
    return dict(
        query=q,
        route=route,
        intent=intent,
        level=plan.intent,
        secondary_level=planner.subintent(plan, q),
        source=plan.source,
    )


@router.post("/eval/rag")
def recall(payload: Query, db: DB):
    q = payload.text()
    items = retriever.search(db, q, payload.top_k)
    return {"query": q, "keyword": q, "items": items, "total": len(items), "top_k": payload.top_k}


@router.post("/eval/products")
def product_search(payload: Query, db: DB):
    q = payload.text()
    start = time.perf_counter()
    constraints = payload.constraints
    rerank = payload.rerank if payload.rerank_model_enabled is None else payload.rerank_model_enabled
    data = tools.search_products(
        db,
        query=q,
        limit=payload.limit,
        negative=payload.negative + constraints.get("negative", []),
        brands=payload.brands or constraints.get("brands"),
        category_terms=constraints.get("categories"),
        budget=payload.budget if payload.budget is not None else planner.extract_budget(q),
        keywords=planner.extract_keywords(q) + constraints.get("terms", []),
        category_name=planner.pick_category(q),
        rerank=rerank,
    ).data
    return {
        **data,
        "query": q,
        "duration_ms": round((time.perf_counter() - start) * 1000),
        "product_ids": [p["product_id"] for p in data["items"]],
    }


class ImageIn(BaseModel):
    file_id: str = ""
    object_key: str = ""
    image_url: str = ""
    top_k: int = Field(5, ge=1, le=50)


@router.post("/eval/image-search")
def image_search(payload: ImageIn, db: DB):
    fid = payload.file_id
    if not fid and "/files/" in payload.image_url:
        fid = payload.image_url.split("/files/")[-1]
    if fid:
        f = db.get(StoredFile, fid)
        check(f, "图片不存在", "not_found", 404)
        path = f.path
    else:
        try:
            path = storage.dataset_asset(payload.object_key or payload.image_url)
        except ValueError:
            check(False, "缺少有效图片")
    res = tools.search_by_image(db, file_path=path, top_k=payload.top_k)
    check(res.ok, "无法解码图片")
    return {
        **res.data,
        "top_k": payload.top_k,
        "relevance_status": "matched" if res.data["items"] else "no_match",
        "product_ids": [p["product_id"] for p in res.data["items"]],
    }
