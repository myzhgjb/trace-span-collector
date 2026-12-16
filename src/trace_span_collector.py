"""trace-span-collector — 零依赖的 Agent 执行链路追踪采集器.

记录嵌套 span（trace/span/parent、起止时间、状态、标签、事件），支持
上下文管理器自动计时、按服务聚合统计（p50/p95/错误率）、slow span 定位
与 ASCII 瀑布图渲染。仿 OpenTelemetry 心智模型，纯标准库实现。

设计灵感来自 LangSmith tracing、VoltAgent（HN 上的 observability-first
框架）与 OpenTelemetry，但完全独立重写，可离线运行。
"""
from __future__ import annotations

import contextlib
import json
import statistics
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterator, List, Optional


class SpanStatus(Enum):
    OK = "ok"
    ERROR = "error"
    RUNNING = "running"


@dataclass
class Event:
    name: str
    timestamp: float
    attrs: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "t": round(self.timestamp, 3),
                "attrs": self.attrs}


@dataclass
class Span:
    """一段有起止的执行区间。"""

    name: str
    trace_id: str
    span_id: str
    parent_id: Optional[str]
    start: float
    end: Optional[float] = None
    status: SpanStatus = SpanStatus.RUNNING
    tags: Dict[str, str] = field(default_factory=dict)
    events: List[Event] = field(default_factory=list)
    error: str = ""

    @property
    def duration_ms(self) -> float:
        if self.end is None:
            return 0.0
        return (self.end - self.start) * 1000

    def finish(self, status: SpanStatus = SpanStatus.OK,
               error: str = "") -> None:
        self.end = time.time()
        self.status = status
        self.error = error

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name, "trace_id": self.trace_id,
            "span_id": self.span_id, "parent_id": self.parent_id,
            "start": round(self.start, 3),
            "duration_ms": round(self.duration_ms, 2),
            "status": self.status.value, "tags": self.tags,
            "events": [e.to_dict() for e in self.events],
            "error": self.error,
        }


class TraceContext:
    """ trace 上下文：维护当前活跃 span 栈（线程局部）。"""

    def __init__(self) -> None:
        self._local = threading.local()

    @property
    def stack(self) -> List[Span]:
        if not hasattr(self._local, "stack"):
            self._local.stack = []
        return self._local.stack

    def current(self) -> Optional[Span]:
        stack = self.stack
        return stack[-1] if stack else None

    def push(self, span: Span) -> None:
        self.stack.append(span)

    def pop(self) -> Optional[Span]:
        return self.stack.pop() if self.stack else None


