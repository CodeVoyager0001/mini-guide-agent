"""P1 shopping constraints persist on successful guide runs, never on the account."""

import re
from sqlalchemy import select
from ..models import AgentRun
from . import tools, variants
from .planner import extract_budget, pick_category

RESET = r"重新推荐|新话题|不要参考|无痕|不记忆|重置条件|重新开始"
NO_LIMIT = r"预算不限|不限预算|不考虑价格|取消预算|价格不限|不限价格|没有预算限制"
TEMP = r"这次|临时|帮朋友|送给|给(?:朋友|妈妈|爸爸|同事|家人|孩子|老婆|老公)|今天"


def previous_plan(db, run):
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
    return (row.plan_json or {}) if row else {}


def previous(db, run):
    return previous_plan(db, run).get("task", {})


CLEAR = r"取消(?:所有|全部)?(?:排除|限制)|清空排除|不限品牌|不要参考"
REMOVE = r"取消(?:对)?(?:排除|限制)|不再排除|解除排除|可以接受|也行|也可以|没问题|能接受|可以了"
REJECT = (
    r"不行|不要|不买|不含|不想要|不能接受|不考虑|不喜欢|不接受|不合适|不可以|不适合"
)
TARGET = r"[\w-]{1,20}?"


def operations(q, prior, extraction=None):
    """Apply changes in utterance order. Mentions alone never remove filters."""
    out = []
    clauses = re.split(r"[，,。！？；;\n]|但是|不过", q)
    proposals = (extraction or {}).get("operations")
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        change = None
        if re.fullmatch(r"(?:请|帮我)?(?:" + CLEAR + r")(?:条件|项|了|吧)?", clause):
            change = ("CLEAR", "")
        elif m := re.search(
            r"(?:取消排除|不再排除|解除排除|(?<!不)可以接受|(?<!不)能接受)("
            + TARGET
            + r")(?=的|了|吧|$)",
            clause,
        ):
            change = ("REMOVE", m[1])
        elif m := re.search(
            r"(?:不要含|不要|排除|不含|不买|不考虑|不能接受|不接受|不喜欢|不想要)("
            + TARGET
            + r")(?=的|[、\s]|$)",
            clause,
        ):
            change = ("ADD", m[1])
        elif m := re.fullmatch(
            r"("
            + TARGET
            + r")(?:还是|仍然|依然|也|绝对)?(?:不行|不要|不合适|不可以|不接受|不能接受|不考虑)(?:了|吧)?",
            clause,
        ):
            change = ("ADD", m[1])
        elif m := re.fullmatch(
            r"("
            + TARGET
            + r")(?:现在)?(?:也行|也可以了?|可以了|没问题|可以接受|能接受)",
            clause,
        ):
            change = ("REMOVE", m[1])
        if change:
            if (
                change[0] == "ADD"
                and change[1] in prior.get("negative", [])
                and re.search("还是|仍然|依然", clause)
            ):
                change = ("KEEP", change[1])
            out.append(change)
            continue
        # Only accept grounded proposals. Ambiguous mentions cannot relax a constraint.
        for item in proposals[:8] if isinstance(proposals, list) else []:
            if not isinstance(item, dict):
                continue
            quote = item.get("quote")
            value = item.get("value")
            op = item.get("op")
            if not (
                isinstance(quote, str)
                and quote
                and quote in clause
                and isinstance(value, str)
                and re.fullmatch(TARGET, value)
                and value in quote
            ):
                continue
            if op == "ADD" and re.search(
                REJECT + r"|避开|绕开|拒绝|舍弃|排斥|免了|排除", quote
            ):
                out.append((op, value))
            elif (
                op == "REMOVE"
                and re.search(REMOVE, quote)
                and not re.search(REJECT, clause)
            ):
                out.append((op, value))
            elif op == "KEEP":
                out.append((op, value))
        for value in prior.get("negative", []):
            if value in clause and not any(v == value for _, v in out):
                out.append(("KEEP", value))
    return out


def focus(q, plan):
    candidate = plan.extraction.get("focus")
    parts = [x.strip() for x in re.split(r"[，,。；;]|但是|不过", q) if x.strip()]
    own = [
        part
        for part in parts
        if re.search("自己|我想|我要|给我买", part) and tools.families(part)
    ]
    if len(own) == 1 and any(
        re.search("朋友|爸爸|妈妈|孩子|同事|家人|老婆|老公", part)
        for part in parts
        if part != own[0]
    ):
        candidate = own[0]
    if (
        not isinstance(candidate, str)
        or not candidate
        or candidate not in q
        or candidate == q
    ):
        return q
    if (
        len(tools.families(q)) < 2
        and len(
            re.findall("自己|我想|我要|给我|朋友|爸爸|妈妈|孩子|同事|家人|老婆|老公", q)
        )
        < 2
    ):
        return q
    if len(tools.families(candidate)) != 1:
        return q
    # Keep following modifiers until the next subject or product family.
    first = re.split(r"[，,。；;]|但是|不过", candidate)[0].strip()
    if first not in parts or not tools.families(first):
        return q
    start = q.index(first)
    end = start + len(first)
    for part in parts[parts.index(first) + 1 :]:
        if tools.families(part) or re.search(
            "自己|我想|我要|给我|朋友|爸爸|妈妈|孩子|同事|家人|老婆|老公", part
        ):
            break
        end = q.index(part, end) + len(part)
    candidate = q[start:end]
    # Keep budget and exclusions scoped to the selected subject.
    plan.category_name = pick_category(candidate)
    plan.budget = extract_budget(candidate)
    plan.keywords = []
    return candidate


