# 08 —— LLM 接入指南

> 适用读者：希望让 Harness Engineering 用**真实 LLM** 跑通 9 Gate 的任何人。
>
> 本文只讲「怎么接通」「钱花在哪」「出错了怎么降级」三件事。
> 如果你只是想验证骨架，请看 README 的 **Stub Quickstart**，完全不需要读本文。

---

## 1. Provider 选型说明

| 维度 | 当前实现 |
|---|---|
| 默认 Provider | **DeepSeek**（走 OpenAI 兼容端点） |
| 客户端 | `litellm`，`custom_llm_provider=openai` |
| 默认 small / medium 档 | `deepseek-v4-flash` |
| 默认 large 档 | `deepseek-v4-pro` |
| 结构化输出 | `response_format={"type":"json_object"}` + pydantic 校验 + schema 失败重试 1 次 |
| 瞬态错误重试 | tenacity 指数退避，最多 3 次（只重试 RateLimit / Timeout） |

> 代码层 **只依赖 OpenAI 兼容协议**（`api_base + api_key + custom_llm_provider=openai`），
> 理论上可无缝替换为任何 OpenAI 兼容 Provider（智谱、Kimi、Qwen、OpenRouter、本地 vLLM 等）。
> 替换方式见 §7。

---

## 2. 申请 DeepSeek Key

1. 打开 https://platform.deepseek.com/api_keys
2. 注册并完成实名；**先充值**（不充值调用会 402）—— 建议首次 ¥20 足够跑数十次端到端 demo
3. 创建 Key，形如 `sk-xxxxxxxxxxxxxxxxxxxxxxxx`
4. 拷贝备用 —— Key 不会二次可见

---

## 3. 配置 Key（仓库约定）

### 3.1 推荐方式：`.env.local`

```bash
cp .env.local.example .env.local
# 编辑 .env.local：
#   DEEPSEEK_API_KEY=sk-你的真实Key
```

- CLI 启动时 `src/harness/cli/app.py._load_dotenv_local()` 会自动加载
- `.env.local` 已在仓库根 `.gitignore` 中屏蔽，**不会进 git**

### 3.2 备选：Shell 环境变量

```bash
export DEEPSEEK_API_KEY=sk-你的Key
```

### 3.3 绝对禁止：硬编码到 `config/models.yaml`

- 本文件会进 git。`endpoint.api_key` 字段必须保持 `null`（或写 `${VAR}` 占位）
- 如果你不小心提交了真实 Key，请**立刻**去 DeepSeek 后台 revoke 并换一把，
  然后用 `git filter-repo` 或 `bfg` 从历史中清除（单改最新 commit 不够）

### 3.4 单 Agent LLM 开关

```yaml
# config/agents.yaml
llm_enabled:
  Planner: true          # 这 8 个 Agent 默认全部 true
  Architect: true
  Generator: true
  CodeReviewer: true
  SecurityReviewer: true
  QA: true
  Debugger: true
  Observer: true
```

环境变量可单 Agent 临时覆盖（优先级最高）：

```bash
HARNESS_LLM_AGENT_GENERATOR=off     # 让 Generator 走 Stub，其它仍走 LLM
HARNESS_LLM_AGENT_PLANNER=on        # 强制开启（即使 yaml 为 false）
```

---

## 4. 预算与成本

### 4.1 官方价格（2025 Q1，见 `config/models.yaml`）

| tier | 模型 | 输入（未命中缓存） | 输入（缓存命中） | 输出 |
|---|---|---|---|---|
| small / medium | `deepseek-v4-flash` | $0.139 / 1M | $0.00278 / 1M | $0.278 / 1M |
| large | `deepseek-v4-pro` | $0.417 / 1M | $0.00347 / 1M | $0.833 / 1M |

> 🪙 **DeepSeek 输入缓存**：只要同 prompt 2~10 分钟内被第二次发送，命中部分按 1/50 的价格计费。
> 本项目开启了 prompt 级 SQLite 缓存（7 天 TTL），再加上 DeepSeek 自己的输入缓存，重复跑成本可压到极低。

