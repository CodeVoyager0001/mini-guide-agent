"""Token 预算器：拼上下文前估算并裁剪。

优先级（与上下文工程常识一致）：
1. system（角色/纪律）永远保留
2. history 从最旧的开始丢
3. evidence 从分数最低的开始丢
4. 输出必须预留（默认 800 tokens），防止答案被截断
"""
import json
import math
from dataclasses import dataclass


def estimate_tokens(text: str) -> int:
    """粗估：CJK 一字一 token，其余字符 4 个一 token（够用且零依赖）。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cjk + math.ceil((len(text) - cjk) / 4)


@dataclass
class BudgetResult:
    history: list[dict]
    evidence: list[dict]
    estimated_tokens: int
    dropped_history: int
    dropped_evidence: int
    system_over_budget: bool


def _size(history: list[dict], evidence: list[dict]) -> int:
    return estimate_tokens(json.dumps(history, ensure_ascii=False)) + \
        estimate_tokens(json.dumps(evidence, ensure_ascii=False))


def fit_context(*, system: str, history: list[dict], evidence: list[dict],
                max_tokens: int, output_reserve: int = 800) -> BudgetResult:
    kept_history = [dict(item) for item in history]
    kept_evidence = list(evidence)
    budget = max_tokens - output_reserve - estimate_tokens(system)
    system_over = budget < 0
    dropped_history = 0
    dropped_evidence = 0

    while _size(kept_history, kept_evidence) > budget and kept_history:
        kept_history.pop(0)
        dropped_history += 1
    while _size(kept_history, kept_evidence) > budget and kept_evidence:
        lowest = min(range(len(kept_evidence)), key=lambda i: float(kept_evidence[i].get("score", 0)))
        kept_evidence.pop(lowest)
        dropped_evidence += 1

    return BudgetResult(
        history=kept_history,
        evidence=kept_evidence,
        estimated_tokens=_size(kept_history, kept_evidence),
        dropped_history=dropped_history,
        dropped_evidence=dropped_evidence,
        system_over_budget=system_over,
    )
