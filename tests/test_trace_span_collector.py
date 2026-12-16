"""trace-span-collector 的 unittest 测试。"""
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trace_span_collector import (
    Event, Span, SpanCollector, SpanStatus, TraceContext, simulate_agent_run,
)


class TestSpan(unittest.TestCase):
    def test_duration(self):
        s = Span("a", "t", "s", None, time.time())
        s.finish()
        self.assertGreaterEqual(s.duration_ms, 0)

    def test_running_duration_zero(self):
        s = Span("a", "t", "s", None, time.time())
        self.assertEqual(s.duration_ms, 0.0)
        self.assertEqual(s.status, SpanStatus.RUNNING)

    def test_to_dict(self):
        s = Span("a", "t", "s", None, 1.0)
        s.finish(SpanStatus.ERROR, "boom")
        d = s.to_dict()
        self.assertEqual(d["status"], "error")
        self.assertEqual(d["error"], "boom")
        self.assertEqual(d["span_id"], "s")


class TestCollector(unittest.TestCase):
    def test_nested_spans(self):
        c = SpanCollector()
        with c.span("root", trace_id="t1") as root:
            with c.span("child") as child:
                self.assertEqual(child.parent_id, root.span_id)
                self.assertEqual(child.trace_id, "t1")
        self.assertEqual(len(c.spans), 2)
        self.assertIsNone(c.context.current())

    def test_sibling_spans(self):
        c = SpanCollector()
        with c.span("root", trace_id="t") as root:
            with c.span("a"):
                pass
            with c.span("b"):
                pass
        kids = c.children_of(root.span_id)
        self.assertEqual(len(kids), 2)

    def test_exception_marks_error(self):
        c = SpanCollector()
        with self.assertRaises(ValueError):
            with c.span("bad", trace_id="t"):
                raise ValueError("oops")
        errs = c.errors()
        self.assertEqual(len(errs), 1)
        self.assertIn("oops", errs[0].error)
        self.assertEqual(errs[0].status, SpanStatus.ERROR)

    def test_context_pops_after_error(self):
        c = SpanCollector()
        try:
            with c.span("bad"):
                raise RuntimeError("x")
        except RuntimeError:
            pass
        self.assertIsNone(c.context.current())

    def test_events(self):
        c = SpanCollector()
        with c.span("root"):
            c.add_event("tick", {"n": 1})
        self.assertEqual(len(c.spans[0].events), 1)
        self.assertEqual(c.spans[0].events[0].attrs["n"], 1)

    def test_stats_aggregation(self):
        c = SpanCollector()
        for _ in range(3):
            with c.span("op", trace_id="t"):
                time.sleep(0.001)
        st = c.stats("t")
        self.assertEqual(st["op"]["count"], 3)
        self.assertIn("p95_ms", st["op"])
        self.assertEqual(st["op"]["error_rate"], 0.0)

    def test_percentile(self):
        self.assertEqual(SpanCollector._percentile([1, 2, 3, 4, 5], 0.5), 3)
        self.assertEqual(SpanCollector._percentile([], 0.95), 0.0)

    def test_slowest(self):
        c = SpanCollector()
        for i, d in enumerate([0.005, 0.001, 0.003]):
            with c.span(f"s{i}"):
                time.sleep(d)
        slow = c.slowest(2)
        self.assertEqual(len(slow), 2)
        self.assertGreaterEqual(slow[0].duration_ms, slow[1].duration_ms)

    def test_get_trace_and_roots(self):
        c = SpanCollector()
        with c.span("r1", trace_id="t1"):
            with c.span("c1"):
                pass
        with c.span("r2", trace_id="t2"):
            pass
        self.assertEqual(len(c.get_trace("t1")), 2)
        self.assertEqual(len(c.get_trace("t2")), 1)
        self.assertEqual(len(c.roots("t1")), 1)

    def test_waterfall(self):
        c = SpanCollector()
        with c.span("root", trace_id="t"):
            with c.span("child"):
                pass
        wf = c.render_waterfall("t")
        self.assertIn("root", wf)
        self.assertIn("child", wf)
        self.assertEqual(c.render_waterfall("missing"), "(空 trace)")

    def test_critical_path(self):
        c = SpanCollector()
        with c.span("root", trace_id="t"):
            with c.span("child"):
                time.sleep(0.002)
        cp = c.critical_path_ms("t")
        self.assertGreater(cp, 0)
        self.assertEqual(c.critical_path_ms("none"), 0.0)

    def test_export_trace_json(self):
        c = SpanCollector()
        with c.span("root", trace_id="t"):
            pass
        spans = [s.to_dict() for s in c.spans]
        data = json.dumps(spans, ensure_ascii=False)
        self.assertIn("root", data)

    def test_demo_simulation(self):
        c = SpanCollector()
        try:
            simulate_agent_run(c)
        except Exception:
            pass
        self.assertGreaterEqual(len(c.spans), 5)
        self.assertGreaterEqual(len(c.errors()), 1)


if __name__ == "__main__":
    unittest.main()
