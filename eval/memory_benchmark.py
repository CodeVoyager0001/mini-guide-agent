"""Run with python -m eval.memory_benchmark in a fresh process."""

import os
import time
import json
import math


def main():
    os.environ.update(
        MINI_IGNORE_DOTENV="1",
        MYSQL_DSN="sqlite://",
        REDIS_URL="offline://",
        MILVUS_URL="",
        EMBED_URL="",
    )
    from app import db, long_memory as lm

    db.Base.metadata.create_all(db.engine)
    with db.SessionLocal() as s:
        for uid, sid, q in [
            ("alice", "old", "记住我的鞋码42码，喜欢耐克"),
            ("alice", "other", "记住手机预算3000元"),
            ("bob", "old2", "记住我穿39码"),
            ("alice", "latest", "记住我穿43码"),
        ]:
            lm.command(s, uid, sid, q)
        s.commit()
    cases = [
        ("alice", "推荐跑鞋", {("size", "43"), ("like", "耐克")}),
        ("alice", "推荐手机", {("budget", "3000")}),
        ("alice", "今天给朋友买鞋", set()),
        ("alice", "推荐耳机", set()),
        ("bob", "推荐跑鞋", {("size", "39")}),
        ("eve", "推荐跑鞋", set()),
        ("alice", "推荐5000元以内手机", set()),
    ]
    times = []
    matched = returned = expected = passed = 0
    for uid, q, want in cases:
        with db.SessionLocal() as s:
            start = time.perf_counter()
            got = set(lm.recall(s, uid, q))
            times.append((time.perf_counter() - start) * 1000)
            matched += len(got & want)
            returned += len(got)
            expected += len(want)
            passed += int(got == want)
            if got != want:
                print(uid, q, got, want)
    print(
        json.dumps(
            {
                "cases": len(cases),
                "exact": passed,
                "precision@6": matched / max(returned, 1),
                "recall@6": matched / expected,
                "p95_local_ms": round(
                    sorted(times)[math.ceil(0.95 * len(times)) - 1], 3
                ),
            }
        )
    )
    if passed != len(cases):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