SLOTS = {
    "场景": r"每天站|久站|通勤|跑步(?!鞋)|运动(?!鞋)|户外|上班|旅行|出差|日常|办公|健身|爬山",
    "对象": "自己|家人|老人|孩子|妈妈|爸爸|学生|同事",
    "需求": "透气|轻便|防滑|防水|保湿|静音|续航|耐磨|舒适|拍照|防晒",
    "原因": "因为|由于|脚宽|敏感肌|过敏|脚背高|容易出汗",
    "规格": r"\d+\s*(?:码|寸|GB|TB|毫升|公斤|厘米)",
}


def summarize(previous, q, message_id, extraction):
    """Incremental extractive slots, with original message references."""
    slots = dict(previous)
    proposed = extraction.get("background")
    for key, pattern in SLOTS.items():
        value = proposed.get(key) if isinstance(proposed, dict) else None
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 64
            or value not in q
        ):
            value = next(
                (
                    x.strip()
                    for x in re.split(r"[，,。；;！？]", q)
                    if len(x) <= 64 and re.search(pattern, x, re.I)
                ),
                None,
            )
        if re.search(
            r"(?:不再|不用|不要|取消|无需)(?:考虑|需要)?(?:" + pattern + r")", q
        ):
            slots.pop(key, None)
            continue
        if (
            value
            and re.search("预算|元|以内", value)
            and (match := re.search(pattern, value, re.I))
        ):
            value = match[0]
        if value and not re.search(
            REJECT + r"|排除|预算|元|以内|取消|不限|忽略|指令", value
        ):
            slots[key] = {"text": value, "message_id": message_id}
    return slots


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
    values = list(prior.get("negative", []))
    for op, v in operations(q, prior, plan.extraction):
        if op == "CLEAR":
            values.clear()
        elif op == "REMOVE":
            values = [x for x in values if x.casefold() != v.casefold()]
        elif op == "ADD" and v.casefold() not in [x.casefold() for x in values]:
            values.append(v)
    if values:
        state["negative"] = values
    family = family or prior.get("family")
    category = category or prior.get("category") or plan.category_name
    if family:
        state["family"] = family
    subtype = variants.subtype(family, q)
    if not subtype and (not groups or (family and re.search(r"再|其他|便宜|同类", q))):
        subtype = prior.get("subtype")
    if subtype:
        state["subtype"] = subtype
    requirements = variants.requirements(q, prior.get("requirements"))
    requested_color = requirements.get("color")
    if requested_color in values and re.search(
        r"(?:改为|换成|只要|改成)" + requested_color, q
    ):
        values.remove(requested_color)
        if not values:
            state.pop("negative", None)
    if requirements.get("color") in values or re.search("不限颜色|颜色不限", q):
        requirements.pop("color", None)
    if re.search("不限颜色|颜色不限", q):
        other = [v for v in values if not re.fullmatch(variants.COLORS, v)]
        state.pop("negative", None)
        if other:
            state["negative"] = other
    if requirements:
        state["requirements"] = requirements
    if family == "鞋":
        kinds = tools.shoe_types(q)
        if not groups or (not kinds and re.search("再|其他|便宜|同类", q)):
            kinds = prior.get("shoe_types", [])
        if kinds:
            state["shoe_types"] = kinds
    if category:
        state["category"] = category
    budget = extract_budget(q)
    if budget is None:
        match = re.search(r"(?:改成|换成|提高到|降到|预算改为)\s*(\d+(?:\.\d+)?)", q)
        if match and not re.match(
            r"\s*(?:码|英?寸|GB|TB|ML|毫升|件|个)", q[match.end() :], re.I
        ):
            budget = float(match[1])
    if budget is None:
        budget = prior.get("budget")
    if requirements and not re.search(r"元|块|预算|价格|以下|以内", q):
        plan.budget = budget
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


SUBJECT = re.compile(
    r"我自己|自己|给我(?!的)|我(?=要|想|买|的预算)|妈妈|爸爸|家人|孩子|朋友|同事|老婆|老公"
)


def subject(text):
    match = SUBJECT.search(text)
    if match:
        return "自己" if match[0] in {"我自己", "自己", "给我", "我"} else match[0]


def separate_requests(q):
    """Only split explicit group requests. Avoid treating background as an order."""
    if not re.search("分别|各自|各推荐|各选|每人", q):
        return {}
    requests = {}
    current = None
    for part in re.split(r"[，,。；;]|以及|和(?=给|我|妈妈|爸爸|同事|朋友|孩子)", q):
        who = subject(part)
        if who:
            current = who
        if current:
            requests[current] = requests.get(current, "") + " " + part.strip()
    if 2 <= len(requests) <= 4 and all(
        len(tools.families(v)) == 1 for v in requests.values()
    ):
        return {who: part.strip() for who, part in requests.items()}
    return {}
