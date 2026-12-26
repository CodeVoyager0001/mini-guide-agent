from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import hash_password
from .db import new_id
from .models import Account, Category, KnowledgeChunk, KnowledgeDoc, Product
from .rag.splitter import split_document

SEED_PRODUCTS = [
    {
        "name": "轻语 Run 3 跑步鞋",
        "category": "运动鞋服",
        "price": 399,
        "stock": 50,
        "image_url": "https://images.unsplash.com/photo-1542291026-7eec264c27ff?auto=format&fit=crop&w=640&q=80",
        "description": "轻量网面跑步鞋，适合夏日通勤与慢跑，单只约 210g。",
        "selling_points": ["透气网面", "轻量缓震", "夏日通勤"],
    },
    {
        "name": "云步 Everyday 休闲鞋",
        "category": "运动鞋服",
        "price": 259,
        "stock": 80,
        "image_url": "https://images.unsplash.com/photo-1595950653106-6c9ebd614d3a?auto=format&fit=crop&w=640&q=80",
        "description": "日常通勤平底休闲鞋，软底不磨脚，适合长时间行走。",
        "selling_points": ["软底", "通勤", "耐穿"],
    },
    {
        "name": "X Phone 12",
        "category": "手机数码",
        "price": 2999,
        "stock": 30,
        "image_url": "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?auto=format&fit=crop&w=640&q=80",
        "description": "主打抓拍与对焦的手机，256GB 存储。",
        "selling_points": ["高速对焦", "抓拍", "256GB"],
    },
    {
        "name": "X Phone 12 Pro",
        "category": "手机数码",
        "price": 4299,
        "stock": 20,
        "image_url": "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?auto=format&fit=crop&w=640&q=80",
        "description": "大屏长焦旗舰，夜景表现更稳。",
        "selling_points": ["长焦", "夜景", "旗舰"],
    },
    {
        "name": "沁润保湿面霜",
        "category": "护肤美妆",
        "price": 259,
        "stock": 60,
        "image_url": "https://images.unsplash.com/photo-1556228720-195a672e8a03?auto=format&fit=crop&w=640&q=80",
        "description": "温和保湿面霜，适配干皮与换季干燥。",
        "selling_points": ["温和", "保湿", "换季友好"],
    },
    {
        "name": "敏感肌修护霜",
        "category": "护肤美妆",
        "price": 299,
        "stock": 40,
        "image_url": "https://images.unsplash.com/photo-1556228720-195a672e8a03?auto=format&fit=crop&w=640&q=80",
        "description": "无香精配方，针对敏感肌屏障修护。",
        "selling_points": ["无香精", "敏感肌", "屏障修护"],
    },
]

SEED_KNOWLEDGE = [
    {
        "title": "退换货政策",
        "content": "未拆封商品支持 7 天无理由退货，运费由买家承担。已拆封的个人护理类商品不支持无理由退货。"
        "质量问题请在签收后 48 小时内联系商家并提供照片，可选择换货或退款。"
        "退款将在商家确认后 1-3 个工作日原路返回。",
    },
    {
        "title": "运动鞋尺码选择指南",
        "content": "运动鞋建议按脚长选择内长，正常脚型选正码；宽脚或高脚背建议选大半码。"
        "夏天通勤若搭配薄袜，可按正码购买。跑步鞋建议预留 0.5 码空间以免顶趾。"
        "拿不准时可咨询客服并提供脚长数据。",
    },
    {
        "title": "敏感肌面霜使用说明",
        "content": "敏感肌面霜首次使用前建议在耳后试用 24 小时。每日早晚洁面后取珍珠大小涂抹，避开眼周。"
        "如出现刺痛或泛红请立即停用并咨询医生。产品开封后建议 6 个月内用完。",
    },
    {
        "title": "手机保修与售后",
        "content": "手机自签收之日起享有一年官方保修，电池、充电器等配件保修 6 个月。"
        "人为损坏、进水不在保修范围内。保修期内出现非人为故障，可凭订单号到官方售后网点免费维修。",
    },
    {
        "title": "发票开具说明",
        "content": "支持电子发票，订单完成后 24 小时内可在订单详情页申请开具。"
        "发票抬头支持个人或公司，开具后发送至账户预留邮箱，重开需联系客服。",
    },
]


