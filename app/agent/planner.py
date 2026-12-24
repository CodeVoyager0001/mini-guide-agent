import re
from dataclasses import dataclass, field

CATEGORY_KEYWORDS = {
    "运动鞋服": ["鞋", "跑步", "运动", "通勤"],
    "手机数码": ["手机", "拍照", "数码"],
    "护肤美妆": ["面霜", "护肤", "敏感肌", "保湿"],
}

ATTRIBUTE_TERMS = ["轻", "透气", "通勤", "夏天", "拍照", "长焦", "夜景", "保湿", "敏感肌", "温和", "软底"]

ADD_TO_CART_HINTS = ["加入购物车", "加购", "添加到购物车"]
GUIDE_HINTS = ["推荐", "找", "选", "想买", "适合", "预算", "怎么挑"]


@dataclass
class Plan:
    intent: str  # guide / add_to_cart / chit_chat
    category_name: str | None = None
    budget: float | None = None
    keywords: list[str] = field(default_factory=list)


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


def decide(content: str) -> Plan:
    """规则版意图识别。真实项目里这一步换成小模型（planner），接口保持不变。"""
    text = content.strip()
    if any(hint in text for hint in ADD_TO_CART_HINTS):
        return Plan(intent="add_to_cart")
    category = pick_category(text)
    budget = extract_budget(text)
    keywords = extract_keywords(text)
    if category or budget or any(hint in text for hint in GUIDE_HINTS):
        return Plan(intent="guide", category_name=category, budget=budget, keywords=keywords)
    return Plan(intent="chit_chat")
