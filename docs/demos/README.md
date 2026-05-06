# Demos Index

每个 demo 是一次完整的端到端运行快照：需求原文 → artifacts → 聚合报告。

| Demo | 模式 | 任务规模 | 耗时 | 成本 | 说明 |
|---|---|---|---|---:|---|
| [hello-api/](hello-api/README.md) | real | 单端点（POST /api/v1/hello） | 1m40s | $0.0047 | 首个真 LLM 端到端示例，Gate 一次通过 |

## 如何新增一个 demo

1. 准备需求文件：`tmp/requirement/<name>.txt`
2. 跑一遍真 LLM：
   ```bash
   make demo-real REQ=tmp/requirement/<name>.txt
   ```
3. 归档到 `docs/demos/<name>/`：
   ```bash
   TASK_ID=<刚跑出来的任务 ID>
   mkdir -p docs/demos/<name>/artifacts
   cp -r artifacts/$TASK_ID/* docs/demos/<name>/artifacts/
   mv docs/demos/real-$TASK_ID.md docs/demos/<name>/report.md
   cp tmp/requirement/<name>.txt docs/demos/<name>/requirement.txt
   ```
4. 参考 [`hello-api/README.md`](hello-api/README.md) 写一页索引
5. 更新本 README 的表格
