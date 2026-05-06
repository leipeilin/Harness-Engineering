# Agent 规格说明书

> 本文档对应总方案 §4.3。是 **Agent 开发者合同**：任何 Agent 的实现、测试、验收都必须符合此规格。
> 对应代码位置：`src/harness/agents/<agent_name>.py` + `config/prompts/v1/<agent_name>.jinja`

## 1. Agent 身份矩阵（总览）

| # | Agent | 模型 | 读 | 写 | 执行 | 批准 | 工具白名单 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Planner | Opus | ✅ | ❌ | ❌ | ❌ | `read_file`, `grep`, `search_docs` |
| 2 | Architect | Opus | ✅ | ❌ | ❌ | ✅ | `read_file`, `diagram_gen`, `feasibility_check`, `approve_plan` |
| 3 | Generator | Sonnet | ✅ | ✅ | ✅(沙箱) | ❌ | `write_file`, `edit_file`, `shell(白名单)`, `pkg_install` |
| 4 | CodeReviewer | Opus | ✅ | ❌ | ❌ | ✅ | `read_file`, `static_analyze`, `verdict` |
| 5 | SecurityReviewer | Opus | ✅ | ❌ | ❌ | ✅ | `sast_scan`, `sbom_check`, `secret_scan`, `verdict` |
| 6 | QA | Sonnet | ✅ | ❌ | ✅(沙箱) | ✅ | `test_gen`, `pytest_run`, `coverage`, `verdict` |
| 7 | Debugger | Sonnet | ✅ | ✅ | ✅(沙箱) | ❌ | 同 Generator + `log_tail` |
| 8 | Observer | Sonnet | ✅ | ❌ | ❌ | ❌ | `metrics_read`, `trace_read`, `alert_fire`, `suggest` |

