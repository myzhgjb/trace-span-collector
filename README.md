# trace-span-collector

零依赖的 Agent 执行链路追踪采集器：记录嵌套 span（trace/span/parent、起止时间、状态、标签、事件），按服务聚合统计 p50/p95/错误率，定位慢 span，渲染 ASCII 瀑布图。仿 OpenTelemetry 心智模型。

## 1. 项目介绍

Agent 一次运行会触发多次 LLM 调用、工具调用和内部步骤，出问题时难以定位是哪一环慢、哪一环错。分布式追踪用 span 树还原执行过程。本项目独立重写核心采集与可视化链路，纯 Python 标准库、可离线、无需后端。

参考项目与出处：

- VoltAgent/voltagent — https://github.com/VoltAgent/voltagent （Hacker News 展示的 observability-first TS agent 框架）
- langchain-ai/langsmith-sdk — https://github.com/langchain-ai/langsmith-sdk （LLM 应用 tracing 与评估平台）
- open-telemetry/opentelemetry-python — https://github.com/open-telemetry/opentelemetry-python （span/trace 标准模型）

来源渠道：Hacker News（Show HN: VoltAgent）、GitHub。

## 2. 核心架构

```
TraceContext (threading.local 栈)  维护当前活跃 span
SpanCollector
   ├─ span() 上下文管理器 → start_span 自动挂 parent → end_span 自动计时
   │                       异常时标记 ERROR 并记录 error 文本
   ├─ add_event()         给当前 span 打点（如 tokens/步骤数）
   ├─ get_trace/children/roots   按 trace_id 查询 span 树
   ├─ stats()             按名聚合 count/avg/p50/p95/error_rate
   ├─ slowest()/errors()  慢 span 与错误 span 定位
   ├─ critical_path_ms()  根到最深叶的耗时链
   └─ render_waterfall()  ASCII 瀑布图（缩进=层级，长度=耗时）
Span   name/trace_id/span_id/parent_id/start/end/status/tags/events
```

设计取舍：用 `threading.local` 存 span 栈，天然支持并发而不串 trace；异常经上下文管理器自动标记 ERROR，无需调用方手动收尾；p95 用最近邻秩而非插值，实现简单。无采样、无导出后端，适合本地调试与教学。

## 3. 目录结构

```
trace-span-collector/
├── src/trace_span_collector.py     # 核心实现（305 行）
├── tests/
│   ├── test_trace_span_collector.py # 16 项 unittest 断言
│   └── make_screenshots.py
├── screenshots/
│   ├── 01-demo.png
│   └── 02-tests.png
├── README.md
└── .gitignore
```

## 4. 运行过程（真实实测输出）

```bash
$ python -m unittest discover -s tests
................
----------------------------------------------------------------------
Ran 16 tests in 0.059s

OK
```

```bash
$ python src/trace_span_collector.py
==============================================================
Trace Span Collector · Demo
==============================================================

采集 span 数: 8  trace: eabda2757ebf440c

--- 瀑布图 ---
✗ agent.run            |EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE|   40.1ms
·   plan                 |#####                                   |    5.3ms
·   retrieve             |     ###################                |   19.6ms
·     search.q0            |     ###                                |    3.4ms
·     search.q1            |        ######                          |    6.6ms
·     search.q2            |               #########                |    9.5ms
·   llm.complete         |                        ############    |   12.6ms
✗   tool.broken          |                                     EE |    2.4ms

--- 汇总 --- 错误 span=1, 关键路径 ≈ 42 ms
```

## 5. 截图说明

- `screenshots/01-demo.png`：demo 实跑，展示 8 个 span 的瀑布图、聚合统计、错误 span、慢 span 与关键路径。
- `screenshots/02-tests.png`：unittest 真实输出，16 项断言通过。
- 中文用 `C:/Windows/Fonts/msyh.ttc` 微软雅黑渲染。

## 6. 与参考项目的差距

- OpenTelemetry 支持跨进程传播、采样、OTLP 导出；本项目仅单进程内存采集。
- LangSmith 有远程后端、UI 与评估能力；本项目只有 ASCII 可视化与 JSON 导出。
- 无采样策略，高频调用下内存会增长；无 span link / baggage 等高级语义。
- 未来可加：OTLP/JSON 文件导出、采样器、跨进程 trace 传播、Flask/FastAPI 中间件。

## 许可

MIT License.
