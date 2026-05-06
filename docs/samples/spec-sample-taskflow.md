<!--
  文档类型: SPEC 参考样例（machine-readable）
  消费者: AI 编程代理（Generator / TestAgent / DB-Agent）+ 人类开发者
  约束: 本文件仅承载"系统规格"；SPEC 编写方法论参见 docs/guides/how-to-write-spec.md
-->

# TaskFlow 智能任务管理系统 · 技术规格说明书（SPEC 样例 v2.0）

> 本样例是 Harness Engineering 项目的**标准 SPEC 结构范本**。所有通过 Architect 产出的 `artifacts/<task_id>/spec.md`
> 必须与本样例章节同构（§0–§10），以便 Generator / QA / DB-Agent 稳定解析。
> 对应校验清单见 [01-需求与规格.md §5](../01-需求与规格.md#5-规格说明spec-checklist)。

## 0. 文档元数据（machine-readable）

```yaml
spec:
  id: SPEC-TF-2026-001
  version: v2.0.0
  status: approved              # draft | review | approved | deprecated
  created_at: "2026-04-30"
  updated_at: "2026-04-30"
  system_name: TaskFlow
  brief_hash: sha256:__FILL__   # 对应 intake_brief.md 的内容哈希
intake:
  user_confirmed_at: "2026-04-30T10:12:33Z"   # §1 需求与规格 硬校验字段
  user_confirmed_by: perrin
  clarify_rounds: 2
consumers:                      # 下游读取者，决定解析顺序
  - Generator
  - TestAgent
  - DBAgent
  - CodeReviewer
  - SecurityReviewer
machine_readable_blocks:        # AI 可直接 parse 的块清单
  - "§4 FR.*.contract"          # 每个 FR 的 JSON 契约
  - "§5 NFR.table"              # NFR 量化表
  - "§6 api.openapi"            # OpenAPI 片段
  - "§6.3 error_registry"       # 错误码集中表
  - "§7 data_model"             # 实体 / 不变式 / 索引
  - "§8 acceptance.gherkin"     # Gherkin 验收
schemas:                        # 机器可读块的校验 Schema（CI 强制）
  fr_contract: ../../schemas/spec-contract.schema.json
  error_registry: ../../schemas/error-codes.schema.json
sources_of_truth:               # SSOT 外链；文档中对应节仅做投影展示
  error_registry: ../../config/error_codes.yaml
traceability:                   # 需求可追溯矩阵
  story_to_fr:
    US-001: [FR-01-*]
    US-002: [FR-02-*, FR-03-*]
```

> **强制约束**：
> - §4 每个 FR 的 `contract:` 块必须通过 [`schemas/spec-contract.schema.json`](../../schemas/spec-contract.schema.json) 校验；
> - §6.3 的错误码表仅是 [`config/error_codes.yaml`](../../config/error_codes.yaml) 的**只读投影**，新增/修改错误码必须改 SSOT，文档由脚本同步生成。

### 修订历史

| 版本 | 日期 | 修改人 | 修改摘要 |
|---|---|---|---|
| v0.1.0 | 2026-03-15 | 产品 | 初稿 |
| v1.0.0 | 2026-04-30 | CTO | 首次发布 |
| v2.0.0 | 2026-04-30 | 架构组 | 补齐 FR 契约 / NFR 脚本化 / 错误码枚举 / 不变式 / 降级路径 |

## 1. 引言

### 1.1 目的
定义 TaskFlow 的完整技术规格，为 AI 编程代理提供**精确、无歧义、可验证**的实现依据。
任何模糊表述（如"快"、"好"）均视为 SPEC 缺陷，需回到 Intake 澄清。

### 1.2 范围

**In Scope**：用户管理 / 任务 CRUD / 智能分配 / 状态工作流 / 提醒通知 / 数据统计 / 团队协作 / 系统设置。

**Out of Scope（系统级）**：
- ❌ 财务结算模块
- ❌ HR 人事管理
- ❌ 第三方工具数据迁移（v1.0 不做）
- ❌ iOS/Android 原生 App（仅 Web + PWA）
- ❌ 离线模式（v1.0 不做）

> 模块级 out-of-scope 见每个 FR 表下方 "❌ 本模块不做" 行。

### 1.3 术语定义

| 术语 | 定义 |
|---|---|
| Task | 最小可分配工作单元 |
| Project | 任务的逻辑分组容器 |
| Sprint | 2 周迭代周期 |
| Workspace | 组织级顶层容器 |
| Assignee | 任务执行人（单值） |
| Watcher | 关注者（多值，仅接收通知） |
| RBAC | Role-Based Access Control |

## 2. 总体描述

### 2.1 SMART 目标

| ID | 目标 | 度量 | 期限 |
|---|---|---|---|
| G1 | 任务按时交付率 | 65% → 85% | 上线后 6 个月 |
| G2 | AI 分配推荐接受率 | ≥ 70% | 2026 Q4 |
| G3 | 页面首次加载（LCP） | ≤ 1.5s（P95） | 全量上线 |
| G4 | 同时在线规模 | 500 Workspace / 50k 用户 | 全量上线 |

### 2.2 用户画像

| 角色 | 核心需求 | 使用频率 |
|---|---|---|
| 项目经理 | 任务分配、进度看板、报表 | 每日高频 |
| 开发工程师 | 任务查看、状态更新、工时 | 每日高频 |
| 团队主管 | 工作量统计、跨项目视图 | 每周中频 |
| 产品经理 | 需求录入、验收确认 | 每周中频 |
| 系统管理员 | 权限、集成、监控 | 按需低频 |

### 2.3 系统架构

```mermaid
flowchart LR
  Client[Web / PWA] --> GW[API Gateway: Kong]
  GW --> AuthSvc[Auth Service]
  GW --> TaskSvc[Task Service]
  GW --> NotifySvc[Notify Service]
  GW --> StatSvc[Stats Service]
  GW --> AISvc[AI Recommend Service]
  TaskSvc --> PG[(PostgreSQL 16)]
  TaskSvc --> Redis[(Redis 7)]
  TaskSvc --> ES[(Elasticsearch 8)]
  NotifySvc --> MQ[(RabbitMQ)]
  AISvc -. fallback .-> Manual[Manual Mode]
```

### 2.4 假设与依赖

**假设**：
- 浏览器支持 ES2020+
- 部署于 AWS，可用区 ≥ 2
- 单 Workspace ≤ 200 人

**外部依赖**（含降级策略，详见 §5.3）：
- SendGrid（邮件）
- AWS S3（附件）
- OpenAI GPT-4（NLP 任务解析）
- Auth0（SSO，可选）

## 3. 需求优先级体系

采用 MoSCoW：

| 标记 | 含义 | 占比 |
|---|---|---|
| **M**ust | 核心，无此不可用 | ~60% |
| **S**hould | 首版可降级 | ~20% |
| **C**ould | 资源充裕时做 | ~15% |
| **W**on't | 明确不做 | ~5% |

## 4. 功能需求（FR）

> 每个 FR 必须包含：`id / story / priority / input / output / preconditions / postconditions / errors / idempotency_key / out_of_scope`。
> 下面每节末尾的 `contract:` YAML 块为 **Generator 直接消费的机器可读契约**。

### 4.1 FR-01 用户管理

**User Story**：作为系统管理员，我想要管理成员账号与权限，以确保合适的人拥有合适的访问级别。

| ID | 描述 | 优先级 |
|---|---|---|
| FR-01-01 | 邮箱+密码注册，需邮箱验证 | M |
| FR-01-02 | Google / GitHub OAuth 2.0 | S |
| FR-01-03 | RBAC: Admin / Manager / Member / Viewer | M |
| FR-01-04 | 个人资料（头像、昵称、技能、时区） | S |
| FR-01-05 | 成员邀请（7 天有效链接） | M |
| FR-01-06 | 账号停用/恢复（软删除） | S |

**❌ 本模块不做**：LDAP 集成 / 多因素认证（MFA） / 生物识别 / 密码复杂度自定义策略。

```yaml
contract:
  fr_id: FR-01-01
  endpoint: POST /api/v1/auth/register
  input:
    email: string/email/unique
    password: string/min=8/must_contain=[upper,lower,digit]
    display_name: string/max=100
  output:
    user_id: uuid
    status: "pending_verification"
    verification_expires_at: iso8601
  preconditions:
    - email 未存在于 users 表
  postconditions:
    - users 表新增一行 status='pending_verification'
    - 验证邮件已投递至 SendGrid 队列
  errors:
    - E_EMAIL_EXISTS         # 409
    - E_PASSWORD_WEAK        # 422
    - E_EMAIL_DELIVERY_FAIL  # 502（异步重试，不阻塞注册）
  idempotency_key: email    # 同邮箱 5 分钟内重试视为同一请求
```

### 4.2 FR-02 任务创建

**User Story**：作为项目经理，我想要快速创建结构化任务并设定关键属性。

| ID | 描述 | 优先级 |
|---|---|---|
| FR-02-01 | 标准表单创建 | M |
| FR-02-02 | 自然语言创建（NLP 解析） | S |
| FR-02-03 | 批量创建（CSV / 模板） | C |
| FR-02-04 | 子任务嵌套（无限层级） | M |
| FR-02-05 | 任务模板 | C |
| FR-02-06 | 附件上传（单文件 ≤ 50MB） | S |
| FR-02-07 | Markdown 富文本 | S |

**❌ 本模块不做**：甘特图编辑 / 任务依赖循环检测以外的高级 PERT 分析 / 视频附件转码。

```yaml
contract:
  fr_id: FR-02-01
  endpoint: POST /api/v1/tasks
  input:
    title: string/required/max=200
    project_id: uuid/required
    description: string/max=10000/markdown
    assignee_id: uuid/optional
    priority: enum[urgent,high,medium,low]/default=medium
    due_date: date/optional
    parent_task_id: uuid/optional
    labels: array[string]/max=10
  output:
    task_id: uuid
    status: "todo"
    created_at: iso8601
  preconditions:
    - 调用者在 project_id 下具备 Manager/Member 角色
    - parent_task_id 若非空则必须属于同一 project_id
  postconditions:
    - tasks 表新增一行 status='todo'
    - task_events 写入 type='created'
    - 若 assignee_id 非空 → notifications 写入一条
  errors:
    - E_PROJECT_NOT_FOUND        # 404
    - E_PARENT_CROSS_PROJECT     # 422
    - E_VALIDATION_ERROR         # 422
    - E_FORBIDDEN                # 403
  idempotency_key: "(creator_id, title, project_id, created_within_60s)"
```

### 4.3 FR-03 智能分配（含可单测的权重算法）

**User Story**：作为项目经理，我想要智能推荐最合适的执行人。

| ID | 描述 | 优先级 |
|---|---|---|
| FR-03-01 | 手动分配 | M |
| FR-03-02 | AI 推荐（技能 40% + 负载 30% + 历史 20% + 窗口 10%） | S |
| FR-03-03 | 批量重分配 | S |
| FR-03-04 | 工作量均衡视图 | S |
| FR-03-05 | 约束规则（同人进行中 ≤ 10） | C |

**❌ 本模块不做**：跨 Workspace 借调 / 外包人员池 / 基于情绪的分配。

```yaml
contract:
  fr_id: FR-03-02
  endpoint: POST /api/v1/tasks/{task_id}/recommend-assignee
  algorithm:
    name: weighted_sum_v2.1
    formula: "score = 0.4*skill + 0.3*(1-load) + 0.2*history + 0.1*window"
    inputs:
      skill:   "cosine(task.labels, user.skill_tags)"
      load:    "user.in_progress_count / 10  (clamped to [0,1])"
      history: "avg_cycle_time(user, similar_tasks) normalized inversely"
      window:  "available_hours_next_7d / 40"
    output: "top-3 by score desc, threshold >= 0.5"
  golden_samples:                  # 供 QA 单测权重正确性
    - task: {labels: [python, jwt]}
      candidates:
        - user: u1, skill=0.95, load=0.3, history=0.8, window=0.9 → 0.83
        - user: u2, skill=0.80, load=0.5, history=0.6, window=0.7 → 0.64
      expected_order: [u1, u2]
  fallback:
    on_ai_error: manual_assignment
    on_latency_gt_ms: 2000
```

### 4.4 FR-04 状态工作流

**状态图**：

```
todo → in_progress → in_review → done
  ↕          ↕           ↕        ↓
blocked ← blocked ← blocked   (terminal)
```

**转换规则**：

| from → to | 权限 | 附加条件 |
|---|---|---|
| todo → in_progress | Assignee 本人 | — |
| in_progress → in_review | Assignee | **必须携带 `pull_request_url`** |
| in_review → done | Reviewer | **至少 1 个 approve** |
| * → blocked | 任何相关人 | **必须填写 `reason`** |
| done → * | — | ❌ 禁止回退 |

**❌ 本模块不做**：多阶段 review / 动态可配置工作流（v1.0 固定四态 + blocked）。

```yaml
contract:
  fr_id: FR-04-transition
  endpoint: PATCH /api/v1/tasks/{task_id}/status
  errors:
    - E_FORBIDDEN_TRANSITION   # 403（无权）
    - E_INVALID_TRANSITION     # 409（非法弧）
    - E_MISSING_PR_URL         # 422
    - E_MISSING_BLOCK_REASON   # 422
    - E_MISSING_APPROVAL       # 412
  idempotency_key: "(task_id, target_status, actor_id, 10s window)"
```

### 4.5 FR-05 智能提醒

| ID | 描述 | 优先级 |
|---|---|---|
| FR-05-01 | 截止日期提醒（1/3 天/自定义） | M |
| FR-05-02 | 状态变更通知 | M |
| FR-05-03 | @提及通知 | M |
| FR-05-04 | 逾期预警 | S |
| FR-05-05 | 通道配置（站内/邮件/Webhook） | S |
| FR-05-06 | 免打扰时段 | C |

**❌ 本模块不做**：短信 / 电话呼叫 / 微信服务号推送。

**EARS 规则**：
- **When** 截止日期 ≤ 设定天数，**the system shall** 向 Assignee 发送提醒。
- **When** 任务被分配，**the system shall** 立即通知被分配人。
- **When** 任务逾期且状态 ≠ done，**the system shall** 每日 09:00 通知 Assignee + Manager。
- **If** 接收人处于免打扰时段，**the system shall** 延迟至时段结束后合并推送。

### 4.6 FR-06 数据统计

| ID | 描述 | 优先级 |
|---|---|---|
| FR-06-01 | 项目仪表盘（完成率、燃尽图） | M |
| FR-06-02 | 成员工作量统计 | S |
| FR-06-03 | 周转时间分析 | S |
| FR-06-04 | 逾期率趋势 | S |
| FR-06-05 | 报表导出（PDF/CSV） | C |
| FR-06-06 | Sprint 回顾数据 | C |

**❌ 本模块不做**：跨 Workspace 对比 / 自定义 SQL 查询 / 实时流式 BI。

### 4.7 FR-07 团队协作

| ID | 描述 | 优先级 |
|---|---|---|
| FR-07-01 | 任务评论（Markdown + @） | M |
| FR-07-02 | 实时协作编辑 | C |
| FR-07-03 | 文件共享 | S |
| FR-07-04 | 关注机制（Watch） | S |
| FR-07-05 | 团队公告 | C |
| FR-07-06 | Slack / 飞书 Webhook | S |

**❌ 本模块不做**：视频会议 / 即时语音 / 屏幕共享。

### 4.8 FR-08 系统设置

| ID | 描述 | 优先级 |
|---|---|---|
| FR-08-01 | Workspace 基本设置 | M |
| FR-08-02 | 自定义字段 | S |
| FR-08-03 | 自动化规则引擎 | S |
| FR-08-04 | Webhook 配置 | S |
| FR-08-05 | 数据备份与导出 | S |
| FR-08-06 | 审计日志 | M |

**❌ 本模块不做**：插件市场 / 二次开发 SDK / 自定义脚本执行。

## 5. 非功能需求（NFR，可复现验证）

> 每条 NFR 必须给出：**阈值 / 样本规模 / 测试脚本路径 / 通过条件**。
> 指标若不可复现 → 视为 SPEC 缺陷，必须打回。

### 5.1 性能

| 指标 | 阈值 | 样本/负载 | 测试脚本 | 通过条件 |
|---|---|---|---|---|
| API P95 延迟 | ≤ 200 ms | 1k RPS × 10 min | `tests/perf/api_p95.jmx` | P95 实测 ≤ 200 ms，错误率 < 0.1% |
| API P99 延迟 | ≤ 500 ms | 同上 | 同上 | P99 ≤ 500 ms |
| LCP | ≤ 1.5 s | Lighthouse CI × 3 次均值 | `tests/perf/lighthouse.ci.yml` | score ≥ 90 |
| 并发在线 | ≥ 10k | 阶梯 1k→10k × 30 min | `tests/perf/concurrency.k6.js` | 无 5xx，延迟维持 §5.1.1 |
| DB 单查询 P95 | ≤ 50 ms | 慢查询日志 7 天样本 | `scripts/pg_slow_check.sql` | 无超阈查询 |
| WS 消息延迟 | ≤ 100 ms | 1k 客户端 × 5 min | `tests/perf/ws_latency.py` | P95 ≤ 100 ms |

### 5.2 安全

| 指标 | 要求 | 验证脚本 | 通过条件 |
|---|---|---|---|
| 传输加密 | TLS 1.3 + HSTS | `scripts/sec/ssl_labs.sh` | SSL Labs 评级 A+ |
| 密码存储 | bcrypt cost=12 | `tests/sec/bcrypt_cost.py` | 扫描无明文 / MD5 / SHA1 残留 |
| Session | JWT 24h + RT 7d | `tests/sec/jwt_expiry.py` | 过期 token 全部 401 |
| 输入校验 | 全白名单 + 参数化 SQL | `scripts/sec/zap_scan.sh` | 0 个 High/Critical |
| RBAC | 资源级鉴权 | `tests/sec/rbac_matrix.py` | 64 条权限矩阵全绿 |
| 审计日志 | append-only | `tests/sec/audit_immutable.py` | UPDATE/DELETE 失败 |
| Workspace 隔离 | 行级安全（RLS） | `tests/sec/rls_cross_tenant.py` | 跨租户访问 100% 拒绝 |

### 5.3 可靠性（含显式降级路径）

| 指标 | 要求 | 验证 |
|---|---|---|
| 可用性 | ≥ 99.9% / 月 | SLO 报表 |
| RPO | ≤ 5 min | 周度灾备演练 `scripts/dr/restore_drill.sh` |
| RTO | ≤ 30 min | 故障切换演练 |
| 备份 | 每日全量 + 每小时增量 | `scripts/dr/backup_verify.sh` |
| Pod 自愈 | 60 s 内重启 | 混沌实验 `tests/chaos/pod_kill.yml` |

**降级路径（primary → fallback → static）**：

| 依赖/能力 | primary | fallback | static | 触发条件 |
|---|---|---|---|---|
| AI 分配推荐 | OpenAI GPT-4 | 本地规则引擎（技能+负载） | 手动分配表单 | primary 连续 3 次 5xx 或 > 2s |
| 邮件通知 | SendGrid | AWS SES | 站内信 + 红点 | primary 5 min 失败率 > 20% |
| 附件存储读 | S3 | S3 跨区副本 | 只读禁下载 + Banner | primary 5xx |
| NLP 任务解析 | OpenAI | 本地 spaCy | 标准表单 | primary 超时 2s |
| 全文搜索 | Elasticsearch | PostgreSQL `ILIKE` | 关闭搜索入口 | ES 集群红色 |

### 5.4 可扩展性

| 指标 | 要求 | 验证 |
|---|---|---|
| 水平扩展 | 无状态 + K8s HPA | `tests/scale/hpa_load.sh` |
| 数据规模 | 单 Workspace 100 万任务无劣化 | `tests/scale/big_data_seed.py` |
| API 限流 | 用户 100/min、Workspace 1000/min | `tests/scale/rate_limit.py` |

## 6. 接口规范

### 6.1 总则

- Base URL：`https://api.taskflow.io/v1`
- 认证：`Authorization: Bearer <JWT>`
- Content-Type：`application/json`
- 分页：Cursor-based（`?cursor=&limit=`，limit ≤ 100）
- 时间：ISO 8601 UTC（服务端统一 UTC 存储，前端按用户 `timezone` 渲染）
- **幂等**：所有 POST/PATCH/DELETE 支持 `Idempotency-Key` 请求头，服务端以 (key, route, body_hash) 去重，保留 24h
- 并发：所有可变资源支持 `If-Match: <etag>` 乐观锁；冲突返回 409 `E_CONFLICT`

### 6.2 OpenAPI 片段（节选，完整见 `interfaces.yaml`）

```yaml
openapi: 3.1.0
info: { title: TaskFlow API, version: 1.0.0 }
components:
  securitySchemes:
    bearerAuth: { type: http, scheme: bearer, bearerFormat: JWT }
  schemas:
    ErrorResponse:
      type: object
      required: [code, message]
      properties:
        code:    { type: string, description: "业务错误码，详见 §6.3" }
        message: { type: string, description: "人类可读描述" }
        details:
          type: array
          items:
            type: object
            properties:
              field:  { type: string }
              reason: { type: string }
        trace_id: { type: string, description: "用于日志追踪" }
paths:
  /api/v1/tasks:
    post:
      operationId: createTask
      security: [{ bearerAuth: [] }]
      parameters:
        - in: header
          name: Idempotency-Key
          schema: { type: string }
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: '#/components/schemas/CreateTaskRequest' }
      responses:
        '201': { description: Created }
        '403': { $ref: '#/components/responses/Forbidden' }
        '404': { $ref: '#/components/responses/NotFound' }
        '409': { $ref: '#/components/responses/Conflict' }
        '422': { $ref: '#/components/responses/ValidationError' }
        '429': { $ref: '#/components/responses/RateLimited' }
```

（完整端点：`createTask` / `listTasks` / `updateTaskStatus` / `recommendAssignee` / `getProjectStatistics` 等见 `interfaces.yaml`）

### 6.3 错误码集中表（Error Code Registry）

> **唯一事实来源（SSOT）**：[`config/error_codes.yaml`](../../config/error_codes.yaml)
> **校验 Schema**：[`schemas/error-codes.schema.json`](../../schemas/error-codes.schema.json)
> 下表仅为该 YAML 的**只读投影**，供人类快速查阅；AI 生成客户端 / 测试用例 / i18n 时，必须直接读取上述 YAML，禁止以文档为源。
> 新增错误码流程：① 改 YAML → ② CI 通过 Schema 校验 → ③ 运行 `scripts/sync_error_table.py` 回灌本节表格。

<!-- BEGIN: ERROR_TABLE_AUTOGEN (source: config/error_codes.yaml) -->
<!-- 本区域由 scripts/sync_error_table.py 自动生成，源文件: config/error_codes.yaml (version=1, updated_at=2026-04-30)；请勿手工编辑，修改请改 SSOT。 -->

| code | HTTP | 分类 | 含义（中文） | 触发 | 重试策略 |
|---|---|---|---|---|---|
| `E_VALIDATION_ERROR` | 422 | validation | 参数校验失败 | 格式不符 / 范围越界 / 必填缺失 | 不重试 |
| `E_PASSWORD_WEAK` | 422 | validation | 密码强度不足 | 注册 / 修改密码 | 不重试 |
| `E_PARENT_CROSS_PROJECT` | 422 | validation | 父任务跨项目 | 子任务创建 | 不重试 |
| `E_MISSING_PR_URL` | 422 | validation | 进入评审必须提供 PR 链接 | 状态 → in_review | 不重试 |
| `E_MISSING_BLOCK_REASON` | 422 | validation | 阻塞必须填写原因 | 状态 → blocked | 不重试 |
| `E_PROJECT_NOT_FOUND` | 404 | not_found | 项目不存在 | 任务 CRUD | 不重试 |
| `E_EMAIL_EXISTS` | 409 | conflict | 邮箱已注册 | 注册重复 | 不重试 |
| `E_INVALID_TRANSITION` | 409 | conflict | 非法状态转换 | 工作流越弧 | 不重试 |
| `E_CONFLICT` | 409 | conflict | 乐观锁冲突，请重新获取最新版本 | If-Match ETag 不匹配 | 重新读取最新版本后重试 1 次 |
| `E_FORBIDDEN` | 403 | authorization | 无权限执行该操作 | RBAC 检查未通过 | 不重试 |
| `E_FORBIDDEN_TRANSITION` | 403 | authorization | 无权执行此状态转换 | 工作流权限不足 | 不重试 |
| `E_MISSING_APPROVAL` | 412 | precondition | 完成前至少需要一个 approve | 状态 → done | 不重试 |
| `E_RATE_LIMITED` | 429 | rate_limit | 请求过于频繁，请稍后再试 | 超过 user/workspace 配额 | 按 Retry-After 头等待后重试 |
| `E_EMAIL_DELIVERY_FAIL` | 502 | dependency | 邮件投递失败 | SendGrid 5xx | 异步指数退避（客户端无感） |
| `E_AI_SERVICE_UNAVAILABLE` | 503 | dependency | AI 推荐服务暂不可用，已降级为手动分配 | OpenAI 连续 3 次 5xx 或超时 > 2s | 不重试 |
| `E_INTERNAL` | 500 | internal | 系统内部错误，请稍后重试或联系管理员 | 未分类异常兜底 | 不重试 |

<!-- END: ERROR_TABLE_AUTOGEN -->

## 7. 数据模型

### 7.1 实体（User / Project / Task / Comment / Notification）

> 字段类型、必填、约束保持 v1.0 定义，此处仅列 v2.0 新增/加强部分。完整 DDL 见 `db/migrations/`.

#### 7.1.1 Task（增强：不变式 + 索引 + 软删除）

| 字段 | 类型 | 必填 | 约束 |
|---|---|---|---|
| id | UUID | ✓ | PK |
| project_id | UUID | ✓ | FK→Project, NOT NULL |
| parent_task_id | UUID | | FK→Task(同 project) |
| title | VARCHAR(200) | ✓ | NOT BLANK |
| status | ENUM | ✓ | todo/in_progress/in_review/done/blocked |
| priority | ENUM | ✓ | urgent/high/medium/low |
| assignee_id | UUID | | FK→User |
| progress | INT | | CHECK 0..100 |
| due_date | DATE | | |
| deleted_at | TIMESTAMP | | 软删除标记 |
| version | INT | ✓ | 乐观锁，默认 0 |

**不变式（invariants，DB/服务双重保证）**：
- `INV-T1` `parent_task_id.project_id = self.project_id`（DB 触发器）
- `INV-T2` `status='done' ⟹ completed_at IS NOT NULL`
- `INV-T3` `status 转换只允许 §4.4 工作流定义的弧`（服务层校验 + 审计）
- `INV-T4` `deleted_at IS NOT NULL ⟹ 所有 API 默认过滤`（RLS 策略）
- `INV-T5` `status='done'` 后禁止修改 title / description（服务层 + 审计）

**索引**：
- `idx_task_project_status` (project_id, status) — 看板查询
- `idx_task_assignee_status` (assignee_id, status) WHERE deleted_at IS NULL — 我的任务
- `idx_task_due` (due_date) WHERE status != 'done' — 逾期扫描
- `idx_task_parent` (parent_task_id) — 子任务展开
- GIN `idx_task_labels` ON (labels jsonb_path_ops) — 标签筛选

**软删除策略**：
- `DELETE /tasks/{id}` → 设 `deleted_at`，保留 30 天
- 所有查询默认 `deleted_at IS NULL`
- `hard_delete` 仅 Admin 操作且写审计

**迁移策略**：
- `status` 枚举扩展：必须先加值 → 双读双写 → 迁移数据 → 下线旧值（最少 2 个发布周期）
- 字段删除：先标记 deprecated（响应不返回）→ 迁移 → 下线

#### 7.1.2 其余实体不变式

| 实体 | 不变式 |
|---|---|
| User | `INV-U1` email 唯一且小写存储；`INV-U2` status='suspended' 禁止登录 |
| Project | `INV-P1` owner 必须是 Workspace 成员；`INV-P2` archived 后禁止新建 Task |
| Comment | `INV-C1` is_edited=true ⟹ updated_at > created_at |
| Notification | `INV-N1` 一旦 is_read=true，不允许改回 false |

### 7.2 关系（ER）

```mermaid
erDiagram
  Workspace ||--o{ Project : contains
  Project   ||--o{ Task : contains
  Task      ||--o{ Task : sub_of
  Task      ||--o{ Comment : has
  Task      }o--o{ User : watchers
  User      ||--o{ Task : assigned
  User      ||--o{ Comment : authored
  User      ||--o{ Notification : receives
  User      }o--o{ Workspace : member
  User      }o--o{ Project : member
```

## 8. 验收标准（Gherkin）

> QA 的 `test_report.md` 必须覆盖下列全部 Scenario，每条可追溯到一个 FR。

### 8.1 用户注册

```gherkin
Feature: 用户注册

  Scenario: 新用户成功注册
    Given 邮箱 "newuser@example.com" 未注册
    When 提交邮箱 "newuser@example.com"、密码 "Abc12345!"、昵称 "新用户"
    Then 返回 201
    And SendGrid 队列出现一封验证邮件
    And users 表状态为 "pending_verification"

  Scenario: 邮箱重复
    Given 邮箱 "a@b.com" 已注册
    When 以 "a@b.com" 再次注册
    Then 返回 409，code="E_EMAIL_EXISTS"
    And 不投递任何邮件
```

### 8.2 任务创建 & AI 分配（含算法权重单测）

```gherkin
Feature: AI 智能分配 - 权重正确性

  Scenario Outline: 给定候选输入，返回排序正确
    Given 任务 "t1" labels = ["python","jwt"]
    And 候选 <uid> 的 skill=<s>, load=<l>, history=<h>, window=<w>
    When 调用 recommendAssignee
    Then 该候选的 score 约等于 <expected>（误差 ≤ 0.01）

    Examples:
      | uid | s    | l   | h   | w   | expected |
      | u1  | 0.95 | 0.3 | 0.8 | 0.9 | 0.83     |
      | u2  | 0.80 | 0.5 | 0.6 | 0.7 | 0.64     |

  Scenario: AI 服务故障时降级
    Given OpenAI 连续 3 次返回 5xx
    When 用户请求推荐
    Then 返回 503, code="E_AI_SERVICE_UNAVAILABLE", fallback="manual_assignment"
    And 手动分配入口可用
```

### 8.3 状态工作流

```gherkin
Feature: 状态转换

  Scenario: in_progress → in_review 必须带 PR
    Given 任务 "t1" 状态 in_progress
    When Assignee 将状态改为 in_review 且未提供 pull_request_url
    Then 返回 422, code="E_MISSING_PR_URL"

  Scenario: done → todo 被拒
    Given 任务 "t1" 状态 done
    When 尝试改为 todo
    Then 返回 409, code="E_INVALID_TRANSITION"
```

### 8.4 智能提醒

```gherkin
Feature: 逾期每日提醒

  Scenario: 逾期任务每日 09:00 通知
    Given 任务 "t1" 截止 "2026-04-28"，状态 in_progress
    And 当前时间 "2026-04-30 09:00"
    When 定时扫描触发
    Then Assignee 收到一条逾期提醒
    And Manager 收到一条汇总报告
```

## 9. 开发约束

### 9.1 技术栈

| 层 | 选型 | 版本下限 | 理由 |
|---|---|---|---|
| 后端 | FastAPI | 0.110 | 异步 + OpenAPI 自动生成 |
| 语言 | Python | 3.12 | typing + perf |
| 前端 | React + TS | 18.3 / 5.4 | 类型安全 + Concurrent |
| DB | PostgreSQL | 16 | JSONB + RLS |
| 缓存 | Redis | 7.2 | Streams + Pub/Sub |
| 搜索 | Elasticsearch | 8.12 | 全文 + 聚合 |
| MQ | RabbitMQ | 3.13 | DLX |
| 编排 | Kubernetes | 1.29 | HPA |
| CI/CD | GitHub Actions | — | — |

### 9.2 合规

| 项 | 要求 |
|---|---|
| GDPR | 数据导出 / 删除 API |
| SOC 2 Type II | 访问控制 + 不可变审计 |
| 数据本地化 | 中国大陆用户数据存中国大陆 |
| WCAG 2.1 AA | 前端无障碍 |
| OWASP Top 10 | 全栈安全编码 |

### 9.3 第三方（含 SLA 与降级）

| 服务 | 用途 | SLA | 降级 |
|---|---|---|---|
| SendGrid | 邮件 | 99.95% | → AWS SES → 站内信 |
| AWS S3 | 附件 | 99.99% | 跨区副本 → 只读 |
| OpenAI | NLP/推荐 | best-effort | 本地 spaCy / 规则引擎 |
| GitHub/GitLab | Webhook | 非阻塞 | 异步重试队列 |
| Slack/飞书 | 推送 | 最终一致 | 日终汇总 |

### 9.4 开发规范

| 项 | 要求 |
|---|---|
| 代码风格 | Ruff (Black+isort) / ESLint + Prettier |
| 提交 | Conventional Commits |
| 分支 | GitFlow |
| 评审 | PR ≥ 1 Approve；Critical 模块 ≥ 2 |
| 测试 | 单测 ≥ 80%；API 端点全覆盖 |
| 文档 | API 变更同步 `interfaces.yaml` |
| 版本化 | 破坏性变更走 `/v2`；旧版下线需 6 个月公告 |

## 10. 附录

### 10.1 术语表

| 缩写 | 全称 |
|---|---|
| SPEC | Technical Specification |
| FR / NFR | Functional / Non-Functional Requirement |
| AC / DoD | Acceptance Criteria / Definition of Done |
| RLS | Row-Level Security |
| RPO / RTO | Recovery Point / Time Objective |
| HPA | Horizontal Pod Autoscaler |
| LCP | Largest Contentful Paint |

### 10.2 与 Harness Engineering 流水线的对齐

- 本 SPEC 由 Architect 在 **G1_Plan 出口**产出（必须附 `intake.user_confirmed_at`）；
- Generator 在 §4 `contract:` 块上直接消费；
- QA 在 §5 NFR 脚本与 §8 Gherkin 上直接执行；
- DB-Agent 在 §7 不变式与索引上直接生成迁移脚本；
- CodeReviewer / SecurityReviewer 在 §6.3 错误码表与 §5.2 安全矩阵上比对代码。

### 10.3 SPEC 同构声明

本样例为项目**唯一 SPEC 结构基线**。任何 `artifacts/<task_id>/spec.md`：
- 章节编号 / 标题必须与 §0–§10 一致；
- 机器可读块（§0 `machine_readable_blocks` 声明）必须存在且结构兼容；
- 缺失任一必备块 → G1_Plan 出口校验 FAIL，TaskCard 不得进入 FROZEN。