### 4.2 预算三道闸

配置在 `config/models.yaml` 的 `task_budget`：

```yaml
task_budget:
  default_usd: 0.50          # 单任务默认预算（env HARNESS_TASK_BUDGET_USD 可覆盖）
  soft_warn_ratio: 0.70      # 70% 软警戒：stderr 黄色告警 + 落 budget_warning 事件
  hard_suspend_ratio: 1.00   # 100% 硬熔断：抛 BudgetExceededError 终止任务
  kill_ratio: 1.50           # 150% kill：预留接口（当前与硬熔断同触发）
```

**关键语义**：

- 预算硬熔断 **不受 `fallback=stub` 影响** —— 超预算后绝不退回 Stub 继续烧钱
- 硬熔断异常由 `BaseAgent.run` 放行向上冒泡到 Orchestrator，写 `task_final(status=FAILED)`
- 单任务预算也可写到 `tasks.budget_usd`（优先级高于全局默认），后续可从 CLI 设置

### 4.3 典型成本实测

以仓库内 [`docs/demos/hello-api/`](demos/hello-api/README.md) 为参考点：

| 场景 | tokens_in | tokens_out | 成本 | 耗时 |
|---|---:|---:|---:|---:|
| `hello-api` 单端点 demo（冷启动、无缓存） | 13 023 | 5 043 | **$0.0047** | 1m40s |

成本分布（按 Agent）：

| Agent | tier | tokens_in | tokens_out | 成本 | 占比 |
|---|---|---:|---:|---:|---:|
| Planner | small | 723 | 669 | $0.0003 | 6% |
| **Architect** | **large** | 2 472 | 1 526 | **$0.0023** | **49%** |
| Generator | medium | 1 300 | 953 | $0.0004 | 9% |
| CodeReviewer | small | 1 675 | 487 | $0.0004 | 9% |
| SecurityReviewer | small | 1 699 | 170 | $0.0003 | 6% |
| QA | medium | 2 141 | 944 | $0.0006 | 13% |
| Observer | small | 3 013 | 294 | $0.0005 | 11% |

外推（不命中缓存、一次通过、无 Debugger 触发）：

| 场景 | 估算成本 |
|---|---:|
| 单端点简单 API | ~ $0.005 |
| 5 FR 的中等 API（Architect 推理成本线性增长） | ~ $0.02 – $0.05 |
| 含 FR 冲突 / 触发 Debugger 回退的复杂需求 | ~ $0.05 – $0.20 |

> ⚠️  以上为**不命中缓存**的保守估算。第二次跑同一需求（Prompt 命中 SQLite 缓存 + DeepSeek 输入缓存）
> 通常降到原价的 1/5 ~ 1/10。首次充值 ¥20 ≈ $2.78，可支撑约 **500 次 hello-api 级别 demo**
> 或 **50 次复杂需求**。

---

## 5. Fallback 策略

环境变量 `HARNESS_LLM_FALLBACK`（优先级高于 `config/models.yaml` 的 `fallback_mode.default`）：

| 值 | 语义 | 推荐场景 |
|---|---|---|
| `stub`（默认） | LLM 调用失败时，退回 Agent Stub 实现。任务能走完，但产物是模板化兜底 | 个人开发、探索期、预算低 |
| `strict` | LLM 调用失败直接 `LLMFallbackDisabled`，任务 FAIL | 正式验收、要真实证明 LLM 可用、CI 真调用 |

**无论哪种模式，以下情况都会向上抛，不降级**：
- 预算硬熔断（`BudgetExceededError`）
- 缓存内容与 schema 不兼容时会丢弃缓存重试，而不是降级

---

## 6. 缓存

- 后端：`sqlite`（单机），代码在 `src/harness/llm/cache.py`
- key = `sha256(model | system | user | temperature | schema_name)`
- TTL：7 天
- 一键关闭：`HARNESS_LLM_CACHE=off`

**什么时候应该关缓存**：
- 写 prompt 实验时（避免老结果挡视线）
- 真实验收跑 —— 要证明冷启动下的稳定性

---

## 7. 切换到其它 Provider

