# 配置更新引导（How to Update Config）

> 适用范围：Harness Engineering 仓库 `config/` 与 `schemas/` 下所有集中管理的配置资产。
>
> **核心原则（SSOT — Single Source of Truth）**：
> 凡是已收归到 `config/*.yaml` 的字段，**代码只读不内嵌**、文档从配置生成、CI 强制校验。
> "改了 YAML 没改 schema" / "改了 schema 没同步代码" 都会被 lint 拦下。

---

## 1. 配置资产清单（Where）

| # | 文件 | 用途 | 加载者（代码入口） | Schema 校验 |
|---|---|---|---|---|
| 1 | [config/workflow.yaml](../../config/workflow.yaml) | 9-Gate 阶段 / forward_edges / rewind_edges / conflict_rules | [`harness.contracts.loader.load_all`](../../src/harness/contracts/loader.py) | [schemas/workflow.schema.json](../../schemas/workflow.schema.json) |
| 2 | [config/contracts/\<agent\>.yaml](../../config/contracts/) | 每个 Agent 的角色契约（must_read / must_write / forbidden / model_tier 等） | 同上 | [schemas/contract.schema.json](../../schemas/contract.schema.json) |
| 3 | [config/agents.yaml](../../config/agents.yaml) | Agent LLM 总开关（`llm_enabled`） | [`harness.llm.config.load_llm_config`](../../src/harness/llm/config.py) | — |
| 4 | [config/models.yaml](../../config/models.yaml) | LLM Provider / 模型分级 / 价格 / 预算 / 缓存 | 同上 | — |
| 5 | [config/error_codes.yaml](../../config/error_codes.yaml) | 业务错误码登记表（前后端 i18n / 测试断言 SSOT） | （消费侧：Generator / TestAgent / 前端 SDK） | [schemas/error-codes.schema.json](../../schemas/error-codes.schema.json) |
| 6 | [config/observability.yaml](../../config/observability.yaml)（可选） | OpenTelemetry / Mermaid / Report / Metrics | [`harness.observability.config.get_config`](../../src/harness/observability/config.py) | — |
| 7 | `.env.local`（不入库） | LLM API Key 等机密 | [`harness.cli.app._load_dotenv_local`](../../src/harness/cli/app.py) | — |

> ⚠️ Agent 必须齐备 8 份 contract（`planner / architect / generator / code_reviewer / security_reviewer / qa / debugger / observer`），缺一即报 `MISSING_CONTRACT:<agent>`，Orchestrator 拒启。

---

## 2. 更新流程总图（How — 标准节奏）

```mermaid
flowchart LR
    A[1. 改 YAML] --> B[2. 同步 schema]
    B --> C[3. 跑 lint-contracts]
    C --> D[4. 跑 pytest]
    D --> E[5. 提交（commit message 走 check_commit）]
    E --> F[6. 必要时同步文档]
    C -->|失败| A
    D -->|失败| A
```

每一步都不可省。详见各章节 §3 ~ §8。

---

## 3. 改 YAML 之前：先想清楚要不要改 schema

| 你要做什么 | 需要改 schema 吗 | 需要写代码吗 |
|---|---|---|
| 调整某 Agent 的 `model_tier`（small/medium/large） | ❌ | ❌（自动生效） |
| 修改 `forward_edges` / `rewind_edges` | ❌ | ❌（router 自动消费） |
| 新增一条 `conflict_rules`（已有 reason_rule_id 字段） | ❌ | ⚠️ 需更新单测 |
| **新增字段**（YAML 里写了 schema 没声明） | ✅ 必须 | ⚠️ 视消费侧而定 |
| 新增一个 9-Gate 阶段（如 G9_X） | ✅ workflow.schema.json 的 enum | ✅ engine / agents / DB 迁移 |
| 新增 / 删除 Agent | ✅ contract.schema.json + workflow | ✅ `REQUIRED_AGENTS` 元组、bootstrap |
| 新增错误码 | ✅ error-codes.schema.json（如改了枚举） | ⚠️ 视前后端消费侧 |

> **黄金法则**：YAML 是数据，schema 是契约，代码是消费者。**三者不一致 → CI 红 → PR 拒收**。

---

## 4. 各类配置的更新 Checklist

### 4.1 修改 `workflow.yaml`

新增 / 删除阶段（最危险）：

1. `config/workflow.yaml#/stages` 增删条目（含 `id` / `name` / `default_owner` / `required_artifacts` / `produced_artifacts` / `pass_criteria`）
2. `config/workflow.yaml#/forward_edges` & `rewind_edges` 同步增删
3. 受影响 contract 的 `bound_stages` 同步（任何 contract 引用了不存在的 gate id 即报 `CROSS_REF_BROKEN`）
4. `schemas/workflow.schema.json` 的 stage id 枚举（如有 enum 限制）
5. 代码侧：`src/harness/orchestrator/engine.py`、Agent 内部 stage 判断、DB `Task.gate` 字段值集合
6. 文档：`docs/02a-Agent规格说明书.md` §1 / §7、`docs/02-系统设计与架构.md` 9-Gate 图
7. 校验：`make lint-contracts` 必须通过；`pytest tests/test_lint_contracts.py tests/orchestrator/` 全绿

