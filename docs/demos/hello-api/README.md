# Demo — `hello-api`

> 一个最小、可复现的端到端真 LLM 演示：从一段自然语言需求，到 9 Gate 全过的
> Spec / 代码 / 测试 / 审查 / 交付报告。

## 运行信息

| 维度 | 值 |
|---|---|
| 运行模式 | `real`（真 DeepSeek LLM） |
| 日期 | 2026-05-04 |
| 任务 ID | `019df305-ba01-7c83-bfcc-b8a58cb4e01c` |
| 总耗时 | **1 分 40 秒**（wall-clock） |
| LLM 调用次数 | 7（Planner / Architect / Generator / CodeReviewer / SecurityReviewer / QA / Observer 各 1 次） |
| tokens_in | 13 023 |
| tokens_out | 5 043 |
| **总成本** | **$0.0047**（约 ¥0.034） |
| 预算 | $0.50（使用 0.9%） |
| Gate 一次通过？ | ✅ 是 —— 无 rewind / 无 Debugger 触发 |

## 成本分布（按 Agent）

| Agent | Gate | 模型 | tier | 成本 |
|---|---|---|---|---:|
| Planner | G1_Plan | `deepseek-v4-flash` | small | $0.0003 |
| **Architect** | **G2_Arch** | **`deepseek-v4-pro`** | **large** | **$0.0023** |
| Generator | G3_Gen | `deepseek-v4-flash` | medium | $0.0004 |
| CodeReviewer | G5_Review | `deepseek-v4-flash` | small | $0.0004 |
| SecurityReviewer | G6_Security | `deepseek-v4-flash` | small | $0.0003 |
| QA | G7_Test | `deepseek-v4-flash` | medium | $0.0006 |
| Observer | G8_Deliver | `deepseek-v4-flash` | small | $0.0005 |

> Architect 占总成本 ~49%，符合设计预期（Architect 要在 large tier 上做多 FR 推理 + 可行性裁决）。

## 目录

- [`requirement.txt`](requirement.txt) — 提交给 Planner 的需求原文
- [`report.md`](report.md) — 完整任务报告（由 `scripts/gen_task_report.py` 生成）
- `artifacts/` — 9 Gate 落盘的全部产物
  - `taskcard.json` — Planner 产物
  - `spec.md` / `interfaces.yaml` / `feasibility.md` — Architect 产物（FR-01-hello 合同）
  - `src/*.py` / `tests/*.py` — Generator 产物（真 Python 代码 + pytest 用例）
  - `review_report.md` — CodeReviewer 产物
  - `review_report_security.md` — SecurityReviewer 产物
  - `build_report.json` / `test_report.md` / `coverage_report.json` — QA 产物（真跑 pytest）
  - `delivery_report.md` / `CHANGES.md` — Observer 产物

## 如何自己复现

```bash
# 1. 配置 DeepSeek Key
cp .env.local.example .env.local
# 编辑 .env.local 填入 DEEPSEEK_API_KEY

# 2. 跑一遍（需求文件内容见本目录 requirement.txt）
make demo-real REQ=tmp/requirement/hello-api.txt

# 3. 报告会生成到 docs/demos/real-<task_id>.md
```

> 如果你只想验证骨架不花钱：
> ```bash
> make demo-stub
> ```

## 看点

1. **真实 LLM 输出**：查看 `artifacts/spec.md` 的 FR-01-hello（非 Stub 的 FR-99-hello），
   postconditions 是 DeepSeek 基于 requirement.txt 真实推理的结果
2. **代码真实可运行**：`artifacts/src/*_hello.py` 是 LLM 生成的真 Python；
   `artifacts/tests/*_test_hello.py` 已被 QA Agent 实际执行（见 `test_report.md`）
3. **事件流完整**：`report.md` 的「9 Gate 执行轨迹」一行一行精确到秒
4. **成本可审计**：每次 LLM 调用都写到 `llm_calls` 表，报告的「LLM 调用明细」表直接从 DB 聚合
