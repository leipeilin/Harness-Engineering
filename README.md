# Harness Engineering

> 个人级别的 **9-Gate 多 Agent 代码工程平台** —— 把一条自然语言需求，自动转换为
> 合同化的 Spec、真实代码、可跑的测试与完整的工程交付物。
>
> 背后由 8 个分工明确的 Agent（Planner / Architect / Generator / CodeReviewer /
> SecurityReviewer / QA / Debugger / Observer）接力，沿
> 9 个 Gate（G0_Intake → G8_Deliver）驱动，每步都落盘 artifact + append-only 事件流。

## 当前能力

### 契约与工作流
- ✅ `workflow.yaml` + 8 份 `contracts/*.yaml` + `error_codes.yaml` 作为单一事实源（SSOT）
- ✅ `lint-contracts` 三步校验（齐备性 → JSON Schema → 交叉引用）
- ✅ HE-MCP v1 消息类型（pydantic v2 + HMAC-SHA256 签名）
- ✅ SQLite 单机持久化 + append-only 事件表 + artifact 单写者约束

### 编排与 Agent
- ✅ Orchestrator 主路径（9-Gate 顺序推进、事件双写、state_hash、resume 幂等续跑）
- ✅ Debugger 自愈回路 + rewind 白名单 + 循环检测
- ✅ 8 个 Agent 均已接入 **DeepSeek V4-Flash / V4-Pro 真实 LLM**，自动按 `model_tier` 选择
- ✅ Stub 模式保留：LLM 未启用或调用失败时可无缝降级，保证 `make ci` 不依赖网络
- ✅ QA Agent 真实运行 `pytest` 产出 Junit 报告，作为 G7 的硬裁决依据

### LLM 运行时
- ✅ Prompt 级 SQLite 缓存（7 天 TTL，可 env 一键关）
- ✅ 三道预算闸：70% 软警戒（stderr + 事件）/ 100% 硬熔断（抛 `BudgetExceededError`）/ 150% kill
- ✅ `fallback_mode=stub|strict` 控制 LLM 失败策略
- ✅ 成本按 DeepSeek 官方分段计价（含缓存命中价档），每次调用落 `llm_calls` 表

### CLI / 工程化
- ✅ `he task submit / list / show / status / timeline / events / artifacts / resume / reset-local`
- ✅ 自动加载仓库根 `.env.local`（`.gitignore` 已屏蔽）
- ✅ Makefile：`install / sync / check / validate / lint-contracts / bootstrap / e2e / ci`
- ✅ 120+ 单元 / 集成 / e2e 测试（离线全绿，`make ci` ≤ 60s）

## 两种运行模式

| 维度 | Stub 模式（默认/CI 用） | 真 LLM 模式 |
|---|---|---|
| 需要联网 | ❌ | ✅ |
| 需要 DeepSeek Key | ❌ | ✅ |
| 每任务耗时 | < 3 秒 | 视需求复杂度 10s ~ 数分钟 |
| 每任务成本 | $0 | ~ $0.01 – $0.30（受预算硬熔断保护，默认 $0.50） |
| Agent 产物质量 | 模板化固定内容 | 由 LLM 基于需求真实生成 |
| 适用场景 | 回归测试、开发调试、CI | 真实需求演示、端到端验收 |

切换方式：

```bash
# Stub 模式（默认）
he task submit tmp/requirement/req.txt        # 关闭 config/agents.yaml 中所有 llm_enabled 即可

# 真 LLM 模式
cp .env.local.example .env.local               # 填入 DEEPSEEK_API_KEY
# config/agents.yaml 的 llm_enabled 默认已全部 true
he task submit tmp/requirement/req.txt
```

## Quickstart — Stub 模式（5 分钟，无需 Key）

```bash
# 1. 安装依赖（editable + dev）
make install

# 2. 校验契约资产
make lint-contracts

# 3. 初始化本地运行目录
make bootstrap

# 4. 写一个需求文本
mkdir -p tmp/requirement && echo "实现一个 hello 函数" > tmp/requirement/req.txt

# 5. 提交并同步跑完 9 个 Gate（Stub：全部关掉 LLM 开关即可体验骨架）
HARNESS_LLM_AGENT_PLANNER=off \
HARNESS_LLM_AGENT_ARCHITECT=off \
HARNESS_LLM_AGENT_GENERATOR=off \
HARNESS_LLM_AGENT_CODEREVIEWER=off \
HARNESS_LLM_AGENT_SECURITYREVIEWER=off \
HARNESS_LLM_AGENT_QA=off \
HARNESS_LLM_AGENT_DEBUGGER=off \
HARNESS_LLM_AGENT_OBSERVER=off \
he task submit tmp/requirement/req.txt

# 6. 查看任务
he task show <task_id>
he task timeline <task_id>
he task artifacts <task_id>

# 7. 一键跑完整 CI
make ci
```

## Quickstart — 真 LLM 模式

```bash
# 1. 安装依赖
make install

# 2. 配置 DeepSeek Key
cp .env.local.example .env.local
# 编辑 .env.local，把 DEEPSEEK_API_KEY=sk-REPLACE_ME 替换为你的真实 Key
#   申请入口：https://platform.deepseek.com/api_keys

# 3. 一键跑 hello-api demo（需求内置，约 $0.005 / 1 分钟）
make demo-real
# 输出包含 task_id，报告自动生成到 docs/demos/real-<task_id>.md

# 4. 查看真实成本与调用详情
he task show <task_id>   # 含 used_usd / tokens_in / tokens_out / cache_hits
```