新增 `conflict_rules`：

1. `workflow.yaml#/conflict_rules` 加新条目（注意 `reason_rule_id` 必须唯一）
2. `tests/orchestrator/test_router_*.py` 加对应单测
3. 文档 §4.3 冲突裁决矩阵同步

---

### 4.2 修改 `contracts/<agent>.yaml`

最常见的改动：调 `model_tier`、加 `forbidden`、改 `must_write.scope_from`。

**步骤**：

1. 改对应 `<agent>.yaml`
2. 如改了 `must_write.<artifact>` → 同步 `docs/02a-Agent规格说明书.md` §1 产物所有权矩阵
3. 如改了 `bound_stages` → 确保 workflow 里有对应 stage（cross_ref 会校验）
4. 如改了 `model_tier` → 确认 `config/models.yaml` 里有对应 tier
5. 校验：`make lint-contracts`
6. Golden Set 回归（如有 LLM 行为变化）：`make e2e`（或本地 `pytest tests/agents/`）

---

### 4.3 修改 `agents.yaml` / `models.yaml`

#### 给某个 Agent 关 LLM（走 stub）

```yaml
# config/agents.yaml
llm_enabled:
  planner: true
  architect: true
  generator: false   # ← 临时关闭，Generator 走 stub
  ...
```

**注意**：
- 关闭后 `call_llm` 会走 `harness/llm/__init__.py` 的 stub 分支，不消耗预算
- 测试场景推荐通过 env `HARNESS_LLM_FALLBACK=stub` 全局关闭，而不是改 yaml

#### 调整价格 / 预算

```yaml
# config/models.yaml
tiers:
  large:
    primary: "deepseek-v4-pro"
    price_in_per_mtok: 0.4   # ← USD/1M tokens
    price_out_per_mtok: 2.2
    max_tokens: 8192
```

预算上限：

```yaml
task_budget_default_usd: 0.50
soft_warn_ratio: 0.70
hard_suspend_ratio: 1.00
kill_ratio: 1.50
```

> 也可临时通过环境变量覆盖：`HARNESS_TASK_BUDGET_USD=2.0 he task run ...`

#### 切换 Provider / Endpoint

仅改 `endpoint`：

```yaml
endpoint:
  base_url: "https://api.deepseek.com"
  api_key_env: DEEPSEEK_API_KEY    # ← 推荐走 env
  api_key: null                     # ← 严禁硬编码到 yaml
  custom_llm_provider: openai
```

> ⚠️ **绝不在 yaml 直接写 API key**。Key 必须放 `.env.local`（已在 `.gitignore`）；模板见 `.env.local.example`。

#### 加新模型分级

1. `config/models.yaml#/tiers` 增加 tier（如 `xlarge`）
2. 检查 `src/harness/llm/config.py::resolve_model_for_tier` 是否需要扩展
3. Contract 里有 Agent 想用的话改 `model_tier: xlarge`

---

### 4.4 修改 `error_codes.yaml`（错误码 SSOT）

**新增错误码**：

1. `config/error_codes.yaml#/codes` 加条目，**所有字段必填**：`code` / `http` / `category` / `message_en` / `message_zh` / `triggers` / `retry`
2. `category` ∈ `{validation, authn, authz, conflict, not_found, rate_limit, internal}`（受 schema 约束）
3. `retry` 必须是 `retry_policies` 里登记的枚举值
4. 同步 `docs/samples/spec-sample-taskflow.md §6.3`（**通过脚本**，请勿手改文档）
5. 前端 i18n key（`i18n_key`）确保唯一
6. 校验：`ajv -s schemas/error-codes.schema.json -d config/error_codes.yaml`（如未装 `ajv-cli` 跳过；CI 会兜底）
7. **极重要**：`E_INTERNAL` 仅用于未分类异常兜底，禁止滥用 → architect prompt 已硬性要求

---

### 4.5 修改 `observability.yaml`

完全可选：未提供则走 `get_default_config()` 默认值 + env 覆盖。

更新顺序：
1. yaml 改字段
2. 如果是新增字段：同步 `harness.observability.config.ObservabilityConfig._load_from_env`
3. 跑 `python scripts/test_observability.py` 验证

---

### 4.6 修改 `.env.local`

只写**机密**和**本地特化变量**，例如：

```bash
DEEPSEEK_API_KEY=sk-xxxxxxxxxxxx
HARNESS_LLM_FALLBACK=stub          # 离线测试
HARNESS_LLM_CACHE=off              # 关缓存
HARNESS_TASK_BUDGET_USD=1.0
OTEL_ENABLED=false
```

> **永远不要把 `.env.local` 加到 git**。新增字段时同步 `.env.local.example`（可入库的模板）。

---

## 5. 校验（Validate）

> 任何配置改动都必须本地至少跑通 §5.1 + §5.2，再提交。

### 5.1 三步 lint（齐备性 → schema → cross_ref）

