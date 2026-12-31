"""Offline paired brand preference benchmark on the reference catalog."""

import argparse
import json
import math
import os
from pathlib import Path
from statistics import mean


def metrics(rank, relevant, k=5):
    hits = [i for i, pid in enumerate(rank[:k], 1) if pid in relevant]
    ideal = sum(1 / math.log2(i + 1) for i in range(1, min(k, len(relevant)) + 1))
    return (
        1 / hits[0] if hits else 0,
        sum(1 / math.log2(i + 1) for i in hits) / ideal if ideal else 0,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "folder", type=Path, nargs="?", default=Path("local-data/reference-source")
    )
    folder = cli.parse_args().folder
    os.environ.update(
        MINI_IGNORE_DOTENV="1",
        MYSQL_DSN="sqlite://",
        REDIS_URL="offline://",
        MILVUS_URL="",
        RERANK_URL="",
        EMBED_URL="",
    )
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from app.db import Base
    from app.models import Merchant, Product
    from app.agent import tools
    from scripts.import_catalog import run

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    pairs = []
    with Session(engine) as db:
        db.add(Merchant(id="m_demo", name="评测商家"))
        db.commit()
        counts = run(db, folder)
        products = list(db.scalars(select(Product)))
        for family in (
            "鞋",
            "手机",
            "电脑",
            "耳机",
            "平板",
            "手表",
            "鼠标",
            "面霜",
            "咖啡",
            "背包",
        ):
            # Labels are derived from catalog brand and family, not ranked outputs.
            labels = {}
            for p in products:
                if p.brand and any(
                    group[0] == family for group in tools.families(p.name)
                ):
                    labels.setdefault(p.brand.casefold(), set()).add(p.id)
            if len(labels) < 2:
                continue

            def rank(prefs):
                data = tools.search_products(
                    db, query="推荐" + family, preferences=prefs, limit=5
                ).data
                return [p["product_id"] for p in data["items"]]

            baseline = rank([])
            for brand, relevant in sorted(labels.items()):
                pairs.append(
                    (
                        metrics(baseline, relevant),
                        metrics(rank([("like", brand)]), relevant),
                    )
                )
    if not pairs:
        raise ValueError("No comparable multi-brand families")
    result = {"products": counts["products"], "cases": len(pairs)}
    for i, key in enumerate(("baseline", "personalized")):
        result[key] = {
            name: round(mean(row[i][j] for row in pairs), 4)
            for j, name in enumerate(("MRR@5", "NDCG@5"))
        }
    print(json.dumps(result))


if __name__ == "__main__":
    main()
