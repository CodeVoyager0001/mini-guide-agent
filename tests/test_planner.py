from app.agent.planner import decide, decide_rules


def test_guide_with_category_and_budget():
    plan = decide_rules("推荐一款拍照好的手机，预算3000以内")
    assert plan.intent == "guide"
    assert plan.category_name == "手机数码"
    assert plan.budget == 3000.0
    assert plan.guide_type == "product"


def test_add_to_cart_wins_over_guide_keywords():
    plan = decide_rules("把运动鞋加入购物车")
    assert plan.intent == "add_to_cart"


def test_knowledge_before_guide():
    plan = decide_rules("运动鞋尺码怎么选")
    assert plan.intent == "knowledge_qa"


def test_compare_guide_type():
    plan = decide_rules("对比一下轻语 Run 3 和云步跑步鞋哪个好")
    assert plan.intent == "guide"
    assert plan.guide_type == "compare"


def test_outfit_guide_type():
    plan = decide_rules("夏天通勤怎么穿搭")
    assert plan.intent == "guide"
    assert plan.guide_type == "outfit"


def test_budget_pattern_not_exceed():
    assert decide_rules("帮我选个手机，不超过2000").budget == 2000.0


def test_chit_chat():
    assert decide_rules("你好").intent == "chit_chat"


def test_attachments_force_image_search():
    plan = decide("随便看看", attachments=[{"file_id": "file_x"}])
    assert plan.intent == "image_search"
