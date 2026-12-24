import os 
from dataclasses import dataclass, field  
from collections.abc import Iterator
@dataclass
class ProductLite:
    name:str
    price:float
    tags:list[str] = field(default_factory=list)
goods=[
    ProductLite(name="轻语",price=399),
    ProductLite(name="云步",price=259),
    ProductLite(name="X Phone 12",price=2999),
]    
cheap=[g for g in goods if g.price<=500]
for g in cheap:
    print(f"{g.name}¥{g.price:.0f}")
def chunk_text(text:str,size:int=28)->Iterator[str]:
    for index in range(0,len(text),size):
        yield text[index:index+size]
answer = "为你找到 2 件符合条件的商品，需要的话可以加入购物车。"
pieces = list(chunk_text(answer,10))
print(pieces)
assert"".join(pieces)==answer
print("chunk ok")
def pickaford(budget:float):
    if budget<0:
        raise ValueError("不能小于0")
    return [g for g in goods if g.price<=budget]