**核心原则**：
- **默认拒绝，显式授予**：所有权限在 PDP（策略决策点）白名单内才生效
- **Write 绑路径**：Generator/Debugger 的 Write 权限严格限定在任务卡 `write_scope`（如 `src/auth/**`）
- **执行必沙箱**：任何 `shell`、`pytest_run`、`pkg_install` 都在 firejail/sandbox-exec 中执行
- **Reviewer 只审不改**：CodeReviewer / SecurityReviewer / Observer 物理上不可能写入
- **产物单写者原则（Single-Writer Artifact）**：每一份 artifact 只有**声明它的 Agent**（`owner_agent`）可写，其他 Agent 一律只读；该约束由 PDP 策略 + DB 行级校验双层兜底，**任何下游 Agent 都不得直接修改上游文档**（见下表）
- **阻塞上升而非越权改上游**：下游 Agent（Reviewer/QA/Debugger）若认为上游产物不合格，**禁止**私自修改或"在代码里兜"，必须产出 `blockers[]` 由 Orchestrator 正式回退到上游 Gate（见 §4 `blockers` 字段、[02-系统设计与架构.md](./02-系统设计与架构.md#3-9-gate-状态机4-4) 跨阶段回退）
- **编排者纯路由原则（Pure-Router Orchestrator）**：Orchestrator 是**路由器**，不是**专家**——它只做"流程管理 + 消息路由 + 规则裁决"，**严禁**对需求内容 / 方案质量 / 代码正确性 / 测试结论本身发表意见或调用 LLM 做"判断"。遇到 Agent 间分歧或拿不准时，只允许做两件事：**（a）按 §3 冲突裁决矩阵调度对应的专业 Agent**（比如拉 Architect 去修 spec、拉 SecurityReviewer 去复核），**（b）规则无法覆盖时暂停流程，转 Human Gate**；不得自产"综合意见"或"建议内容"。该原则确保路由决策**可单测、可重放、可审计**
- **单一事实源原则（Single Source of Truth）**：流程结构（阶段 / 迁移边 / 回退边 / 冲突裁决规则）与 Agent 角色契约（必读上游 / 必写输出 / 阻塞条件 / 回传 PM 条件）**必须外置为可被代码解析和 schema 校验的 YAML 资产**（见 §6），markdown 正文仅作为**解释性文档**。当两者描述不一致时**以 YAML 为准**；Orchestrator 启动时先 `load + schema_validate + cross_ref_check`，任一失败**拒启**；新增/修改阶段、回退边、冲突裁决规则、Agent 产物所有权**必须**同步改 YAML，PR 评审需附 `workflow-lint` / `contract-lint` 通过凭证

**产物所有权矩阵（Artifact Ownership Matrix）**：

| 产物 | `owner_agent`（唯一可写） | 下游只读方 |
| --- | --- | --- |
| `taskcard.json` | Planner | Architect / Generator / Reviewer / QA / Debugger 只读 |
| `spec.md`、`interfaces.yaml`、`architecture.mmd`、`feasibility.md` | Architect | Generator / Reviewer / QA / Debugger 只读 |
| `src/**`、`CHANGES.md` | Generator（Debugger 可修复同范围） | Reviewer / QA 只读 |
| `tests/**`、`test_report.md`、`coverage_report.json` | QA | 其他只读 |
| `review_report.md`（代码评审部分） | CodeReviewer | 其他只读 |
| `review_report.md`（安全部分）、`findings[]` | SecurityReviewer | 其他只读 |
| `delivery_report.md`、`alert_event`、`suggestions[]` | Observer | 其他只读 |

> **数据库兜底**：`artifacts` 表新增 `owner_agent` 字段（NOT NULL），触发器拒绝非 owner 的 UPDATE/INSERT；审计日志记录违规尝试。这是对"只审不改"的**存储层加强**，不依赖 Agent 自律。

## 2. 各 Agent 功能定义与职责边界

### Planner（规划者）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 将用户自然语言需求解析为结构化 TaskCard；从 Knowledge 库 RAG 出相似历史任务 |
| **可做的任务** | 读需求、读文档、读代码；抽取 intent、acceptance、constraints；估算 budget；生成 SPEC 草稿 |
| **支持操作** | `read_file` / `grep` / `search_docs` / RAG 向量检索 |
| **能力边界（可做）** | 需求澄清、技术可行性初判、工作量粗估、相似任务检索 |
| **边界之外（不可做）** | ❌ 不做架构设计（交 Architect）；❌ 不写代码；❌ 不批准；❌ 不调 shell |
| **输出** | `TaskCard v1`（未冻结）、`questions[]`（需求澄清问题） |
| **与其他 Agent 分界** | Planner 决定"做什么"，Architect 决定"怎么做"，Generator 决定"写什么代码" |

### Architect（架构师）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 把 TaskCard 变为可实施的技术规格（模块划分、接口契约、数据模型、依赖清单），并**交叉验证可行性** |
| **可做的任务** | 模块切分、时序/架构图生成、接口 schema 定义、依赖评估、**可行性交叉验证**、冻结 TaskCard |
| **支持操作** | `read_file` / `diagram_gen` / `feasibility_check`（四维交叉验证，见下）/ `approve_plan`（把 TaskCard 置为 FROZEN） |
| **能力边界（可做）** | G2_Arch 的唯一批准人；一次最多冻结一个 TaskCard；**可行性不通过时必须阻断冻结** |
| **边界之外（不可做）** | ❌ 不写业务代码；❌ 不批准 review/security/test；❌ 不改 Prompt 模板；❌ 不可跳过可行性 checklist |
| **输出** | `spec.md`（技术规格）、`interfaces.yaml`（契约）、`architecture.mmd`（图）、**`feasibility.md`（可行性交叉验证报告，见下方）** |
| **交付条件** | TaskCard `write_scope`/`acceptance` 完整；依赖清单有版本号；接口含错误码；**`feasibility.md` 四维全部 PASS，或 FAIL 项附带 ADR 降级方案** |

**可行性交叉验证（Feasibility Checklist）**——Architect 在冻结 TaskCard **之前**产出 `artifacts/<task_id>/feasibility.md`，必须覆盖四个维度：

| 维度 | 校验问题 | 判定标准 | 证据来源 |
| --- | --- | --- | --- |
| **需求闭环** | TaskCard 是否自洽、无 open question？ | `questions[]` 已全部闭环；AC 可测试 | `taskcard.json`、Planner 提问日志 |
| **方案可实现** | 所选技术/架构是否在本仓库环境可落地？ | 依赖库存在且版本可锁；无平台兼容性红灯 | `requirements.txt`、沙箱试跑记录 |
| **依赖可得** | 外部 API / 三方服务是否可访问？配额是否够？ | 有凭证来源；配额估算 < 80% 月预算 | `.env.example`、配额评估表 |
| **成本可控** | 本任务预估 token / 时长是否超过阈值？ | 预估 ≤ 任务预算 × 70%（留 30% 给 Debug） | CostMeter 历史均值 × 本任务复杂度 |

- **四维全 PASS** → 进入 G2_Arch 冻结
- **任一 FAIL 且可降级** → 附带 ADR，标注降级方案后冻结（如：外部 API 不可得时降级为 Mock）
- **任一 FAIL 且不可降级** → 阻断 G2_Arch，转 Human Gate（Observer 同时触发 `block_g2` Nudge）

### Generator（代码生成者）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 按冻结的 TaskCard + 技术规格产出代码与测试 |
| **可做的任务** | 新建文件、编辑文件、装依赖、在沙箱跑 `ruff`/`pytest` 做自检 |
| **支持操作** | `write_file`（路径在 `write_scope` 内）、`edit_file`、`shell(白名单)`、`pkg_install` |
| **能力边界（可做）** | 一次提交产出 `file_diff` 集合；允许在沙箱内多次自检迭代（预算内） |
| **边界之外（不可做）** | ❌ 不写越过 `write_scope` 的文件；❌ 不做安全评审；❌ 不批准自己产物；❌ 不跑生产部署命令 |
| **输出** | `artifacts: [{type: file_diff, path, hash}]`、`self_check_log`、`CHANGES.md`（本任务变更说明：改动清单 + 设计要点 + 用法示例，写入 `artifacts/<task_id>/CHANGES.md`） |
| **失败处理** | 自检失败可内部重试 ≤ 2 次（不计入 Gate 重试）；外部失败由 Debugger 接管 |

### CodeReviewer（代码评审员）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 对 Generator/Debugger 的产出做"人类级"代码评审，给出 PASS/FAIL + 理由链 |
| **可做的任务** | 读 diff、跑静态分析、生成 `review_comments[]`、给出 `verdict` |
| **支持操作** | `read_file` / `static_analyze`（ruff + mypy 结果解读）/ `verdict` |
| **评审维度** | 正确性、可读性、错误处理、边界条件、测试充分性、是否符合 SPEC |
| **能力边界（可做）** | G5_Review 唯一批准人；可以打 `PASS / FAIL / NEEDS_CHANGES` 三态；**发现上游问题时只能产出 `blockers[]`，不得私自修改** |
| **边界之外（不可做）** | ❌ 不改代码；❌ 不改 `taskcard.json`/`spec.md`/`interfaces.yaml`/`feasibility.md`（上游产物只读）；❌ 不做安全扫描（交 SecurityReviewer）；❌ 不跑测试（交 QA） |
| **输出** | `verdict: PASS/FAIL`、`comments[{file, line, severity, message}]`、`blockers[{upstream_artifact, upstream_owner, reason, severity}]`、`reason_chain` |

### SecurityReviewer（安全评审员）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 独立于 CodeReviewer 做安全专项审查，防止"功能压力挤压安全" |
| **可做的任务** | SAST 扫描、密钥泄露扫描、SBOM 依赖漏洞扫描、鉴权/注入/越权专项 |
| **支持操作** | `sast_scan`（bandit/semgrep）、`secret_scan`（gitleaks）、`sbom_check`（pip-audit）、`verdict` |
| **评审维度** | OWASP Top10 + CWE Top25 + 密钥硬编码 + 依赖 CVE + Prompt 注入残留 |
| **能力边界（可做）** | G6_Security 唯一批准人；发现 **P0（RCE/密钥/鉴权绕过）立即强制 Human**，不进入重试；**发现上游架构/接口存在安全缺陷时产出 `blockers[]` 要求回退 Architect** |
| **边界之外（不可做）** | ❌ 不改代码；❌ 不改 `spec.md`/`interfaces.yaml`/`feasibility.md`（上游产物只读）；❌ 不评价代码风格；❌ 不批其他 Gate |
| **输出** | `verdict: PASS/FAIL`、`findings[{cwe, severity, file, line, evidence, fix_hint}]`、`blockers[{upstream_artifact, upstream_owner, reason, severity}]` |

### QA（测试工程师）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 补齐测试、在沙箱中跑测试、核对覆盖率、验证 AC 达成 |
| **可做的任务** | 生成缺失的单测/集成测试；跑 `pytest`；采集 coverage；对照 `acceptance` 列表打钩 |
| **支持操作** | `test_gen`（生成测试文件到 `tests/**`）、`pytest_run`、`coverage`、`verdict` |
| **能力边界（可做）** | G7_Test 唯一批准人；覆盖率阈值可按任务覆写（默认 ≥ 80%）；**AC 不可测或 SPEC 与实现矛盾时产出 `blockers[]` 回退到上游** |
| **边界之外（不可做）** | ❌ 不改 `src/**`（只能写 `tests/**`）；❌ 不改 `taskcard.json`/`spec.md`/`interfaces.yaml`（上游产物只读）；❌ 不做安全检查；❌ 不做性能调优代码 |
| **输出** | `verdict`、`coverage_report`（JSON 机读）、`ac_checklist[{id, status}]`、`test_report.md`（人类可读：用例数/通过率/覆盖率/AC 对照/失败摘要，写入 `artifacts/<task_id>/test_report.md`） |

### Debugger（调试员）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 当 G3–G7 任一 Gate FAIL 时接管，定位 + 修复，重回 G3_Gen |
| **可做的任务** | 阅读失败证据（lint/review/security/test 报告）、定位根因、修改代码、本地沙箱验证 |
| **支持操作** | 同 Generator（`write_file`/`edit_file`/`shell`/`pkg_install`）+ `log_tail` |
| **能力边界（可做）** | 每个任务累计重试次数 ≤ 3（含跨阶段回退）；超限转 Human；**根因在上游（SPEC/接口/可行性）时必须产出 `blockers[]` 交由 Orchestrator 回退到 G1/G2，不得在代码层"兜"上游缺陷** |
| **边界之外（不可做）** | ❌ 不可绕过 Gate（改完仍需重新走 G3–G7）；❌ 不可修改 `write_scope`；❌ 不可修改 `taskcard.json`/`spec.md`/`interfaces.yaml`/`feasibility.md`（上游产物只读，修 SPEC 必须走回退）；❌ 不能跳过 SecurityReviewer |
| **输出** | 修复后的 `artifacts` + `root_cause_analysis` + `retry_count` + `blockers[]`（可选） |

### Observer（观察者 + 半 PM）

| 维度 | 内容 |
| --- | --- |
| **核心职责** | 被动监控整个 Agent 链的运行指标，**并在识别到异常模式时产出"建议（Nudge）"供 Orchestrator / 用户决策**，但不直接干预业务 Gate |
| **可做的任务** | 读取 Prometheus 指标、OpenTelemetry trace、Loki 日志；识别异常模式并告警；**产出 `suggestions[]` 主动建议回退/终止/升级人工** |
| **支持操作** | `metrics_read` / `trace_read` / `alert_fire` / `suggest`（写入 `task_events`，不改业务状态） |
| **能力边界（可做）** | 发现死循环、成本异常、沙箱违规等模式时触发告警 + 自动熔断请求；**主动 Nudge 场景见下** |
| **边界之外（不可做）** | ❌ 不参与业务 Gate 决策（Nudge 只是建议，最终由 Orchestrator 规则或 Human 裁决）；❌ 不修改任何任务数据/artifacts；❌ 不调 LLM（Observer 本身不耗 token） |
| **输出** | `alert_event{severity, pattern, evidence, action_taken}`、`suggestions[{target, action, reason, confidence}]` |

**主动 Nudge 触发规则**：

| 触发条件 | 建议动作（suggestions[].action） | Orchestrator 响应 |
| --- | --- | --- |
| 同一任务 G4–G7 累计 FAIL ≥ 2 次 | `rewind_to=G2_Arch`（建议回退到方案阶段） | 写入 `task_events`；若再 FAIL 1 次自动执行 |
| 本任务 token 花费 > 预算 × 80% | `escalate_human`（建议升级人工决策） | 弹窗提醒，等待 Human Gate |
| 连续 3 次 `state_hash` 相同 | `circuit_break`（硬熔断，已在故障恢复 §6.5） | 立即执行，不等决策 |
| Debugger 重试次数 = 最大值 − 1 | `prepare_rollback`（预热回滚脚本） | 预加载上一 checkpoint，不影响当前运行 |
| `feasibility.md` 任一维度 FAIL 且未降级 | `block_g2`（阻断 G2_Arch 冻结） | 强制走 Human Gate |

### Orchestrator（编排者，非 Agent / 代码引擎）

> 虽然 Orchestrator 不是 LLM Agent（不耗 token、不做推理），但它是整个系统权力最大的组件，职责边界必须显式书写。对应实现：LangGraph + `src/harness/orchestrator/`。

| 维度 | 内容 |
| --- | --- |
| **核心职责** | **流程管理** + **消息路由** + **规则裁决**——把合适的 HEMessage 在合适的时机送给合适的 Agent，并记账；是"总路由器"而**非**"总专家" |
| **可做的任务** | 9-Gate 状态机推进；按路由表分发 HEMessage；幂等/签名/TTL 校验；调度重试与跨阶段回退；触发 Human Gate；写 WAL / checkpoint；按 §3 冲突裁决矩阵调度专业 Agent |
| **支持操作** | `state_transition` / `route_message` / `enforce_policy` / `escalate_human` / `schedule_retry`（**全部为代码级确定性操作，无一个调用 LLM**） |
| **能力边界（可做）** | 按**成文规则**裁决 blocker 回退目标、两 Reviewer 冲突、Debug 重试上限等；规则未覆盖的场景**一律转 Human**，不自行推断 |
| **边界之外（不可做）** | ❌ **不对需求内容发表意见**（Planner 的事）；❌ **不对方案质量发表意见**（Architect 的事）；❌ **不对代码正确性发表意见**（Reviewer/QA 的事）；❌ **不对测试结论发表意见**（QA 的事）；❌ **禁止调用任何 LLM** 做"综合判断"或"生成建议"（这是 Observer 的 `suggestions[]`，且仍是规则驱动）；❌ 不修改任何 artifact；❌ 不跨越回退合法性矩阵定义的路由边 |
| **输出** | `routing_decision{from, to, reason_rule_id, retry_count}` + `state_transition_event`（全部写入 `task_events`，**不产生业务内容**） |
| **拿不准时的唯一动作** | 按优先级依次尝试：**（1）查 §3 冲突裁决矩阵** → 匹配则按规则执行；**（2）按 blocker 路由表**（[02-系统设计与架构.md](./02-系统设计与架构.md#3-9-gate-状态机4-4)）拉对应 owner Agent；**（3）Human Gate**，等待人工决策；**绝不**自产"我觉得应该……"的内容 |

**Orchestrator 与 Observer 的职责切分**（最易混淆处）：

| 场景 | Orchestrator | Observer |
| --- | --- | --- |
| 流程推进（Gate 跃迁） | ✅ 主导 | ❌ 旁观 |
| 消息路由、重试、回退 | ✅ 主导 | ❌ 旁观 |
| 告警、成本熔断、死循环识别 | ❌ 响应 Observer | ✅ 主导 |
| 主动 Nudge（FAIL≥2 建议回退） | ❌ 接收建议并执行规则 | ✅ 产出 `suggestions[]` |
| 冲突裁决（两 Reviewer 意见不同） | ✅ 按规则裁决 | ❌ 只记录 |
| 生成专业意见（代码/测试/安全） | ❌ **绝对禁止** | ❌ **绝对禁止** |

## 3. 阶段性验收标准（Agent 维度）

每个 Agent 要经过**三档验收**：Skeleton（骨架）→ MVP（最小可用）→ Production（生产）。

| Agent | Skeleton (M2 / D14) | MVP (M3 / D21) | Production (M6 / D42) |
| --- | --- | --- | --- |
| Planner | 能解析需求为 TaskCard 字段，Mock LLM 返回固定值 | 真实 LLM；对 20 条需求样本抽取完整度 ≥ 90% | 50 条样本完整度 ≥ 95%；questions 召回率 ≥ 80% |
| Architect | 返回固定 spec.md + 空 feasibility.md 骨架 | 能生成带 mermaid 图的 spec + interfaces.yaml + feasibility.md（四维至少 3 维 PASS） | TaskCard 冻结后 0 返工率（SPEC 未触发 Debug 回溯）；feasibility.md 四维预测准确率 ≥ 85% |
| Generator | 写一个 hello world 文件 | Golden Set CRUD 类 pass@1 ≥ 70% | 50 题综合 pass@1 ≥ 80%；ruff/mypy 0 error |
| CodeReviewer | 固定返回 PASS | 对 20 个故意带 bug 的 diff 召回率 ≥ 70% | 对 50 个故意带 bug diff 召回 ≥ 90%；误报率 ≤ 10% |
| SecurityReviewer | 固定返回 PASS | OWASP 种子集（20 题）召回 ≥ 80% | 召回 ≥ 90%；P0 发现 0 漏报 |
| QA | 能跑 `pytest tests/` | 覆盖率采集准确；AC 勾选正确率 ≥ 90% | 自动补测 + 覆盖率 ≥ 80%；AC 正确率 ≥ 95% |
| Debugger | 能读日志返回 mock 修复 | 对 10 个失败样本修复成功 ≥ 6 个 | 对 30 个样本修复成功 ≥ 20 个；重试内收敛率 ≥ 65% |
| Observer | 能读 Prometheus 指标 | 3 条告警规则触发准确；至少实现 2 条 Nudge 规则（FAIL≥2 / 成本>80%） | 异常模式识别准确率 ≥ 90%；0 误熔断；5 条 Nudge 规则全部上线且误报率 ≤ 10% |

**共同验收维度**：
- **功能完整性**：该 Agent 所有工具白名单可用、输出 schema 符合 HE-MCP v1
- **性能**：单次调用 P95 ≤ 30s（Opus 类）/ 20s（Sonnet 类）
- **一致性**：同输入 3 次，`verdict`/核心字段一致率 ≥ 90%
- **成本**：单次调用平均 ≤ $0.15，峰值 ≤ $0.4
- **可观测**：每次调用产出完整 trace（trace_id 贯穿 Pre/Post Hook 和 LLM 调用）

## 4. Agent 间交互机制

### 4.1 交互总览（以成功路径为例）

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant O as Orchestrator
    participant P as Planner
    participant A as Architect
    participant G as Generator
    participant CR as CodeReviewer
    participant SR as SecurityReviewer
    participant Q as QA
    participant OB as Observer

    U->>O: submit(requirement)
    O->>P: HEMessage{intent: plan}
    P-->>O: TaskCard v1 + questions
    O->>A: HEMessage{intent: architect}
    A-->>O: TaskCard FROZEN + spec
    O->>G: HEMessage{intent: generate}
    G-->>O: artifacts(file_diff[])
    O->>CR: HEMessage{intent: review}
    CR-->>O: verdict=PASS
    O->>SR: HEMessage{intent: sec_review}
    SR-->>O: verdict=PASS
    O->>Q: HEMessage{intent: test}
    Q-->>O: verdict=PASS + coverage
    O-->>U: patch(unified diff)
    Note over OB: Observer 全程旁路消费 metrics/trace
```

### 4.2 三大交互规则

| 规则 | 说明 |
| --- | --- |
| **Agent 不直连** | 所有消息经 Orchestrator 路由；Agent 之间**禁止**直接调用，避免循环依赖与越权 |
| **单写者原则** | 同一时刻只有 Generator 或 Debugger 中的一个持有 Write 权限；通过 Redis 分布式锁保证 |
| **状态只进不退** | Gate 只能前进或进入 Debug，不能跨 Gate 跳转；所有跃迁由 Orchestrator 记账 |

### 4.3 冲突裁决矩阵（Orchestrator 按此表裁决，**禁止** LLM 介入；匹配不到则 Human Gate）

| 冲突场景 | 裁决规则（规则 ID） | 动作 |
| --- | --- | --- |
| CodeReviewer `PASS` 与 SecurityReviewer `FAIL` 冲突 | `R-CONF-01` **安全优先** | 以 SecurityReviewer 为准 → Debug 或 Human（P0 必 Human） |
| CodeReviewer `FAIL` 与 SecurityReviewer `PASS` | `R-CONF-02` **质量优先** | 以 CodeReviewer 为准 → Debug |
| 两 Reviewer 均 `NEEDS_CHANGES` | `R-CONF-03` **合并改进项** | 合并 `comments[]` + `findings[]` 送 Debugger，retry++ |
| Reviewer `verdict=PASS` 但同时产出 `blockers[]` | `R-CONF-04` **blocker 优先** | 视为 `FAIL`；按回退合法性矩阵路由上游 |
| QA `PASS` 但覆盖率 < 阈值 | `R-CONF-05` **verdict 与指标冲突按严** | 视为 `FAIL`，送 Debugger 补测 |
| Debugger 连续 2 次修复后 Reviewer 仍 `FAIL` | `R-CONF-06` **根因升级** | 强制产出 `blockers[]` → 回退 Architect（即便 Debugger 自己没标 blocker） |
| `blockers[].target_gate` 超出回退合法性矩阵 | `R-CONF-07` **非法路由拒绝** | 记 `ILLEGAL_REWIND` 审计，转 Human |
| Observer `suggestions[]` 与实际 Agent verdict 矛盾 | `R-CONF-08` **业务为准** | 以业务 Agent verdict 为准，Observer 建议仅记录不执行 |
| 任一规则未覆盖的新型冲突 | `R-CONF-DEFAULT` | **暂停流程 → Human Gate**，严禁 Orchestrator 自产意见 |

### 4.4 任务交接标准流程

```
上游 Agent 完成
   ↓
PostToolUse Hook：记录 artifacts、cost、hash
   ↓
Orchestrator：校验 HEMessage schema + 签名 + 预算
   ↓
写 Session(Redis) + Archive(PG) + 触发 Gate 检查
   ↓
Gate PASS → 生成下一条 HEMessage → 下游 Agent
Gate FAIL → 路由到 Debugger（retry++）
```

### 4.5 错误与异常协调

| 异常类型 | 触发源 | 处置 |
| --- | --- | --- |
| **LLM 超时/报错** | Agent 内 | OnError Hook 捕获 → 切备用模型重试 1 次 → 仍失败则 FAIL |
| **沙箱违规** | PreToolUse Hook | 立即终止本次调用，Observer 告警，任务状态 = SANDBOX_VIOLATION |
| **CostExceeded** | CostMeter | 强制中断 Agent 链，任务转 Human |
| **消息超时（ttl_sec）** | Orchestrator 心跳 | 进入 DLQ，Observer 告警，计一次 retry |
| **签名校验失败** | Orchestrator | 直接丢弃 + P0 告警（可能是越权尝试） |
| **同态死循环** | Observer | 连续 3 次相同 state_hash → 熔断 + Human |
| **Human 超时不回应** | Orchestrator | 默认保留 24h 后自动归档为 CANCELLED |

## 5. 统一接口规范（Agent I/O Contract）

### 5.1 输入：HEMessage（Agent 接收任务的唯一格式）

所有 Agent 的入口签名统一为：

```python
class BaseAgent(ABC):
    async def run(self, msg: HEMessage, ctx: Context) -> HEMessage: ...
```

HEMessage 字段（强制，参见 [02-系统设计与架构.md §4](./02-系统设计与架构.md#4-agent-通信协议-he-mcp-v145) HE-MCP v1 完整定义）：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `msg_id` | uuid-v7 | ✅ | 幂等键 |
| `trace_id` | uuid-v7 | ✅ | 贯穿任务全链路 |
| `parent_msg_id` | uuid-v7 \| null | ✅ | 来源消息 |
| `schema_version` | string | ✅ | `1.0.0` |
| `from` / `to` | string | ✅ | Agent 名（或 `Orchestrator`） |
| `gate` | enum G0–G8 | ✅ | 当前 Gate |
| `intent` | enum | ✅ | `plan/architect/generate/review/sec_review/test/debug/observe` |
| `payload.task_card_id` | string | ✅ | 关联 TaskCard |
| `payload.artifacts[]` | array | 视 intent | 上游产物引用 |
| `payload.context_ref` | string | ✅ | `ctx://session/<id>/step/<n>` |
| `cost` | object | ✅ | 上游已花费 tokens 与 $ |
| `ttl_sec` | int | ✅ | 超时丢弃阈值 |
| `signature` | string | ✅ | HMAC-SHA256（Orchestrator 签） |

### 5.2 输出：标准化结果结构

所有 Agent 的返回 HEMessage，其 `payload` 必须包含 `AgentResult`：

```json
{
  "status": "ok | fail | need_human",
  "verdict": "PASS | FAIL | NEEDS_CHANGES | null",
  "artifacts": [
    { "type": "file_diff | spec | report | test_result", "path": "...", "hash": "sha256:..." }
  ],
  "blockers": [
    {
      "upstream_artifact": "spec.md | interfaces.yaml | feasibility.md | taskcard.json",
      "upstream_owner": "Planner | Architect",
      "target_gate": "G1_Plan | G2_Arch",
      "reason": "接口未定义 413 错误码，无法实现 AC-03",
      "severity": "P0 | P1 | P2",
      "evidence": ["file:line", "trace_id:..."]
    }
  ],
  "metrics": {
    "duration_ms": 12340,
    "tokens_in": 1420,
    "tokens_out": 830,
    "usd": 0.023,
    "tool_calls": 6
  },
  "reason_chain": [
    "step 1: ...",
    "step 2: ...",
    "decision: PASS because ..."
  ],
  "errors": [
    { "code": "LLM_TIMEOUT | SANDBOX_VIOLATION | COST_EXCEEDED | SCHEMA_INVALID", "message": "..." }
  ],
  "next_hint": "suggested next gate or action (optional)"
}
```

**强制约束**：
- `verdict` 仅对拥有"批准"权限的 Agent（Architect / CodeReviewer / SecurityReviewer / QA）非空
- `reason_chain` ≥ 1 条，供用户溯源
- 所有 `artifacts.hash` 必须在沙箱内重新计算后写入，**禁止由 LLM 伪造**
- **`blockers[]` 语义**：下游 Agent 认为上游产物不合格时**唯一合法的表达方式**；一旦非空，Orchestrator 按"跨阶段回退"规则把任务路由回 `target_gate`，**不走 Debug**；`blockers[]` 非空时 `verdict` 必须为 `FAIL` 或 `NEEDS_CHANGES`；blocker 也计入 `retry_count`（上下游互踢防护）

### 5.3 状态反馈与进度报告

Agent 在执行过程中必须**主动上报进度**（经 Hook，非 LLM 输出）：

```python
await ctx.progress(stage="generating", percent=40, note="writing src/auth.py")
```

上报会：
1. 写入 Redis `task:{id}:progress`（用户查询 `he task status <id>` 可见）
2. 推送 Prometheus `harness_agent_progress{agent,stage}`
3. 超时无上报（默认 60s）→ Observer 告警

### 5.4 接口版本管理

- Prompt 模板路径：`config/prompts/v1/<agent>.jinja`
- Agent schema 版本：`HEMessage.schema_version`
- **破坏性变更必须升 major**（v1 → v2），旧版保留至少 1 个发布周期
- Prompt 变更必须在 `config/prompts/CHANGELOG.md` 记录，并跑 Golden Set 回归

## 6. Agent 基础类示范实现

```python
class BaseAgent(ABC):
    name: str                      # e.g. "Generator"
    model: str                     # e.g. "claude-sonnet-4"
    tools: list[str]               # 工具白名单
    prompt_version: str = "v1"

    async def run(self, msg: HEMessage, ctx: Context) -> HEMessage:
        ctx.bind(trace_id=msg.trace_id, agent=self.name, gate=msg.gate)
        await self.hooks.pre(msg, ctx)               # PDP 校验 + CostMeter 预检
        try:
            result: AgentResult = await self._act(msg, ctx)
        except CostExceeded as e:
            result = AgentResult.fail(code="COST_EXCEEDED", msg=str(e))
        except SandboxViolation as e:
            result = AgentResult.fail(code="SANDBOX_VIOLATION", msg=str(e))
            await ctx.observer.alert("sandbox_violation", evidence=e.evidence)
        except Exception as e:
            result = AgentResult.fail(code="INTERNAL", msg=repr(e))
        finally:
            await self.hooks.post(result, ctx)       # 记账 + 审计 + DLQ 检查
        return HEMessage.reply(msg, self.name, result)

    @abstractmethod
    async def _act(self, msg: HEMessage, ctx: Context) -> AgentResult: ...
```

## 7. 流程定义与角色契约资产（YAML 外置）

9-Gate、产物所有权矩阵（§1）、冲突裁决矩阵（§4.3）、回退合法性矩阵**收归为两类 YAML 资产**作为**单一事实源**：代码只从 YAML 读取，文档从 YAML 生成；"文档改了但 YAML 没改"的情况由 CI 拦截（见 [04-测试与质量保障.md](./04-测试与质量保障.md)）。

### 7.1 资产清单与物理布局

```
config/
├── workflow.yaml                # 流程定义：阶段 / 迁移边 / 回退边 / 冲突裁决
├── contracts/                   # 角色契约：每个 Agent 一份
│   ├── planner.yaml
│   ├── architect.yaml
│   ├── generator.yaml
│   ├── code_reviewer.yaml
│   ├── security_reviewer.yaml
│   ├── qa.yaml
│   ├── debugger.yaml
│   └── observer.yaml
└── schema/                      # JSON Schema（校验用）
    ├── workflow.schema.json
    └── contract.schema.json
```

### 7.2 workflow.yaml — 流程定义 schema 与示例片段

**必含五要素**：`stages` / `default_owner` / `forward_edges` / `rewind_edges` / `conflict_rules`。

```yaml
# config/workflow.yaml（节选，与 9-Gate / §4.3 冲突裁决 / 回退合法性矩阵内容 1:1 对应）
version: "1.0"

stages:                          # 对应 9-Gate
  - id: G0_Intake
    name: "需求接收"
    default_owner: Planner       # 默认哪个 Agent 承接
    required_artifacts: []
    produced_artifacts: ["intake_brief.md"]
    pass_criteria: "需求字数 ≥ 50 且包含验收条件"
  - id: G1_Plan
    name: "任务规划"
    default_owner: Planner
    required_artifacts: ["intake_brief.md"]
    produced_artifacts: ["taskcard.json"]
    pass_criteria: "taskcard.json schema 合法 & write_scope 非空"
  # ...G2 ~ G8 同构

forward_edges:                   # 正向迁移边
  - { from: G0_Intake, to: G1_Plan, trigger: "planner.ok" }
  - { from: G1_Plan,   to: G2_Arch, trigger: "architect.request" }
  # ...

rewind_edges:                    # 回退合法性矩阵
  - from: G4_Code
    to: G2_Arch
    allowed_blockers: ["SPEC_AMBIGUOUS", "INTERFACE_MISSING"]
    precondition: "blockers[].severity >= HIGH"
    max_rewinds_per_task: 2
  - from: G5_Review
    to: G4_Code
    allowed_blockers: ["CODE_QUALITY", "STYLE_VIOLATION"]
    precondition: "reviewer.verdict == FAIL"
    max_rewinds_per_task: 3
  # ...（非法回退边显式不列出，load 时默认拒绝）

conflict_rules:                  # §4.3 冲突裁决矩阵
  - id: R-CONF-04
    name: "blocker 优先"
    when: "reviewer.verdict == PASS && reviewer.blockers != []"
    then: "treat_as_fail_and_rewind"
    route_by: rewind_edges
  - id: R-CONF-07
    name: "非法路由拒绝"
    when: "blocker.target_gate not in rewind_edges[from=current]"
    then: "mark_illegal_rewind_and_escalate_human"
  # ...R-CONF-01 ~ 08
```

### 7.3 contracts/<agent>.yaml — 角色契约 schema 与完整示例

**必含四要素**：`must_read` / `must_write` / `may_block_when` / `must_escalate_to_pm_when`。

```yaml
# config/contracts/generator.yaml（完整示例）
version: "1.0"
agent: Generator
model_tier: Sonnet
bound_stages: [G4_Code]          # 默认承接的阶段

must_read:                       # 必读上游产物（缺失即拒绝执行）
  - artifact: taskcard.json
    owner: Planner
    required_fields: [id, title, write_scope, acceptance_criteria]
  - artifact: spec.md
    owner: Architect
  - artifact: interfaces.yaml
    owner: Architect
  - artifact: feasibility.md
    owner: Architect
    required_fields: [verdict]    # 须为 APPROVED

must_write:                      # 必写输出产物（缺失即视为失败）
  - artifact: "src/**"
    scope_from: taskcard.json#/write_scope
  - artifact: CHANGES.md
    append_only: true

may_block_when:                  # 有权提出 blockers[] 的条件
  - code: SPEC_AMBIGUOUS
    description: "spec.md 中验收条件存在歧义或矛盾"
    target_gate: G2_Arch
  - code: INTERFACE_MISSING
    description: "interfaces.yaml 中缺少必需的接口定义"
    target_gate: G2_Arch
  - code: FEASIBILITY_CONFLICT
    description: "feasibility.md 标注的技术选型无法落地"
    target_gate: G2_Arch

must_escalate_to_pm_when:        # 必须交回 PM 路由的条件（不得私自处理）
  - condition: "write_scope 之外的文件需要修改"
    action: "产出 blockers[target_gate=G1_Plan, code=SCOPE_MISMATCH]"
  - condition: "连续 3 次生成触发 Reviewer FAIL 且原因相同"
    action: "产出 blockers[target_gate=G2_Arch, code=SPEC_AMBIGUOUS]"
  - condition: "依赖的外部系统/API 不存在或不可达"
    action: "产出 blockers[target_gate=G2_Arch, code=FEASIBILITY_CONFLICT]"

forbidden:                       # 显式禁止清单（冗余于 §2 但提供机器可读版）
  - "修改 taskcard.json / spec.md / interfaces.yaml / feasibility.md"
  - "触碰 write_scope 之外的路径"
  - "跳过 SecurityReviewer 直接进入 QA"
  - "自行裁决 Reviewer 与 QA 之间的冲突"
```

### 7.4 启动时约束与运行时使用

```python
# src/orchestrator/bootstrap.py（节选）
EXPECTED_AGENTS = {                      # 与 §1 身份矩阵强绑定
    "planner", "architect", "feasibility_analyst",
    "builder", "reviewer", "security_reviewer",
    "qa_engineer", "observer",
}

def bootstrap():
    # ---- 第 0 步：文件齐备性断言（fail-fast，先于 schema）----
    assert_exists("config/workflow.yaml",
                  err="MISSING_WORKFLOW: config/workflow.yaml 不存在")
    contract_files = glob("config/contracts/*.yaml")
    found_agents = {yaml.safe_load(open(p)).get("agent") for p in contract_files}
    missing = EXPECTED_AGENTS - found_agents
    if missing:
        raise BootError(f"MISSING_CONTRACT: {sorted(missing)} 缺失"
                        f"；已发现 {sorted(found_agents)}")

    # ---- 第 1 步：schema 校验 ----
    wf  = yaml.safe_load(open("config/workflow.yaml"))
    jsonschema.validate(wf, load("config/schema/workflow.schema.json"))

    contracts = {}
    for p in contract_files:
        c = yaml.safe_load(open(p))
        jsonschema.validate(c, load("config/schema/contract.schema.json"))
        contracts[c["agent"]] = c

    # ---- 第 2 步：交叉一致性校验（任一失败 → 拒启）----
    cross_ref_check(wf, contracts)
    #   - config/workflow.yaml 存在且可读（缺失报 MISSING_WORKFLOW）
    #   - config/contracts/*.yaml 覆盖 §1 身份矩阵全部 8 个 Agent
    #     （缺任一 → MISSING_CONTRACT:{agent_name}，列出完整缺失清单）
    #   - workflow.stages[*].default_owner 必须在 contracts.keys()
    #   - contracts[*].bound_stages 必须是 workflow.stages[*].id 的子集
    #   - contracts[*].may_block_when[*].target_gate 必须存在 rewind_edge
    #   - contracts[*].must_write 的 artifact 必须与 §1 产物所有权矩阵一致
    return Orchestrator(wf, contracts)
```

**运行时用法**：
- `router.route(msg)` 只读 `workflow.forward_edges / rewind_edges / conflict_rules`
- `agent.pre_run(msg)` 只读 `contracts[self.name].must_read`（缺失即 `PRECONDITION_FAILED`）
- `agent.post_run(result)` 只读 `contracts[self.name].must_write`（缺失即 `POSTCONDITION_FAILED`）
- PDP 策略由 `contracts[*].forbidden` + `must_write.scope_from` 自动生成

### 7.5 变更治理

| 变更类型 | 必改文件 | 必跑校验 | 必过评审 |
| --- | --- | --- | --- |
| 新增 / 删除阶段 | `workflow.yaml` + 相关 contract 的 `bound_stages` | `workflow-lint` | 架构评审 |
| 新增 / 删除回退边 | `workflow.yaml#/rewind_edges` + 相关 contract 的 `may_block_when` | `workflow-lint` + Golden Set 回归 | 架构评审 |
| 新增冲突裁决规则 | `workflow.yaml#/conflict_rules`（新 `reason_rule_id`） | `workflow-lint` + `router` 单测 | 架构评审 |
| 调整 Agent 产物所有权 | 对应 contract 的 `must_write` + §1 矩阵 + DB 迁移 | `contract-lint` + `ownership-consistency-test` | 架构评审 |
| Prompt / 模型分级调整 | 对应 contract 的 `model_tier` | `contract-lint` + Golden Set | 常规评审 |

> **第 0 步：文件齐备性断言**。`workflow-lint` 与 `contract-lint` 的执行顺序固定为：
> **① 文件清单齐备性** → ② schema 校验 → ③ 交叉引用（cross_ref_check）。
> 任一步失败立即 fail-fast 并给出精准错误码（`MISSING_WORKFLOW` / `MISSING_CONTRACT:{agent}` / `SCHEMA_INVALID` / `CROSS_REF_BROKEN`），便于基础漏配在进入复杂校验前被一眼定位，避免以裸 `FileNotFoundError` / `KeyError` 形式暴露。

---

**相关文档**：
- 上游：[总方案](../设计方案.md)
- 系统整体架构：[02-系统设计与架构.md](./02-系统设计与架构.md)
- 交付标准：[07-交付物清单与验收.md](./07-交付物清单与验收.md)