```bash
make lint-contracts
# 等价于：python -m harness.contracts.lint
```

退出码：
| code | 含义 |
|---|---|
| 0 | 全过 |
| 1 | schema 或 cross_ref 失败 |
| 2 | 文件缺失（`MISSING_WORKFLOW` / `MISSING_CONTRACT:<agent>`） |

### 5.2 配置相关单测

```bash
pytest tests/test_lint_contracts.py -q          # 三步 lint 自身
pytest tests/agents/ -q                          # contract → agent 行为
pytest tests/orchestrator/ -q                    # workflow → router 行为
```

### 5.3 整库 CI

```bash
make ci    # = lint-contracts + check + validate + pytest
```

> 推送前最好都跑一遍。

---

## 6. 变更治理（Governance）

| 变更类型 | 必改文件 | 必跑校验 | 必过评审 |
|---|---|---|---|
| 新增 / 删除阶段 | `workflow.yaml` + 受影响 contract `bound_stages` + DB 迁移 | `lint-contracts` + `pytest` 全量 | **架构评审** |
| 新增 / 删除回退边 | `workflow.yaml#/rewind_edges` + 相关 contract `may_block_when` | `lint-contracts` + Golden Set 回归 | **架构评审** |
| 新增冲突裁决规则 | `workflow.yaml#/conflict_rules` | `lint-contracts` + router 单测 | **架构评审** |
| 调整产物所有权 | 对应 contract `must_write` + §1 矩阵 + DB 迁移 | `lint-contracts` + `ownership-consistency-test` | **架构评审** |
| 调整 `model_tier` / Prompt | 对应 contract | `lint-contracts` + Golden Set | 常规评审 |
| 新增错误码 | `error_codes.yaml` + 文档脚本同步 | ajv schema 校验 + 前端 i18n 确认 | 常规评审 |
| 价格 / 预算调整 | `models.yaml` | 视情况跑 e2e | 常规评审 |

---

## 7. Commit message 规范

通过 `scripts/check_commit.py` 强校验（git hook），格式：

```
<type>(<scope>): <subject>
```

配置类改动推荐 scope：

| scope | 用途 |
|---|---|
| `config` | `config/*.yaml` 通用改动 |
| `workflow` | 仅改 workflow.yaml |
| `contract` | 仅改 contracts/*.yaml |
| `llm` | models.yaml / agents.yaml |
| `errors` | error_codes.yaml |
| `observability` | observability.yaml |
| `schema` | schemas/*.json |

示例：

```
feat(workflow): 新增 G7_Observe 后置告警阶段
fix(contract): 修正 generator must_write scope_from 路径
chore(llm): DeepSeek v4 价格更新
docs(config): 补充配置更新引导
```

---

## 8. 常见坑位（Pitfalls）

1. **改了 YAML 没改 schema** → `make lint-contracts` 在 schema step 直接 FAIL；按报错路径补 schema 字段。
2. **新增 stage id 但忘记 contract.bound_stages** → `CROSS_REF_BROKEN`；按 lint 报告里的 gate id 反查。
3. **API key 提交进了 yaml** → 被 push protection 拒；立刻 revoke 该 key、迁回 `.env.local`、`git filter-repo` 清历史。
4. **改了 contract.must_write 但没动 DB 迁移** → 运行时 `POSTCONDITION_FAILED`；写 alembic 迁移或 storage 重建。
5. **临时关 LLM 改了 agents.yaml 忘了 revert** → CI 会通过但产物质量下降；推荐用 env `HARNESS_LLM_FALLBACK=stub` 而非改 yaml。
6. **加了新错误码但前端没补 i18n** → 前端展示空文案；`i18n_key` 必须前端 `frontend/src/i18n/` 同步。
7. **重启了服务但配置没生效** → 单例缓存：`reset_config()`（LLM）/ `set_config(None)` 后再 `get_config()`（observability）；最稳妥是重启进程。
8. **lint 通过但运行时报 `MISSING_CONTRACT:<agent>`** → 检查 `REQUIRED_AGENTS` 是否与你新增的 contract 同步。

---

## 9. 快速回滚（Rollback）

配置改动出问题时优先用 git，**不要** 手工反向编辑（容易二次出错）：

```bash
git log --oneline -- config/                     # 看最近的配置变更
git revert <bad_commit_sha>                       # 反向提交（保留历史）
make lint-contracts && make ci                    # 验证
git push                                          # 走标准流程
```

---

## 10. 相关文档

- 系统总览：[../02-系统设计与架构.md](../02-系统设计与架构.md)
- Agent 契约详解：[../02a-Agent规格说明书.md](../02a-Agent规格说明书.md) §7（YAML 资产规范）
- LLM 接入：[../08-LLM接入指南.md](../08-LLM接入指南.md)
- 测试与质量：[../04-测试与质量保障.md](../04-测试与质量保障.md)
- 部署运维：[../05-部署与运维.md](../05-部署与运维.md)
- 提交规范：[../git-commit-rules.md](../git-commit-rules.md)
- 写规格：[./how-to-write-spec.md](./how-to-write-spec.md)

