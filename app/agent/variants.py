"""Match explicit constraints against one live SKU. Memory only breaks ties."""

import re

COLORS = r"[黑白红橙黄绿青蓝紫灰粉棕银金咖米卡]色"
SIZE = r"(?<![\d.])(\d{2}(?:\.5)?)\s*码"
CAPACITY = r"(?<![\d.])(\d+(?:\.\d+)?)\s*(TB|GB|ML|毫升|英寸|寸)(?![a-z])"
UNITS = {"毫升": "ML", "寸": "英寸"}


def capacities(value):
    return [
        number + UNITS.get(unit.upper(), unit.upper())
        for number, unit in re.findall(CAPACITY, value, re.I)
    ]


def requirements(q, prior=None):
    result = dict(prior or {})
    if re.search("不限规格|规格不限|清空规格", q):
        result.clear()
    if re.search("不限颜色|颜色不限|颜色随意|不限配色", q):
        result.pop("color", None)
    if re.search("不限尺码|尺码不限|鞋码不限|不限鞋码", q):
        result.pop("size", None)
    if re.search("尺寸不限|不限尺寸", q):
        result.pop("screen", None)
    if re.search("容量不限|不限容量|不限存储|存储不限", q):
        result.pop("capacity", None)
    # Remove only the rejected color, so “不要白色的42码跑鞋” still requires 42.
    q = re.sub(r"(?:取消排除|不要|排除|不买|不考虑|不喜欢|不想要)" + COLORS, "", q)
    for part in re.split("[，,。；;！]", q):
        if re.search(
            "不要|不买|不考虑|排除|不行|不接受|不喜欢|不想要|不合适|不可以|也可以|也行|不限|有哪些|有什么",
            part,
        ):
            continue
        if color := re.search(COLORS, part):
            result["color"] = color[0]
        if size := re.search(SIZE, part):
            result["size"] = size[1]
        if caps := capacities(part):
            for cap in caps:
                key = "screen" if cap.endswith("英寸") else "capacity"
                result[key] = cap
    return result


def attributes(sku):
    specs = sku.specs or {}
    color = " ".join(str(v) for k, v in specs.items() if "色" in k or "配色" in k)
    if not color:
        color = " ".join(re.findall(COLORS, sku.name))
    size = str(specs.get("鞋码") or specs.get("尺码") or "")
    if not size and (match := re.search(SIZE, sku.name)):
        size = match[1]
    caps = []
    for key, value in specs.items():
        if key not in ("内存", "运行内存", "内存容量"):
            values = capacities(str(value))
            if values:
                caps.append(values[-1])
    if not specs:
        caps = capacities(sku.name)[-1:]
    return color, size.removesuffix("码").strip(), caps


def choose(rows, required, excluded, budget, preferred=""):
    matches = []
    for sku in rows:
        if (
            not sku.active
            or sku.stock < 1
            or (budget is not None and float(sku.price) > budget)
        ):
            continue
        color, size, caps = attributes(sku)
        if required.get("color") and required["color"][0] not in color:
            continue
        if required.get("size") and required["size"] != size:
            continue
        if any(
            required[k] not in caps for k in ("capacity", "screen") if k in required
        ):
            continue
        if any(v[0] in color for v in excluded):
            continue
        unknown = bool(excluded and not color)
        matches.append(
            (unknown, bool(preferred and preferred != size), sku.price, sku.id, sku)
        )
    if not matches:
        return None
    unknown, _, _, _, sku = min(matches)
    return {
        "skuId": sku.id,
        "matched_spec": sku.name,
        "matched_properties": sku.specs,
        "price": float(sku.price),
        "stock": sku.stock,
        "color_unverified": unknown,
    }


SUBTYPES = {
    "耳机": {
        "入耳式": ("入耳式", "入耳耳机"),
        "头戴式": ("头戴式", "头戴耳机"),
        "开放式": ("开放式",),
    },
    "电脑": {"游戏本": ("游戏本", "游戏笔记本"), "轻薄本": ("轻薄本", "轻薄笔记本")},
    "鼠标": {"无线鼠标": ("无线", "蓝牙"), "有线鼠标": ("有线",)},
    "咖啡": {"速溶咖啡": ("速溶",), "挂耳咖啡": ("挂耳",), "咖啡豆": ("咖啡豆",)},
    "外套": {"冲锋衣": ("冲锋衣",), "夹克": ("夹克",)},
}


def subtype(family, q):
    return next(
        (
            k
            for k, terms in SUBTYPES.get(family, {}).items()
            if any(t in q for t in terms)
        ),
        None,
    )
