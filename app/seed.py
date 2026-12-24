from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import hash_password
from .db import new_id
from .models import Account, Category, Product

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


def seed(db: Session) -> None:
    if db.execute(select(Account).limit(1)).first():
        return

    accounts = [
        Account(id=new_id("acct"), username="admin", password_hash=hash_password("admin123456"),
                display_name="平台管理员", role="admin"),
        Account(id=new_id("acct"), username="merchant", password_hash=hash_password("merchant123456"),
                display_name="商家运营", role="merchant"),
        Account(id=new_id("acct"), username="demo", password_hash=hash_password("demo123456"),
                display_name="演示用户", role="user"),
    ]
    db.add_all(accounts)
    db.commit()

    category_names = sorted({item["category"] for item in SEED_PRODUCTS})
    categories = {name: Category(id=new_id("cat"), name=name) for name in category_names}
    db.add_all(categories.values())
    db.commit()

    for item in SEED_PRODUCTS:
        db.add(Product(
            id=new_id("prod"),
            category_id=categories[item["category"]].id,
            name=item["name"],
            price=item["price"],
            stock=item["stock"],
            image_url=item["image_url"],
            description=item["description"],
            selling_points=item["selling_points"],
        ))
    db.commit()