📊 **真 LLM 模式你可能关心的数据**（来自内置 [hello-api demo](docs/demos/hello-api/README.md)）：
- 总耗时：**1 分 40 秒**
- 7 次 LLM 调用，tokens_in 13023 / tokens_out 5043
- **总成本 $0.0047 ≈ ¥0.034**（Architect 走 large tier 占 ~49%，其余 6 个 Agent 均走 small/medium）
- 9 Gate 一次通过，无 rewind / 无 Debugger 触发
- 完整产物（这 spec / 代码 / 测试 / 审查 / 交付报告）已归档到 [docs/demos/hello-api/](docs/demos/hello-api/README.md)

> 📘 Key 申请、预算建议、fallback 选型、典型成本实测，请见 [docs/08-LLM接入指南.md](docs/08-LLM接入指南.md)

## 常用 CLI

```bash
he task list                          # 所有任务（含 cost_used_usd）
he task show <task_id>                # 任务概览 + 预算使用 + LLM 调用统计
he task status <task_id>              # 当前 Gate / artifacts / 最近 10 事件
he task timeline <task_id>            # 完整事件流（含 state_hash）
he task events <task_id> -k budget_warning,violation -p    # 筛事件 + 展开 payload
he task artifacts <task_id>           # 所有 artifact + 哈希
he task resume <task_id>              # 从断点续跑（幂等）
he task reset-local                   # 清空 var/ 与 artifacts/（开发用）
```

## 进一步阅读

- [docs/01-需求与规格.md](docs/01-需求与规格.md)
- [docs/02-系统设计与架构.md](docs/02-系统设计与架构.md)
- [docs/02a-Agent规格说明书.md](docs/02a-Agent规格说明书.md) —— 8 Agent 合同、HE-MCP 协议、9-Gate 权威定义
- [docs/08-LLM接入指南.md](docs/08-LLM接入指南.md) —— Key / 预算 / fallback / 成本实测
- [docs/demos/hello-api/README.md](docs/demos/hello-api/README.md) —— 真 LLM 端到端演示与完整产物归档
- [docs/guides/how-to-write-spec.md](docs/guides/how-to-write-spec.md) —— Spec 写作指南
- [docs/samples/spec-sample-taskflow.md](docs/samples/spec-sample-taskflow.md) —— 完整 Spec 示例
- [scripts/README.md](scripts/README.md) —— 三个守门脚本

## 目录结构

```
.
├── config/
│   ├── workflow.yaml                 # 9-Gate 与主路径 forward_edges
│   ├── error_codes.yaml              # 错误码 SSOT
│   ├── models.yaml                   # LLM tiers + 预算 + 缓存 + fallback
│   ├── agents.yaml                   # 单 Agent LLM 开关
│   └── contracts/*.yaml              # 8 份 Agent 合同
├── schemas/                          # JSON Schema（workflow / contract / error-codes / spec）
├── scripts/                          # 守门与工具脚本
├── src/harness/
│   ├── agents/                       # 8 个 Agent（Stub + _act_llm）+ prompts/*.j2
│   ├── contracts/                    # HE-MCP 类型 + loader + lint
│   ├── llm/                          # client / cache / cost / schemas / config
│   ├── orchestrator/engine.py        # 9-Gate 编排器（含 rewind / debug 自愈）
│   ├── runners/pytest_runner.py      # QA Agent 调用的真 pytest 执行器
│   ├── storage/                      # SQLModel 持久化层（tasks/events/artifacts/llm_calls）
│   └── cli/app.py                    # typer CLI
├── tests/                            # 单元 + agent_llm + e2e + runner + budget
├── docs/                             # 需求、架构、Agent 规格、LLM 接入指南
├── .env.local.example                # 本地环境变量模板（Key 请放这里，不入 git）
├── Makefile
└── pyproject.toml
```

## Makefile 目标

| 目标 | 作用 |
|---|---|
| `make install` | `pip install -e '.[dev]'` |
| `make sync` | 从 SSOT 回灌错误码表与前端 i18n |
| `make check` | `--check` 模式，检测 SSOT 与衍生物漂移（CI 用） |
| `make validate` | 校验样例 SPEC 的 contract 块与错误码引用 |
| `make lint-contracts` | 三步校验 workflow.yaml + contracts/*.yaml |
| `make bootstrap` | 建立 `var/` 与 `artifacts/` |
| `make e2e` | 仅跑 `tests/e2e/` |
| `make ci` | `lint-contracts` + `check` + `validate` + `pytest -q`（离线） |

## 安全与合规提示

- **API Key 绝不提交到仓库**：`config/models.yaml` 的 `api_key` 字段必须保持 `null`，
  真实 Key 写在 `.env.local`（已被 `.gitignore` 屏蔽）。
- **HMAC 签名密钥**：未设置 `HARNESS_HMAC_KEY` 时会回退到 `dev-insecure-key` 并打 WARN，
  多人共享环境 / 生产环境必须覆盖为真实值。
- **预算硬熔断**：单任务默认 `$0.50`。即使设置 `fallback=stub`，超预算也会直接 FAIL，
  避免"降级到 Stub 后继续无限烧钱"的金钱级风险。
