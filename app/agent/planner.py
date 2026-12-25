"""意图路由：优先使用小模型（DashScope OpenAI 兼容接口），无 Key / 失败时降级规则。

两种实现产出同一个 Plan 结构（接口隔离）。system prompt 走 Prompt 管理（DB 可发布/回滚）。
"""
import json
import re
from dataclasses import dataclass, field

from .. import prompts
from . import llm

CATEGORY_KEYWORDS = {
    "运动鞋服": ["鞋", "跑步", "运动", "通勤"],
    "手机数码": ["手机", "拍照", "数码"],
    "护肤美妆": ["面霜", "护肤", "敏感肌", "保湿"],
}

ATTRIBUTE_TERMS = ["轻", "透气", "通勤", "夏天", "拍照", "长焦", "夜景", "保湿", "敏感肌", "温和", "软底"]

ADD_TO_CART_HINTS = ["加入购物车", "加购", "添加到购物车"]
KNOWLEDGE_HINTS = ["尺码", "保修", "退货", "售后", "怎么用", "用法", "能用吗", "注意事项", "政策", "材质", "发票"]
GUIDE_HINTS = ["推荐", "找", "选", "想买", "适合", "预算", "怎么挑"]

GUIDE_TYPE_HINTS = [
    ("compare", ["对比", "区别", "哪个好", "还是"]),
    ("outfit", ["搭配", "穿搭"]),
    ("browse", ["逛逛", "随便看看"]),
]

ALLOWED_INTENTS = {"guide", "add_to_cart", "knowledge_qa", "image_search", "chit_chat"}
ALLOWED_GUIDE_TYPES = {"product", "compare", "outfit", "browse"}


@dataclass
class Plan:
    intent: str  # guide / add_to_cart / knowledge_qa / image_search / chit_chat
    category_name: str | None = None
    budget: float | None = None
    keywords: list[str] = field(default_factory=list)
    source: str = "rules"  # rules / llm —— 用于 trace 区分决策来源
    guide_type: str | None = None  # product / compare / outfit / browse（仅 guide 意图有意义）


def extract_budget(text: str) -> float | None:
    patterns = [r"预算\s*(\d+)", r"(\d+)\s*(?:元|块|以内|以下)", r"不超过\s*(\d+)", r"(\d+)\s*左右"]
    for pattern in patterns:
        matched = re.search(pattern, text)
        if matched:
            return float(matched.group(1))
    return None


def pick_category(text: str) -> str | None:
    for name, words in CATEGORY_KEYWORDS.items():
        if any(word in text for word in words):
            return name
    return None


def extract_keywords(text: str) -> list[str]:
    return [term for term in ATTRIBUTE_TERMS if term in text]


def classify_guide_type(text: str) -> str:
    for guide_type, words in GUIDE_TYPE_HINTS:
        if any(word in text for word in words):
            return guide_type
    return "product"


def decide_rules(content: str) -> Plan:
    text = content.strip()
    # 动作类意图最先截获："加入购物车" 里也含 "购物车" 等关键词
    if any(hint in text for hint in ADD_TO_CART_HINTS):
        return Plan(intent="add_to_cart")
    # 知识类问题优先于商品导购：如"运动鞋尺码怎么选"含类目词，但应查知识库
    if any(hint in text for hint in KNOWLEDGE_HINTS):
        return Plan(intent="knowledge_qa", keywords=extract_keywords(text))
    category = pick_category(text)
    budget = extract_budget(text)
    keywords = extract_keywords(text)
    if category or budget or any(hint in text for hint in GUIDE_HINTS):
        return Plan(intent="guide", category_name=category, budget=budget,
                    keywords=keywords, guide_type=classify_guide_type(text))
    return Plan(intent="chit_chat")


def decide_llm(content: str, history: list[dict] | None = None) -> Plan:
    user_prompt = (
        f"对话历史（最近在前，JSON）：{json.dumps(history or [], ensure_ascii=False)}\n"
        f"当前用户消息：{content}"
    )
    data = llm.chat_json(prompts.get("planner_system"), user_prompt)
    intent = str(data.get("intent", "")).strip()
    if intent not in ALLOWED_INTENTS:
        raise ValueError(f"非法 intent: {intent}")
    category = data.get("category_name")
    if category not in CATEGORY_KEYWORDS:
        category = None
    budget_raw = data.get("budget")
    budget = float(budget_raw) if isinstance(budget_raw, (int, float)) else None
    keywords = [str(item).strip() for item in (data.get("keywords") or []) if str(item).strip()][:6]
    guide_type = data.get("guide_type")
    if guide_type not in ALLOWED_GUIDE_TYPES:
        guide_type = None
    if intent == "guide" and guide_type is None:
        guide_type = "product"
    return Plan(intent=intent, category_name=category, budget=budget, keywords=keywords,
                source="llm", guide_type=guide_type)


def decide(content: str, history: list[dict] | None = None, attachments: list[dict] | None = None) -> Plan:
    """唯一入口：模型优先，任何异常降级规则。history 用于多轮指代（"换成 500 的"）。"""
    if attachments:
        # 带图消息一律走以图搜同款（与参考项目的图片能力降级判断同位置）
        return Plan(intent="image_search")
    if llm.enabled():
        try:
            return decide_llm(content, history)
        except Exception:  # noqa: BLE001 —— 模型超时/格式错误一律降级，保证可用性
            pass
    return decide_rules(content)
