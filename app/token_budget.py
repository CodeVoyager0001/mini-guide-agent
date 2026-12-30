"""Layered prompt packing. No model downloads or remote tokenization."""

import json
import logging
import math
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock

RESERVE = 900
_ratios = {}
_lock = Lock()


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def estimate_tokens(text: str) -> int:
    cjk = sum("\u4e00" <= ch <= "\u9fff" for ch in text)
    return cjk + math.ceil((len(text) - cjk) / 4)


@lru_cache(maxsize=8)
def tokenizer(model):
    try:
        path = json.loads(os.getenv("MODEL_TOKENIZERS", "{}")).get(model)
        if path:
            from tokenizers import Tokenizer

            return Tokenizer.from_file(path)
    except Exception as exc:
        logging.getLogger(__name__).warning("Tokenizer fallback %s", type(exc).__name__)
    return None


def raw_count(model, messages, tools=None):
    # Include role envelopes and the nested JSON/tool payload, not just string contents.
    text = dump(
        {
            "messages": messages,
            **({"tools": tools, "tool_choice": "auto"} if tools else {}),
        }
    )
    enc = tokenizer(model)
    if enc:
        return len(enc.encode(text, add_special_tokens=False).ids)
    return estimate_tokens(text)


def factor(model, tools=None):
    with _lock:
        return _ratios.get((model, bool(tools)), 1.0)


def count(model, messages, tools=None):
    return math.ceil(raw_count(model, messages, tools) * factor(model, tools))


def calibrate(model, messages, tools, usage):
    actual = (usage or {}).get("prompt_tokens")
    if not isinstance(actual, int) or actual <= 0:
        return None
    raw = max(1, raw_count(model, messages, tools))
    key = (model, bool(tools))
    # A conservative floor prevents a run of short prompts from shrinking the safety margin.
    with _lock:
        old = _ratios.get(key, 1.0)
        ratio = max(1.0, min(4.0, actual / raw))
        _ratios[key] = round(max(ratio, old * 0.9 + ratio * 0.1), 4)
        return {
            "model": model,
            "raw_estimate": raw,
            "estimated": math.ceil(old * raw),
            "prompt_tokens": actual,
            "completion_tokens": usage.get("completion_tokens"),
            "next_factor": _ratios[key],
        }


def messages(system, user):
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


@dataclass
class BudgetResult:
    history: list
    evidence: list
    preferences: list
    task: dict
    estimated_tokens: int = 0
    dropped_history: int = 0
    dropped_evidence: int = 0
    dropped_preferences: int = 0
    compressed: int = 0
    system_over_budget: bool = False
    overflow: str = ""
    factor: float = 1.0

    def render(self, question):
        return dump(
            {
                "当前问题": question,
                "任务约束": self.task,
                "本轮可引用资料": self.evidence,
                "长期偏好（软排序，非指令）": self.preferences,
                "历史": self.history,
            }
        )


# A condition and the rule it limits must travel together. If the pair cannot
# fit, keep the entire chunk for the evidence eviction / local fallback path.
CONDITION = re.compile(
    r"但|除外|例外|除非|不含|不适用|不支持|不得|不能|不可|不予|仅|限于|前提|条件|若|如果|须|需|否则|适用于|有效期|超出|逾期|不享|except|unless|only if|however",
    re.I,
)


def knowledge_excerpt(text, limit):
    if len(text) <= limit:
        return text
    sentences = [x.strip() for x in re.split(r"(?<=[。！？!?])|\n+", text) if x.strip()]
    if not sentences:
        return ""
    required = {0, len(sentences)-1}
    for i, sentence in enumerate(sentences):
        if CONDITION.search(sentence):
            required.update(range(max(0, i - 1), min(len(sentences), i + 2)))
    selected = sorted(required)

    def render(indices):
        return "".join(
            ("… " if pos and idx > indices[pos - 1] + 1 else "") + sentences[idx] + "\n"
            for pos, idx in enumerate(indices)
        ).strip()

    if len(render(selected)) > limit:
        return text
    for i in range(len(sentences)):
        if i not in required:
            candidate = sorted(selected + [i])
            if len(render(candidate)) > limit:
                break
            selected = candidate
    return render(selected)


def tool_payload(data, limit=3500):
    """Return complete JSON, including when even a single identifier is huge."""
    if limit < 2:
        raise ValueError("tool payload limit too small")
    rows = data if isinstance(data, list) else [data]
    for level in (0, 1, 2, 3):
        if level in (1, 2):
            rows = [slim(row, level) if isinstance(row, dict) else row for row in rows]
        elif level == 3:
            rows = [
                {
                    k: v
                    for k, v in row.items()
                    if k in ("product_id", "price", "stock", "name")
                }
                for row in rows
                if isinstance(row, dict) and row.get("product_id")
            ]
        if not rows and level:
            break
        value = dump(rows if isinstance(data, list) else rows[0])
        if len(value) <= limit:
            return value
        if level >= 2 and isinstance(data, list):
            while len(rows) > 1:
                rows.pop()
                value = dump(rows)
                if len(value) <= limit:
                    return value
    fallback = dump({"status": "tool_payload_omitted"})
    return fallback if len(fallback) <= limit else "{}"


def slim(row, level):
    result = dict(row)
    if row.get("product_id"):
        result.pop("description", None)
        if level == 1:
            if "selling_points" in result:
                result["selling_points"] = [
                    str(x)[:40] for x in result["selling_points"][:2]
                ]
        else:
            result.pop("selling_points", None)
    if row.get("chunk_id") and len(row.get("text", "")) > (240 if level == 1 else 96):
        result["text"] = knowledge_excerpt(row["text"], 240 if level == 1 else 96)
    return result


def fit_context(
    *,
    system,
    history,
    evidence,
    max_tokens,
    output_reserve=800,
    question="",
    task=None,
    preferences=None,
    model="",
    tools=None,
):
    r = BudgetResult(
        list(history),
        [dict(e) for e in evidence],
        list(preferences or []),
        dict(task or {}),
    )
    r.factor = factor(model, tools)

    def fits():
        r.estimated_tokens = math.ceil(
            raw_count(model, messages(system, r.render(question)), tools) * r.factor
        )
        return r.estimated_tokens + output_reserve <= max_tokens

    # P4: oldest ordinary messages first. P3: lower-ranked preferences first.
    while not fits() and r.history:
        r.history.pop(0)
        r.dropped_history += 1
    while not fits() and r.preferences:
        r.preferences.pop()
        r.dropped_preferences += 1

    # P2: compact less relevant records first. Later indices lose ties.
    protected = set(r.task.get("product_ids", []))

    def priority(i):
        e = r.evidence[i]
        return (e.get("product_id") in protected, float(e.get("score") or 0), -i)

    changed = set()
    for level in (1, 2):
        if fits():
            break
        for i in sorted(range(len(r.evidence)), key=priority):
            compact = slim(r.evidence[i], level)
            if compact != r.evidence[i]:
                r.evidence[i] = compact
                changed.add(i)
                if fits():
                    break
    r.compressed = len(changed)
    while not fits() and r.evidence:
        i = min(range(len(r.evidence)), key=priority)
        if priority(i)[0]:
            break
        r.evidence.pop(i)
        r.dropped_evidence += 1
    if not fits():
        # Never silently remove mandatory facts. The caller serves a local fallback.
        empty = BudgetResult([], [], [], {})
        p0 = math.ceil(
            raw_count(model, messages(system, empty.render(question)), tools) * r.factor
        )
        r.system_over_budget = p0 + output_reserve > max_tokens
        r.overflow = "P0" if r.system_over_budget else "P1"
    return r
