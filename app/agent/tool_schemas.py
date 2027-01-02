"""One strict registry for public FC/MCP arguments and server-built operations."""

import json
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from . import tool_policy

Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[\w.:\-]+$"
    ),
]
Term = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]
Query = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5100)
]
Price = Annotated[float, Field(ge=0, le=1000000000)]
Quantity = Annotated[int, Field(ge=1, le=999)]
Terms = Annotated[list[Term], Field(max_length=8)]


class Empty(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Search(Empty):
    query: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
        ]
        | None
    ) = None
    keywords: Terms = Field(default_factory=list)
    category: Term | None = None
    budget: Price | None = None
    negative: Terms = Field(default_factory=list)


class Product(Empty):
    product_id: Identifier


class Knowledge(Empty):
    query: Query
    top_k: int = Field(default=3, ge=1, le=50)


class Image(Empty):
    file_path: str = Field(min_length=1, max_length=2048, pattern=r"\S")
    top_k: int = Field(default=3, ge=1, le=50)


class Add(Product):
    quantity: Quantity = 1
    sku_id: Identifier | None = None


class Item(Empty):
    item_id: Identifier


class Update(Item):
    quantity: Quantity | None = None
    selected: bool | None = None

    @model_validator(mode="after")
    def changed(self):
        if self.selected is None and self.quantity is None:
            raise ValueError("empty patch")
        return self


class Checkout(Empty):
    only: list[Identifier] | None = Field(default=None, min_length=1, max_length=50)


class Order(Empty):
    order_id: Identifier


class Coupon(Empty):
    coupon_id: Identifier


class Review(Order):
    item_id: Identifier
    rating: int = Field(ge=1, le=5)
    content: str = Field(min_length=1, max_length=5000)


class InternalSearch(Empty):
    query: Query
    category_name: Term | None = None
    keywords: list[Term] = Field(default_factory=list, max_length=40)
    negative: list[Term] = Field(default_factory=list, max_length=64)
    resolved_negative: bool = False
    requirements: dict[Literal["size", "color", "capacity", "screen"], Term] = Field(
        default_factory=dict
    )
    subtype: Term | None = None
    product_ids: list[Identifier] | None = Field(default=None, max_length=50)
    budget: Price | None = None
    limit: int = Field(default=5, ge=1, le=50)
    browse: bool = False


PUBLIC = {
    "search_products": (Search, "按需求、关键词、品类、排除词和预算上限（元）查商品"),
    "get_product": (Product, "查询本轮检索到的商品详情"),
    "search_knowledge": (Knowledge, "检索知识库（政策、尺码、保修等）"),
    "search_by_image": (Image, "使用本地图片查找相似商品"),
    "add_to_cart": (Add, "把选定的商品规格加入购物车"),
}
INTERNAL = {
    **{k: v[0] for k, v in PUBLIC.items()},
    "search_products": InternalSearch,
    "get_cart": Empty,
    "update_cart_item": Update,
    "delete_cart_item": Item,
    "checkout": Checkout,
    "list_orders": Empty,
    "get_order": Order,
    "pay_order": Order,
    "cancel_order": Order,
    "confirm_receipt": Order,
    "claim_coupon": Coupon,
    "list_user_coupons": Empty,
    "list_coupons": Empty,
    "list_promotions": Empty,
    "preview_discount": Empty,
    "create_product_review": Review,
    "list_product_reviews": Product,
}
SCHEMAS = {
    name: {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": model.model_json_schema(),
        },
    }
    for name, (model, description) in PUBLIC.items()
}


def schemas_for_intent(intent):
    return [s for name, s in SCHEMAS.items() if tool_policy.is_allowed(intent, name)]


class InvalidArguments(ValueError):
    pass


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise InvalidArguments("duplicate_key")
    return obj


def validate(name, arguments, *, internal=False, encoded=False):
    if not isinstance(name, str) or name not in (INTERNAL if internal else PUBLIC):
        raise InvalidArguments("unknown_tool")
    model = INTERNAL[name] if internal else PUBLIC[name][0]
    if encoded and isinstance(arguments, str):
        if len(arguments) > 16384:
            raise InvalidArguments("payload_too_large")
        try:
            arguments = json.loads(arguments, object_pairs_hook=unique_fields)
        except InvalidArguments:
            raise
        except (ValueError, RecursionError):
            raise InvalidArguments("invalid_json") from None
    try:
        return model.model_validate(arguments).model_dump(exclude_unset=True)
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        field = next(iter(first["loc"]), None)
        location = field if field in model.model_fields else "arguments"
        raise InvalidArguments(f"{location}:{first['type']}") from None
