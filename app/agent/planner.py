"""意图路由：优先使用小模型（DashScope OpenAI 兼容接口），无 Key / 失败时降级规则。

两种实现产出同一个 Plan 结构（接口隔离）：
- decide_llm  ：真模型路径，输出 JSON 反序列化成 Plan
- decide_rules：规则路径，保证离线可跑（与参考项目"无 Key 降级规则"同哲学）
"""
import json
import re
from dataclasses import dataclass, field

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

ALLOWED_INTENTS = {"guide", "add_to_cart", "knowledge_qa", "image_search", "chit_chat"}


@dataclass
class Plan:
    intent: str  # guide / add_to_cart / knowledge_qa / chit_chat
    category_name: str | None = None
    budget: float | None = None
    keywords: list[str] = field(default_factory=list)
    source: str = "rules"  # rules / llm —— 用于 trace 区分决策来源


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
        return Plan(intent="guide", category_name=category, budget=budget, keywords=keywords)
    return Plan(intent="chit_chat")


LLM_SYSTEM_PROMPT = """你是电商导购系统的意图路由，只输出一个 JSON 对象，不要输出其它内容。
字段定义：
- intent: "guide"（要推荐/找商品）| "add_to_cart"（要求把商品加入购物车）| "knowledge_qa"（问尺码/保修/退货/用法/材质等知识）| "chit_chat"（寒暄或不相关）
- category_name: "运动鞋服" | "手机数码" | "护肤美妆" | null
- budget: 数字（用户预算，单位元）或 null
- keywords: 中文关键词数组（可为空数组）
示例输入：预算300以内的面霜
示例输出：{"intent":"guide","category_name":"护肤美妆","budget":300,"keywords":["保湿"]}"""


def decide_llm(content: str, history: list[dict] | None = None) -> Plan:
    user_prompt = (
        f"对话历史（最近在前，JSON）：{json.dumps(history or [], ensure_ascii=False)}\n"
        f"当前用户消息：{content}"
    )
    data = llm.chat_json(LLM_SYSTEM_PROMPT, user_prompt)
    intent = str(data.get("intent", "")).strip()
    if intent not in ALLOWED_INTENTS:
        raise ValueError(f"非法 intent: {intent}")
    category = data.get("category_name")
    if category not in CATEGORY_KEYWORDS:
        category = None
    budget_raw = data.get("budget")
    budget = float(budget_raw) if isinstance(budget_raw, (int, float)) else None
    keywords = [str(item).strip() for item in (data.get("keywords") or []) if str(item).strip()][:6]
    return Plan(intent=intent, category_name=category, budget=budget, keywords=keywords, source="llm")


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
