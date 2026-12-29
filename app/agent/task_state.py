"""P1 shopping constraints persist on successful guide runs, never on the account."""

import re
from sqlalchemy import select
from ..models import AgentRun
from . import tools
from .planner import extract_budget, pick_category

RESET = r"重新推荐|新话题|不要参考|无痕|不记忆|重置条件|重新开始"
NO_LIMIT = r"预算不限|不限预算|不考虑价格|取消预算|价格不限|不限价格|没有预算限制"
TEMP = r"这次|临时|帮朋友|送给|给朋友|今天"


def previous(db, run):
    row = db.scalar(
        select(AgentRun)
        .where(
            AgentRun.session_id == run.session_id,
            AgentRun.account_id == run.account_id,
            AgentRun.turn_no < run.turn_no,
            AgentRun.status == "succeeded",
            AgentRun.intent.in_(("guide", "image_search")),
        )
        .order_by(AgentRun.turn_no.desc(), AgentRun.created_at.desc())
        .limit(1)
    )
    return (row.plan_json or {}).get("task", {}) if row else {}


def boundary(q, prior):
    groups = tools.families(q)
    category = pick_category(q)
    return bool(
        re.search(RESET + "|" + TEMP, q)
        or (groups and prior.get("family") not in (None, groups[0][0]))
        or (category and prior.get("category") not in (None, category))
    )


def resolve(q, prior, plan):
    groups = tools.families(q)
    family = groups[0][0] if groups else None
    category = pick_category(q)
    reset = boundary(q, prior)
    if reset:
        prior = {}
    state = {}
    negative = re.findall(
        r"(?:不要含|不要|排除|不含|不买)([\w-]{1,20}?)(?=的|[，、,。！？\s]|$)", q
    )
    if not re.search("取消排除|取消限制|不限品牌|不要参考", q):
        old = [v for v in prior.get("negative", []) if v not in q]
        values = list(dict.fromkeys(negative + old))[:8]
        if values:
            state["negative"] = values
    family = family or prior.get("family")
    category = category or prior.get("category") or plan.category_name
    if family:
        state["family"] = family
    if category:
        state["category"] = category
    budget = extract_budget(q)
    if budget is None:
        match = re.search(r"(?:改成|换成|提高到|降到|预算改为)\s*(\d+(?:\.\d+)?)", q)
        if match and not re.match(r"\s*(?:码|寸|GB|件|个)", q[match.end() :], re.I):
            budget = float(match[1])
    if budget is None:
        budget = prior.get("budget")
    if re.search(NO_LIMIT, q):
        state["unlimited"] = True
        budget = None
    elif budget is not None:
        state["budget"] = budget
    elif prior.get("unlimited"):
        state["unlimited"] = True
    plan.budget = (
        budget if budget is not None or state.get("unlimited") or reset else plan.budget
    )
    plan.category_name = category
    return state
