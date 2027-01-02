"""Bounded DAG scheduler. Workers never share the request transaction."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from time import monotonic
from math import isfinite
from typing import Callable

from .tool_gateway import READ_ONLY

# Separate from the deadline/retry executor used by the tool gateway.
_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="guide-dag")


@dataclass(frozen=True)
class Node:
    key: str
    tool: str
    args: dict
    after: tuple[str, ...] = ()
    preferences: tuple = ()
    # Only trusted code may bind outputs. Model-supplied values are always data.
    bind: Callable | None = None


@dataclass
class Result:
    data: dict = field(default_factory=dict)
    error: str = ""
    events: list = field(default_factory=list)
    elapsed_ms: int = 0


def validate_graph(nodes):
    graph = {n.key: set(n.after) for n in nodes}
    if len(nodes) > 32 or len(graph) != len(nodes) or not all(graph):
        raise ValueError("invalid_nodes")
    if any(not READ_ONLY.get(n.tool) for n in nodes):
        raise ValueError("write_not_allowed")
    if any(not deps.issubset(graph) for deps in graph.values()):
        raise ValueError("missing_dependency")
    while graph:
        ready = {key for key, deps in graph.items() if not deps}
        if not ready:
            raise ValueError("cyclic_dependency")
        graph = {key: deps - ready for key, deps in graph.items() if key not in ready}


def run(nodes, execute, *, check=lambda: None, workers=4, timeout=30):
    nodes = list(nodes)
    validate_graph(nodes)
    if (
        type(workers) is not int
        or not 1 <= workers <= 6
        or not isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("invalid_limits")
    deadline = monotonic() + timeout
    pending = {n.key: n for n in nodes}
    running = {}
    done = {}

    def invoke(node, inputs):
        started = monotonic()
        if started >= deadline:
            return Result(error="deadline")
        try:
            args = node.bind(inputs) if node.bind else node.args
            result = Result(error="no_input") if args is None else execute(node, args)
        except Exception as exc:
            result = Result(error=type(exc).__name__)
        result.elapsed_ms = round((monotonic() - started) * 1000)
        return result

    try:
        while running or pending:
            check()
            if monotonic() >= deadline:
                for n in [*pending.values(), *running.values()]:
                    done[n.key] = Result(error="deadline")
                break
            for key, node in list(pending.items()):
                if len(running) >= workers:
                    break
                if not all(d in done for d in node.after):
                    continue
                del pending[key]
                if any(done[d].error for d in node.after):
                    done[key] = Result(error="dependency_failed")
                    continue
                inputs = {d: done[d].data for d in node.after}
                running[_pool.submit(invoke, node, inputs)] = node
            if running:
                finished, _ = wait(
                    running,
                    timeout=max(0, min(0.05, deadline - monotonic())),
                    return_when=FIRST_COMPLETED,
                )
                for future in finished:
                    node = running.pop(future)
                    done[node.key] = (
                        future.result()
                        if monotonic() < deadline
                        else Result(error="deadline")
                    )
        check()
        return {n.key: done[n.key] for n in nodes}
    finally:
        # Running calls have their own sessions and no permission to commit.
        for future in running:
            future.cancel()
