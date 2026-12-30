"""意图路由：优先使用小模型（DashScope OpenAI 兼容接口），无 Key / 失败时降级规则。

两种实现产出同一个 Plan 结构（接口隔离）。system prompt 走 Prompt 管理（DB 可发布/回滚）。
"""

import json
import re
from dataclasses import dataclass, field

from .. import prompts
from . import llm

CATEGORY_KEYWORDS = {
    "运动鞋服": ["鞋", "跑步", "运动", "穿搭"],
    "手机数码": ["手机", "拍照", "数码"],
    "护肤美妆": ["面霜", "护肤", "敏感肌", "保湿"],
}

ATTRIBUTE_TERMS = [
    "轻",
    "透气",
    "通勤",
    "夏天",
    "拍照",
    "长焦",
    "夜景",
    "保湿",
    "敏感肌",
    "温和",
    "软底",
]

ADD_TO_CART_HINTS = [
    "加入购物车",
    "加购",
    "添加到购物车",
    "加到购物车",
    "放进购物车",
    "放入购物车",
    "加入我的购物车",
]
KNOWLEDGE_HINTS = [
    "尺码",
    "保修",
    "退货",
    "售后",
    "怎么用",
    "用法",
    "能用吗",
    "注意事项",
    "政策",
    "材质",
    "发票",
    "退换",
    "退款",
    "换货",
    "投诉",
]
GUIDE_HINTS = [
    "推荐",
    "找",
    "选",
    "想买",
    "适合",
    "预算",
    "怎么挑",
    "有没有",
    "怎么搭",
    "比较",
    "对比",
    "挑选",
    "穿搭",
    "清单",
    "随便看看",
    "逛逛",
    "值得买",
    "想提升",
    "装备",
    "推荐",
    "哪个",
    "怎么样",
    "适不适合",
]