class SpanCollector:
    """采集器：创建 span、记录事件、查询与统计。"""

    def __init__(self, service_name: str = "agent") -> None:
        self.service_name = service_name
        self.spans: List[Span] = []
        self.context = TraceContext()
        self.traces: Dict[str, List[str]] = {}
        self._lock = threading.Lock()

    def start_span(self, name: str, tags: Optional[Dict[str, str]] = None,
                   trace_id: Optional[str] = None) -> Span:
        parent = self.context.current()
        tid = trace_id or (parent.trace_id if parent else uuid.uuid4().hex[:16])
        span = Span(
            name=name, trace_id=tid,
            span_id=uuid.uuid4().hex[:12],
            parent_id=parent.span_id if parent else None,
            start=time.time(), tags=dict(tags or {}),
        )
        with self._lock:
            self.spans.append(span)
            self.traces.setdefault(tid, []).append(span.span_id)
        self.context.push(span)
        return span

    def end_span(self, span: Span, status: SpanStatus = SpanStatus.OK,
                 error: str = "") -> None:
        span.finish(status, error)
        top = self.context.current()
        if top is span:
            self.context.pop()

    @contextlib.contextmanager
    def span(self, name: str, tags: Optional[Dict[str, str]] = None,
             trace_id: Optional[str] = None) -> Iterator[Span]:
        s = self.start_span(name, tags, trace_id)
        try:
            yield s
        except Exception as exc:
            self.end_span(s, SpanStatus.ERROR, f"{type(exc).__name__}: {exc}")
            raise
        else:
            self.end_span(s)

    def add_event(self, name: str, attrs: Optional[Dict[str, Any]] = None) -> None:
        cur = self.context.current()
        if cur is not None:
            cur.events.append(Event(name, time.time(), dict(attrs or {})))

    def get_trace(self, trace_id: str) -> List[Span]:
        ids = set(self.traces.get(trace_id, []))
        return [s for s in self.spans if s.span_id in ids]

    def children_of(self, span_id: str) -> List[Span]:
        return [s for s in self.spans if s.parent_id == span_id]

    def roots(self, trace_id: str) -> List[Span]:
        return [s for s in self.get_trace(trace_id) if s.parent_id is None]

    def slowest(self, n: int = 5) -> List[Span]:
        return sorted(self.spans, key=lambda s: -s.duration_ms)[:n]

    def errors(self) -> List[Span]:
        return [s for s in self.spans if s.status == SpanStatus.ERROR]

    def stats(self, trace_id: Optional[str] = None) -> Dict[str, Any]:
        """按 span 名聚合：次数、平均/p50/p95 耗时、错误率。"""
        pool = self.get_trace(trace_id) if trace_id else self.spans
        by_name: Dict[str, List[Span]] = {}
        for s in pool:
            by_name.setdefault(s.name, []).append(s)
        result: Dict[str, Any] = {}
        for name, items in by_name.items():
            durs = [s.duration_ms for s in items]
            errs = sum(1 for s in items if s.status == SpanStatus.ERROR)
            result[name] = {
                "count": len(items),
                "avg_ms": round(statistics.mean(durs), 2),
                "p50_ms": round(statistics.median(durs), 2),
                "p95_ms": round(self._percentile(durs, 0.95), 2),
                "error_rate": round(errs / len(items), 4),
            }
        return result

    @staticmethod
    def _percentile(values: List[float], q: float) -> float:
        if not values:
            return 0.0
        sv = sorted(values)
        idx = min(len(sv) - 1, int(round((len(sv) - 1) * q)))
        return sv[idx]

    def critical_path_ms(self, trace_id: str) -> float:
        """关键路径：从根 span 到最深叶子链上耗时之和。"""
        roots = self.roots(trace_id)
        if not roots:
            return 0.0

        def depth(s: Span) -> float:
            kids = self.children_of(s.span_id)
            return s.duration_ms + (max((depth(k) for k in kids), default=0.0))

        return round(max(depth(r) for r in roots), 2)

    def render_waterfall(self, trace_id: str) -> str:
        """ASCII 瀑布图：按 start 排序，缩进表示层级，长度表示耗时。"""
        spans = sorted(self.get_trace(trace_id), key=lambda s: s.start)
        if not spans:
            return "(空 trace)"
        base = min(s.start for s in spans)
        span_range = max((s.end or s.start) - base for s in spans) or 1.0
        depth_map = self._depths(spans)
        width = 40
        lines = []
        for s in spans:
            d = depth_map.get(s.span_id, 0)
            offset = int((s.start - base) / span_range * width)
            length = max(1, int(s.duration_ms / 1000 / span_range * width))
            marker = "E" if s.status == SpanStatus.ERROR else "#"
            bar = " " * offset + marker * length
            icon = "✗" if s.status == SpanStatus.ERROR else "·"
            lines.append(f"{icon} {'  ' * d}{s.name:<20} |{bar:<{width}}| "
                         f"{s.duration_ms:6.1f}ms")
        return "\n".join(lines)

    def _depths(self, spans: List[Span]) -> Dict[str, int]:
        by_id = {s.span_id: s for s in spans}

        def depth(s: Span) -> int:
            d = 0
            cur = s
            seen = set()
            while cur.parent_id and cur.parent_id in by_id and cur.span_id not in seen:
                seen.add(cur.span_id)
                cur = by_id[cur.parent_id]
                d += 1
            return d

        return {s.span_id: depth(s) for s in spans}

    def export_json(self) -> str:
        return json.dumps(
            {"service": self.service_name,
             "spans": [s.to_dict() for s in self.spans]},
            ensure_ascii=False, indent=2,
        )

    def clear(self) -> None:
        with self._lock:
            self.spans.clear()
            self.traces.clear()
            self.context = TraceContext()


def simulate_agent_run(collector: SpanCollector) -> str:
    """模拟一次 agent 运行：plan → 多次 LLM/tool 调用 → synthesize。"""
    trace_id = uuid.uuid4().hex[:16]
    with collector.span("agent.run", {"agent": "researcher"}, trace_id):
        with collector.span("plan", {"phase": "planning"}):
            time.sleep(0.005)
            collector.add_event("plan_created", {"steps": 3})
        with collector.span("retrieve", {"phase": "tool"}):
            for i in range(3):
                with collector.span(f"search.q{i}", {"tool": "search"}):
                    time.sleep(0.003 * (i + 1))
        with collector.span("llm.complete", {"model": "gpt-x"}):
            time.sleep(0.012)
            collector.add_event("tokens", {"in": 1200, "out": 340})
        with collector.span("tool.broken", {"tool": "fetch"}):
            time.sleep(0.002)
            raise RuntimeError("connection reset")
    return trace_id


def main() -> None:
    print("=" * 62)
    print("Trace Span Collector · Demo")
    print("=" * 62)
    c = SpanCollector("demo-agent")
    try:
        tid = simulate_agent_run(c)
    except RuntimeError:
        tid = c.traces and next(iter(c.traces)) or ""
    print(f"\n采集 span 数: {len(c.spans)}  trace: {tid}")
    print("\n--- 瀑布图 ---")
    print(c.render_waterfall(tid))
    print("\n--- 聚合统计 ---")
    print(json.dumps(c.stats(tid), ensure_ascii=False, indent=2))
    print("\n--- 错误 span ---")
    for s in c.errors():
        print(f"  {s.name}: {s.error}")
    print("\n--- Top 3 慢 span ---")
    for s in c.slowest(3):
        print(f"  {s.name:<20} {s.duration_ms:7.2f} ms")
    print(f"\n--- 关键路径 --- {c.critical_path_ms(tid):.2f} ms")
    print("\n--- 事件示例 ---")
    for s in c.spans:
        for e in s.events:
            print(f"  {s.name} -> {e.name} {e.attrs}")


if __name__ == "__main__":
    main()
