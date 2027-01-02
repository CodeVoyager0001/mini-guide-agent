"""Evaluate bounded search repairs. Never learn executable text or rewrite prompts."""

import re
from sqlalchemy import select
from ..models import AgentTraceEvent, AgentRun


def history(db, run, scope):
    # Keep adaptation local to the account, conversation, family and planner.
    stmt = (
        select(AgentTraceEvent.payload)
        .join(AgentRun, AgentRun.id == AgentTraceEvent.run_id)
        .where(
            AgentRun.session_id == run.session_id,
            AgentRun.account_id == run.account_id,
            AgentRun.status == "succeeded",
            AgentRun.turn_no < run.turn_no,
            AgentTraceEvent.stage == "reflection",
            AgentTraceEvent.event_type == "evaluation",
        )
        .order_by(AgentRun.turn_no.desc())
        .limit(12)
    )
    return [r for r in db.scalars(stmt) if r.get("scope") == scope][:4]


def strategy(recent):
    # Require two measured wins. Probe the original strategy again after two
    # guarded turns. Loss of evidence immediately returns to baseline.
    if not recent or recent[0].get("decision") in ("rollback", "baseline"):
        return "baseline"
    if recent[0].get("strategy") == "guarded":
        if len(recent) > 1 and recent[1].get("strategy") == "guarded":
            return "probe"
        return "guarded"
    if len(recent) >= 2 and all(r.get("decision") == "recovered" for r in recent[:2]):
        return "guarded"
    return "baseline"


def eligible(items, task):
    ids = task.get("product_ids")
    cap = task.get("budget")
    return [
        x
        for x in items
        if x.get("product_id")
        and (not ids or x["product_id"] in ids)
        and x.get("stock", 0) > 0
        and (cap is None or x["price"] <= cap)
    ]


def evaluate(trace, scope, mode, reason, before, after, changed):
    if mode == "guarded":
        decision = "keep" if after else "rollback"
    else:
        decision = (
            "recovered"
            if changed
            and reason in ("overconstrained", "missing_topic")
            and not before
            and after
            else "baseline"
        )
    trace.write(
        "reflection",
        "evaluation",
        scope=scope,
        strategy=mode,
        reason=reason or "ok",
        before=before,
        after=after,
        decision=decision,
        candidate_changed=changed,
    )


TOPICS = (
    ("保修", "质保"),
    ("退货", "退换", "换货"),
    ("发票", "开票"),
    ("尺码", "鞋码", "脚型"),
)


def knowledge(db, trace, q, search):
    """Probe a fixed synonym expansion on a miss. Never trust model-written policies."""
    topics = next((group for group in TOPICS if any(term in q for term in group)), ())
    if not topics or re.search("无痕|不记忆|不要参考|这次|临时|给朋友", q):
        return search(q)
    expanded = " ".join([q, *[term for term in topics if term not in q]])
    if expanded == q:
        return search(q)
    scope = ["knowledge", topics[0], trace.task.get("family")]
    mode = strategy(history(db, trace.run, scope))
    guarded = mode == "guarded"
    first = search(expanded if guarded else q)

    def relevant(rows):
        return [
            row
            for row in rows
            if any(t in row.get("title", "") + row.get("text", "") for t in topics)
        ]

    matches = relevant(first)
    if "search_knowledge" in trace.failures:
        evaluate(trace, scope, mode, "tool_error", 0, 0, False)
        return []
    if matches:
        evaluate(trace, scope, mode, "ok", len(matches), len(matches), False)
        return first
    # A guarded query must roll back if the expansion is no longer useful.
    second = search(q if guarded else expanded)
    valid = relevant(second)
    if "search_knowledge" in trace.failures and first:
        trace.failures.discard("search_knowledge")
    if guarded:
        evaluate(trace, scope, mode, "probe_failed", 0, 0, True)
        return second
    evaluate(trace, scope, mode, "missing_topic", 0, len(valid), True)
    return valid or first