GUIDE_TYPE_HINTS = [
    ("compare", ["对比", "区别", "哪个", "还是", "比较", "更值得", "怎么选"]),
    ("outfit", ["搭配", "穿搭", "怎么搭", "配什么", "穿什么"]),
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
    extraction: dict = field(default_factory=dict)


SERVICES = {
    "cart_service": "cart",
    "order_service": "orders",
    "coupon_service": "coupons",
    "review_service": "reviews",
    "navigation_service": "navigation",
    "account_service": "account",
    "unsupported": "unsupported",
}
BRANDS = [
    "华为",
    "苹果",
    "小米",
    "三星",
    "耐克",
    "阿迪达斯",
    "兰蔻",
    "理肤泉",
    "薇诺娜",
    "雅诗兰黛",
    "农夫山泉",
    "雀巢",
    "优衣库",
    "始祖鸟",
    "北面",
    "iphone",
    "nike",
    "oppo",
    "sk-ii",
]


def subintent(plan, text):
    if plan.intent == "add_to_cart":
        return "cart_service"
    if plan.intent == "chit_chat":
        return "chitchat"
    if plan.intent == "knowledge_qa":
        return (
            "product_deep"
            if "怎么用" in text and any(x in text.lower() for x in BRANDS)
            else "after_sales_service"
        )
    if plan.intent != "guide":
        return plan.intent
    if plan.guide_type == "compare" and not re.search(r"\d+[-~至]\d+号", text):
        return "compare_decide"
    if plan.guide_type == "outfit":
        return "outfit_styling"
    if re.search("清单|装备|出差|囤货|聚会|怎么买|开学|好物推荐", text):
        return "scene_solution"
    if plan.guide_type == "browse" or re.search("提升生活|礼物|小众|高级感|好物|东西|值得买", text):
        return "open_explore"
    if re.search(
        "支持|怎么样|适合.*吗|好用|什么作用|缺点|续航|会不会|透气吗|能.*吗|怎么用|有没有糖|区别是什么",
        text,
    ):
        return "product_deep"
    if plan.budget or re.search(r"不要|防水|低卡|\d+(?:码|ml|[gG])", text):
        return "category_shop_complex"
    if any(t in text.lower() for t in BRANDS):
        return "category_shop_brand"
    return "category_shop_no_brand"


def service(text):
    if re.search("外卖|绕过登录|编.*漏洞|刷券", text):
        return "unsupported"
    if re.search("打开|进入|去.*中心|跳转", text):
        return "navigation_service"
    if re.search("评价|晒单|差评|评论", text):
        return "review_service"
    if re.search("优惠|领券|满减|促销|更便宜|折扣|试算", text):
        return "coupon_service"
    if re.search("收货地址|手机号|会员等级|个人资料|我的账号|邮箱", text):
        return "account_service"
    if (
        re.search("怎么|如何|能否|能不能|可以|不要|别|不想|先不|取消加购|吗|[?？]", text)
        and "购物车" in text
    ):
        return "cart_service"
    if any(x in text for x in ADD_TO_CART_HINTS):
        return "add_to_cart"
    if re.search("结算|下单|提交订单|支付|付款|收货|物流|快递|订单|发货", text) and not re.search(
        "退款|发票|退货|售后|退换", text
    ):
        return "order_service"
    if re.search("购物车|移除|删除第|第.{1,10}(?:改成|改为|调到|数量)", text):
        return "cart_service"
    return ""


def classify_route(plan, text, legacy=False):
    """Map the same decision onto either the v3 or older, coarser intent vocabulary."""
    if plan.intent == "guide":
        return "guide", subintent(plan, text)
    if not legacy:
        return "non_guide", subintent(plan, text)
    if plan.intent == "add_to_cart":
        return "fast_product", "cart_add"
    if plan.intent == "cart_service":
        if re.search("移除|删|不要了", text):
            return "fast_product", "cart_remove"
        if re.search("改成|改为|调到|调整为|设为", text):
            return "fast_product", "cart_update_quantity"
    if plan.intent == "order_service" and re.search("确认下单|下单吧|提交订单|确认结算", text):
        return "fast_product", "checkout_confirm"
    return "non_guide", "non_guide"


def extract_budget(text: str) -> float | None:
    wan = re.search(r"(\d+(?:\.\d+)?)万(?:元|以内|左右)", text)
    if wan:
        return float(wan.group(1)) * 10000
    patterns = [r"预算\s*(\d+)", r"(\d+)\s*(?:元|块|以内|以下)", r"不超过\s*(\d+)", r"(\d+)\s*左右"]
    for pattern in patterns:
        matched = re.search(pattern, text)
        if matched:
            return float(matched.group(1))
    return None


def pick_category(text: str) -> str | None:
    if (
        "通勤" in text
        and not re.search("电脑|鼠标|手机|耳机|面霜|咖啡|办公|背包", text)
        and "穿" in text
    ):
        return "运动鞋服"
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
    if re.search("天气|讲笑话|你是谁", text):
        return Plan("chit_chat")
    action = service(text)
    if action:
        return Plan(intent=action)
    # 知识类问题优先于商品导购：如"运动鞋尺码怎么选"含类目词，但应查知识库
    if "怎么用" in text and any(b in text.lower() for b in BRANDS):
        return Plan(intent="guide", guide_type="product", keywords=extract_keywords(text))
    if any(hint in text for hint in KNOWLEDGE_HINTS) and not re.search("推荐|想买|找一", text):
        return Plan(intent="knowledge_qa", keywords=extract_keywords(text))
    category = pick_category(text)
    budget = extract_budget(text)
    keywords = extract_keywords(text)
    if (
        category
        or budget
        or any(hint in text for hint in GUIDE_HINTS)
        or re.search(
            "电脑|平板|手表|鼠标|咖啡|防晒|精华|饮料|礼物|买点|单品|怎么买|配什么|区别|[a-zA-Z]{3,}",
            text,
        )
    ):
        return Plan(
            intent="guide",
            category_name=category,
            budget=budget,
            keywords=keywords,
            guide_type=classify_guide_type(text),
        )
    return Plan(intent="chit_chat")


def decide_llm(content: str, history: list[dict] | None = None) -> Plan:
    from .. import configcenter, token_budget
    from ..config import settings

    system = (
        prompts.get("planner_system")
        + """
在同一 JSON 增加 "extraction":{"focus":"","operations":[],"background":{}}，仅依据当前用户原话抽取，缺失字段留空。
focus 为本轮实际要买的一个主体、品类及其条件的连续原文（含预算）；只有多主体或跨品类时使用。不要混合不同对象；不明确时留空。
operations 为数组，每项 {"op":"ADD|REMOVE|KEEP|CLEAR","value":"排除词","quote":"包含该词和意图的连续原文"}。
拒绝用 ADD，明确重新接受用 REMOVE，继续拒绝或不明确用 KEEP，明确取消全部排除用 CLEAR。
background 为对象，键限 场景、对象、需求、原因、规格，每个值是原文中对应的短语，不含预算和排除词。不要推测。
"""
    )
    model = configcenter.get("ai.planner_model", settings.ai_small_model)
    past = list(history or [])
    while True:
        user_prompt = f"对话历史（从旧到新，JSON）：{json.dumps(past, ensure_ascii=False)}\n当前用户消息：{content}"
        if token_budget.count(
            model, token_budget.messages(system, user_prompt)
        ) + token_budget.RESERVE <= configcenter.get_int("context.max_tokens", 8000):
            break
        if not past:
            raise ValueError("context_limit")
        past.pop(0)
    data = llm.chat_json(system, user_prompt)
    intent = str(data.get("intent", "")).strip()
    if intent not in ALLOWED_INTENTS:
        raise ValueError(f"非法 intent: {intent}")
    category = data.get("category_name")
    if category not in CATEGORY_KEYWORDS:
        category = None
    budget_raw = data.get("budget")
    budget = float(budget_raw) if isinstance(budget_raw, (int, float)) else None
    keywords = [
        str(item).strip() for item in (data.get("keywords") or []) if str(item).strip()
    ][:6]
    guide_type = data.get("guide_type")
    if guide_type not in ALLOWED_GUIDE_TYPES:
        guide_type = None
    if intent == "guide" and guide_type is None:
        guide_type = "product"
    extracted = data.get("extraction")
    extracted = extracted if isinstance(extracted, dict) else {}
    return Plan(
        intent=intent,
        category_name=category,
        budget=budget,
        keywords=keywords,
        source="llm",
        extraction={
            key: extracted.get(key, data.get(key))
            for key in ("focus", "operations", "background")
        },
        guide_type=guide_type,
    )


def decide(
    content: str, history: list[dict] | None = None, attachments: list[dict] | None = None
) -> Plan:
    """唯一入口：模型优先，任何异常降级规则。history 用于多轮指代（"换成 500 的"）。"""
    if attachments:
        # 带图消息一律走以图搜同款（与参考项目的图片能力降级判断同位置）
        return Plan(intent="image_search")
    # 只有本轮明确的业务请求可以触发写操作。模型不得自行提升权限。
    action = service(content)
    if action:
        return Plan(intent=action)
    if llm.enabled():
        try:
            result = decide_llm(content, history)
            if result.intent not in ("add_to_cart", "image_search"):
                return result
        except Exception:  # noqa: BLE001 —— 模型超时/格式错误一律降级，保证可用性
            pass
    return decide_rules(content)