`config/models.yaml` 改三行即可：

```yaml
provider: kimi               # 或 zhipu / qwen / openrouter / vllm-local
endpoint:
  base_url: "https://api.moonshot.cn/v1"    # 或你目标 Provider 的 OpenAI 兼容端点
  api_key_env: KIMI_API_KEY                  # .env.local 里加上 KIMI_API_KEY=xxx
  custom_llm_provider: openai

tiers:
  small:
    primary: "moonshot-v1-8k"
    price_in_per_mtok: 1.67     # 按目标 Provider 官方价改
    price_out_per_mtok: 1.67
    ...
```

⚠️ 注意事项：

1. 非 DeepSeek Provider 通常没有 `prompt_cache_hit_tokens` 字段 → `price_in_cached_per_mtok` 形同虚设，全量按 miss 价计费（这是代码 `compute_usd` 的向后兼容分支）
2. 非 DeepSeek Provider 可能不支持 `response_format={"type":"json_object"}`，schema 校验失败率会上升；`client.py` 已做 "带错重问 1 次" 的兜底，但若仍失败会抛 `SchemaViolationError`
3. 如果目标 Provider 完全不走 OpenAI 兼容协议，需要改 `custom_llm_provider` 并可能要改 `client.py._one_shot` 的 `completion_kwargs`

---

## 8. 运行时排查

### 8.1 看真实调用是否成功

```bash
he task show <task_id>
#   llm_calls     : 18        ← 真调用次数
#   tokens_in     : 42381
#   tokens_out    : 18923
#   cache_hits    : 5         ← 5 次缓存命中，省下真钱
#   used_usd      : $0.0281
#   budget_usd    : $0.5000
#   usage_ratio   : 5.6%
```

### 8.2 看每次调用详情（直接查 SQLite）

```bash
sqlite3 var/harness.db 'SELECT agent, model, tokens_in, tokens_out, usd, cache_hit, status
                        FROM llm_calls WHERE task_id = "<task_id>" ORDER BY id;'
```

### 8.3 软警戒与硬熔断事件

```bash
he task events <task_id> -k budget_warning,budget_exceeded -p
```

### 8.4 常见错误

| 现象 | 原因 | 对策 |
|---|---|---|
| `AuthenticationError` / `401` | Key 错 / 未加载 | 确认 `.env.local` 存在且在仓库根；或 `echo $DEEPSEEK_API_KEY` 验证 |
| `InsufficientBalance` / `402` | DeepSeek 账户余额不足 | 去官网充值 |
| `SchemaViolationError` | LLM 输出 JSON 格式始终不对（重试 1 次后仍失败） | 通常是 prompt 质量问题；临时对策是把该 Agent 改 Stub |
| `BudgetExceededError` | 任务预算击穿 | 提高 `HARNESS_TASK_BUDGET_USD`；或优化 prompt 压缩 token |
| `LLMFallbackDisabled` | 设了 `HARNESS_LLM_FALLBACK=strict` 且 LLM 调用失败 | 把 env 改回 `stub`，或解决真实 LLM 错误 |

---

## 9. 与 CI 的关系

- `make ci` **禁止**启用真 LLM —— CI 必须离线可跑
- CI 中 Agent 的 LLM 开关由 `tests/conftest.py` 或具体测试的 monkeypatch 负责关闭
- 真 LLM 集成测试放在 `tests/agents/test_*_llm.py` + `tests/agents/test_qa_real_run.py`，
  以 `pytest -k "real"` 或 `pytest -m real_llm`（视具体 marker）手动触发

---

## 10. 进一步阅读

- [docs/02-系统设计与架构.md](02-系统设计与架构.md) —— 整体分层与 9 Gate 语义
- [docs/02a-Agent规格说明书.md](02a-Agent规格说明书.md) —— 每个 Agent 的合同、tier、prompt 约束
- `src/harness/llm/client.py` —— 真实调用入口的权威源码
- `src/harness/llm/cost.py` —— 预算与记账实现
- `config/models.yaml` —— 价格 / tier / 预算三闸的 SSOT