def seed(db: Session) -> None:
    seed_catalog(db)
    seed_knowledge(db)
    from .models import DataVersion, Merchant, Offer

    if not db.get(Merchant, "m_demo"):
        db.add(Merchant(id="m_demo", name="向导精选"))
    for account in db.scalars(
        select(Account).where(Account.role == "merchant", Account.merchant_id == "")
    ):
        if account.username == "merchant":
            account.merchant_id = "m_demo"
    # The reference includes a separately seeded mouse outside its catalogue export.
    if not db.get(Product, "p_mouse_001"):
        cat = db.scalar(select(Category).filter_by(name="电脑办公"))
        if not cat:
            cat = Category(id=new_id("cat"), name="电脑办公")
            db.add(cat)
            db.flush()
        db.add(
            Product(
                id="p_mouse_001",
                category_id=cat.id,
                brand="向导",
                name="Quiet Mouse S 静音鼠标",
                price=129,
                stock=120,
                description="适合办公室和通勤的无线鼠标，采用低噪按键。",
                selling_points=["低噪按键", "办公便携"],
                attributes={"sub_category": "鼠标"},
            )
        )
        db.flush()
    if not db.get(Offer, "coupon_demo"):
        db.add(
            Offer(
                id="coupon_demo",
                kind="coupon",
                name="新人满 200 减 20",
                threshold_amount=200,
                discount_amount=20,
            )
        )
    if not db.get(Offer, "promo_demo"):
        db.add(Offer(id="promo_demo", name="满 500 减 30", threshold_amount=500, discount_amount=30))
    if not db.get(DataVersion, "catalog"):
        db.add(DataVersion(key="catalog"))
    db.commit()


def seed_catalog(db: Session) -> None:
    if db.execute(select(Account).limit(1)).first():
        return

    accounts = [
        Account(
            id=new_id("acct"),
            username="admin",
            password_hash=hash_password("admin123456"),
            display_name="平台管理员",
            role="admin",
        ),
        Account(
            id=new_id("acct"),
            username="merchant",
            password_hash=hash_password("merchant123456"),
            display_name="商家运营",
            role="merchant",
        ),
        Account(
            id=new_id("acct"),
            username="user",
            password_hash=hash_password("user123456"),
            display_name="购物用户",
            role="user",
        ),
        Account(
            id=new_id("acct"),
            username="demo",
            password_hash=hash_password("demo123456"),
            display_name="演示用户",
            role="user",
        ),
    ]
    db.add_all(accounts)
    db.commit()

    category_names = sorted({item["category"] for item in SEED_PRODUCTS})
    categories = {name: Category(id=new_id("cat"), name=name) for name in category_names}
    db.add_all(categories.values())
    db.commit()

    for item in SEED_PRODUCTS:
        db.add(
            Product(
                id=new_id("prod"),
                category_id=categories[item["category"]].id,
                name=item["name"],
                price=item["price"],
                stock=item["stock"],
                image_url=item["image_url"],
                description=item["description"],
                selling_points=item["selling_points"],
            )
        )
    db.commit()


def seed_knowledge(db: Session) -> None:
    if db.execute(select(KnowledgeDoc).limit(1)).first():
        return
    for item in SEED_KNOWLEDGE:
        doc = KnowledgeDoc(id=new_id("kdoc"), title=item["title"], content=item["content"])
        db.add(doc)
        db.flush()
        for seq, text in enumerate(split_document(item["content"])):
            db.add(KnowledgeChunk(id=new_id("kchunk"), doc_id=doc.id, seq=seq, text=text))
    db.commit()
