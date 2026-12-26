"""
asyncio 小实验：并发 / 超时 / 取消 / 异常聚合 / 信号量限流 / 重试装饰器
"""
import asyncio
import time
from functools import wraps

# ============================================================
# 0) 自己写的重试装饰器（只对"可重试异常"生效）
# ============================================================
RETRYABLE_EXCEPTIONS = (ConnectionError, TimeoutError, asyncio.TimeoutError)


def retry(times=2, delay=0.0, only=RETRYABLE_EXCEPTIONS):
    """times = 总尝试次数（含第一次）；only = 只有这些异常才重试"""
    def decorator(func):
        @wraps(func)                      # 保留原函数的 __name__ / __doc__
        async def wrapper(*args, **kwargs):
            for attempt in range(1, times + 1):
                try:
                    return await func(*args, **kwargs)
                except only as exc:        # 其它异常直接往外抛，不吞
                    if attempt < times:
                        print(f"  retry {attempt} ... {func.__name__} 失败({exc!r})，"
                              f"准备第 {attempt + 1} 次尝试")
                        if delay > 0:
                            await asyncio.sleep(delay)   # 退避，别打死下游
                    else:
                        raise            # 次数用尽，原样抛出（保留 traceback）
        return wrapper
    return decorator


# ============================================================
# 1) fake_llm：模拟耗时的异步 IO（比如调用大模型接口）
# ============================================================
async def fake_llm(name, delay, fail=False):
    print(f"[{name}] start")
    await asyncio.sleep(delay)             # 用 sleep 模拟"等待网络返回"
    if fail:
        raise ConnectionError(f"[{name}] 模拟网络抖动")
    print(f"[{name}] done")
    return f"{name} 的结果"


# 需要重试能力时套一层（也可以直接写 @retry(times=2) 在 def 上）
fake_llm_with_retry = retry(times=2)(fake_llm)


# 带 try/finally 清理的协程（第 4 题用）
async def worker_with_cleanup(name, delay):
    print(f"[{name}] start")
    try:
        await asyncio.sleep(delay)
        print(f"[{name}] done")            # 被取消时这行不会执行
        return f"{name} 的结果"
    finally:
        print(f"[{name}] 清理执行")         # 取消 / 异常 / 正常结束都会走这里


# 第一次失败、第二次成功的 flaky 版本（附加题用）
_CALLS = {}


@retry(times=2)
async def flaky_llm(name, delay=0.1):
    _CALLS[name] = _CALLS.get(name, 0) + 1
    print(f"[{name}] 第 {_CALLS[name]} 次调用 start")
    await asyncio.sleep(delay)
    if _CALLS[name] == 1:
        raise ConnectionError(f"[{name}] 第 1 次模拟失败")
    print(f"[{name}] done")
    return f"{name} 的结果"


def now():
    return time.perf_counter()             # 单调时钟，测耗时专用


# ============================================================
# 2) 顺序 await vs gather
# ============================================================
async def demo_sequential_vs_gather():
    print("\n===== 2) 顺序 await vs gather =====")

    t0 = now()
    await fake_llm("A", 0.5)
    await fake_llm("B", 0.5)
    await fake_llm("C", 0.5)
    print(f"顺序 await 总耗时: {now() - t0:.2f}s   # 0.5*3 ≈ 1.5s，串行")

    t0 = now()
    results = await asyncio.gather(
        fake_llm("A", 0.5),
        fake_llm("B", 0.5),
        fake_llm("C", 0.5),
    )
    print(f"gather 总耗时: {now() - t0:.2f}s   # ≈0.5s，三个并发")
    print("gather 结果（按传入顺序）:", results)


# ============================================================
# 3) wait_for 超时
# ============================================================
async def demo_timeout():
    print("\n===== 3) wait_for 超时 =====")
    t0 = now()
    try:
        await asyncio.wait_for(fake_llm("慢任务", 2.0), timeout=0.8)
    except asyncio.TimeoutError:
        print(f"捕获 TimeoutError: 任务超过 0.8s 未完成，耗时 {now() - t0:.2f}s")
    print("（上面的 fake_llm 没打印 done，说明它被取消 / 未正常完成）")


# ============================================================
# 4) create_task + cancel
# ============================================================
async def demo_cancel():
    print("\n===== 4) create_task + cancel =====")
    task = asyncio.create_task(worker_with_cleanup("可取消任务", 1.0))
    await asyncio.sleep(0.2)               # 让它先跑一会儿
    print("主协程: 调用 task.cancel()")
    task.cancel()                          # 只是"打个标记"，不会立刻停
    try:
        await task                         # 取消结果在 await 处抛出
    except asyncio.CancelledError:
        print("外层捕获 CancelledError: 任务已被取消")
    print("task.cancelled() =", task.cancelled(), ", task.done() =", task.done())


# ============================================================
# 5) gather 的两种异常行为
# ============================================================
async def demo_gather_exceptions():
    print("\n===== 5) gather 异常行为 =====")

    # 5.1 默认：第一个异常立刻向上抛，其它任务的结果拿不到
    try:
        await asyncio.gather(
            fake_llm("正常任务", 0.3),
            fake_llm("失败任务", 0.3, fail=True),
        )
    except ConnectionError as e:
        print(f"默认行为: gather 直接抛出 {e!r}（另一个任务的结果丢失）")

    # 5.2 return_exceptions=True：异常被"当返回值"放回结果列表
    results = await asyncio.gather(
        fake_llm("正常任务", 0.3),
        fake_llm("失败任务", 0.3, fail=True),
        return_exceptions=True,
    )
    for i, r in enumerate(results):
        if isinstance(r, Exception):
            print(f"return_exceptions=True: 第 {i} 个任务异常 -> {r!r}")
        else:
            print(f"return_exceptions=True: 第 {i} 个任务成功 -> {r}")


# ============================================================
# 6) Semaphore 限流
# ============================================================
async def demo_semaphore():
    print("\n===== 6) Semaphore(2) 限流 =====")
    sem = asyncio.Semaphore(2)             # 最多同时 2 个

    async def limited(name, delay=0.3):
        async with sem:                    # 拿不到许可就在这里排队
            print(f"[{name}] 进入临界区")
            await fake_llm(name, delay)
            print(f"[{name}] 离开临界区")

    t0 = now()
    await asyncio.gather(*(limited(f"T{i}", 0.3) for i in range(1, 5)))
    print(f"4 个 0.3s 任务、并发上限 2，总耗时: {now() - t0:.2f}s   # ≈0.6s（两批）")


# ============================================================
# 附加) 重试装饰器演示
# ============================================================
async def _raise_value_error():
    raise ValueError("业务参数错误，重试没用")


async def demo_retry():
    print("\n===== 附加) @retry(times=2) =====")

    # A：第一次失败、第二次成功
    r = await flaky_llm("flaky")
    print("重试后拿到结果:", r)

    # B：一直失败 -> 次数用尽后原样抛出
    try:
        await fake_llm_with_retry("一直失败", 0.1, fail=True)
    except ConnectionError as e:
        print(f"重试次数用尽，最终抛出: {e!r}")

    # C：不可重试异常，装饰器不拦截
    try:
        await retry(times=2)(lambda: _raise_value_error())()
    except ValueError as e:
        print(f"不可重试异常直接抛出: {e!r}")


async def main():
    await demo_sequential_vs_gather()
    await demo_timeout()
    await demo_cancel()
    await demo_gather_exceptions()
    await demo_semaphore()
    await demo_retry()


if __name__ == "__main__":
    asyncio.run(main())
