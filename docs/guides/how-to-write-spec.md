# 如何为 AI 编程代理编写 SPEC（方法论指南）

> 读者对象：**人类**架构师 / Planner / Reviewer。
> 本文档不是样例，也不被 AI 流水线直接消费。AI 消费的 SPEC 样例见 [`docs/samples/spec-sample-taskflow.md`](../samples/spec-sample-taskflow.md)。
> 本文档职责：讲清"为什么这样写 SPEC"以及"每个字段的方法论依据"。

## 1. 引言：SPEC 对 AI 辅助开发的重要性

### 1.1 为什么 AI 开发需要高质量 SPEC

在 AI 辅助开发时代，技术规格说明书（SPEC）从"团队沟通契约"转变为"人类意图与 AI 编程助手之间的翻译协议"。
一份高质量 SPEC 把模糊业务需求转化为 AI 可精确执行的结构化指令，从根本上减少代码"幻觉"。

经验法则：**投入在 SPEC 上的 1 小时，可节省 AI 编码阶段 3–5 小时的调试与返工**。其核心价值有三：

1. 为 AI 提供明确执行边界，避免模糊地带自由发挥；
2. 结构化需求契合 AI 的 token 处理机制，信息密度更高；
3. 可验证的验收标准让 AI 输出具备客观评判依据。

### 1.2 行业标准

| 对比维度 | IEEE 830-1998 | ISO/IEC/IEEE 29148:2018 |
|---|---|---|
| 定位 | 推荐实践 | 国际标准 |
| 需求层次 | 单层 SRS | StRS / SyRS / SRS 三层 |
| 属性要求 | 八大特性 | 五大属性 + 验证方法 |
| 适用场景 | 传统瀑布 | 敏捷 + AI 辅助 |

### 1.3 AI 编程助手的理解特点

- **上下文窗口有限**：即使 1M tokens，也应追求**最高信息密度**。
- **偏好结构化**：JSON/YAML/表格/Gherkin 优于散文。
- **拒绝模糊修饰词**："快"、"好"、"现代化"必须替换为量化指标。

## 2. SMART 原则（目标设定）

| 维度 | 含义 | 反例 | 正例 |
|---|---|---|---|
| S | 具体 | 提高速度 | API P95 ≤ 200ms |
| M | 可测 | 体验好 | NPS ≥ 70 |
| A | 可行 | 零延迟 | 平均 < 50ms |
| R | 相关 | 支持 VR | 移动端适配 |
| T | 时限 | 尽快 | 2026 Q3 前上线 |

**要点**：
- 避免主观形容词；
- 每个目标附验证方法（测试/演示/分析）；
- 目标间不得冲突（如"最低成本"+"最高性能"）。

## 3. 功能需求：用户故事 + 用例

### 3.1 用户故事

> **作为** [角色]，**我想要** [动作]，**以便** [业务价值]。

每个故事必须带明确 AC；AC 针对故事，DoD 是团队通用质量门禁。

### 3.2 用例结构

```
[ID] UC-001 用户登录
[优先级] P0 - Must Have
[前置条件] 用户已完成注册并激活
[触发] 访问登录页
[基本流程] 1..n
[扩展流程] 5a, 5b, 5c
[后置条件] session 建立，JWT 24h
```

### 3.3 优先级（MoSCoW）

| 优先级 | 标记 | 含义 | 占比建议 |
|---|---|---|---|
| P0 | Must | 核心 | ~60% |
| P1 | Should | 重要 | ~20% |
| P2 | Could | 锦上添花 | ~15% |
| P3 | Won't | 明确排除 | ~5% |

## 4. 非功能需求（NFR）

必须量化。四大类：**性能 / 安全 / 可靠性 / 扩展性**。
每条 NFR 给出：阈值、样本、测试脚本路径、通过条件。

### EARS 句式

- **普适**：The system shall [行为]。
- **事件**：When [事件], the system shall [行为]。
- **状态**：While [状态], the system shall [行为]。
- **可选**：Where [条件], the system shall [行为]。
- **否定**：If [条件] is not met, the system shall [行为]。

## 5. 接口规范：OpenAPI 十条

1. 路径 kebab-case：`/task-assignments`
2. 属性 snake_case：`created_at`
3. 唯一 operationId：`createTask`
4. 全局 Schema 复用 `$ref`
5. 严格 HTTP 语义：201/404/422
6. Cursor 分页
7. JWT 安全定义
8. URL 版本号：`/api/v1/...`
9. 统一错误结构 `{code, message, details, trace_id}`
10. 字段必须有 `description`

## 6. 数据模型 & 验收

### 6.1 实体定义清单

字段名 / 类型 / 必填 / 默认值 / 约束；关系（1:1 / 1:N / M:N）；不变式（DB + 服务双重保证）；索引与软删除策略。

### 6.2 AC vs DoD

- **AC**：对特定用户故事的客观完成条件。
- **DoD**：团队级通用质量门禁（PR Review / 单测 ≥80% / API 文档更新 / 无 Critical 告警）。

### 6.3 Gherkin

```gherkin
Feature: 用户任务创建
  Scenario: 成功创建带截止日期的任务
    Given 用户已登录且拥有"项目经理"角色
    When 提交创建任务
    Then 返回 201
    And 任务出现在"待办"列
```

## 7. AI 友好编写技巧

### 7.1 SCOPE 方法

- **S**tructure：技术栈 / 项目结构
- **C**onstraints：边界 / 排除项
- **O**bjectives：SMART 目标
- **P**rocess：工作流 / 状态
- **E**xamples：I/O 示例

### 7.2 ANMS 模板

Ch1 基础信息 / Ch2 EARS 需求 / Ch3 Mermaid 架构 / Ch4 Gherkin 验收 / Ch5 测试策略 / Ch6 设计原则。

### 7.3 Spec-Driven Development (SDD)

Specify → Plan → Tasks → Implement。
Kiro IDE 采用此模式，强制生成 `requirements.md` / `design.md` / `tasks.md`。

### 7.4 SPEC 应包含 / 应排除

| 包含 | 排除 |
|---|---|
| 技术栈声明 | 模糊质量词（"快"/"好"） |
| 用户场景 | 具体伪代码实现细节 |
| 量化成功标准 | 未经验证的技术假设 |
| 假设与依赖 | 团队内部八卦 / 历史评论 |

## 8. 与 Harness Engineering 流水线的对接

- **Intake 前置（User-in-the-Loop）**：SPEC 产出前必须有 `intake.user_confirmed_at`（见 [01-需求与规格.md §2.4](../01-需求与规格.md)）。
- **机器可读优先**：任何需要被 Generator / QA / DB-Agent 直接消费的信息，写入样例中 `contract:` 或表格，不要仅存在于散文中。
- **结构同构**：所有 `artifacts/<task_id>/spec.md` 必须与 [`docs/samples/spec-sample-taskflow.md`](../samples/spec-sample-taskflow.md) §0–§10 章节同构。

## 9. 参考文献

1. 博客园，软件需求规格说明书（SRS）模板
2. WildArt, Software Requirements Specification IEEE 830
3. IEEE/ISO/IEC 29148-2018
4. ReqView, ISO/IEC/IEEE 29148 Templates
5. Forte Group, Specification Engineering: The Non-Negotiable Prerequisite for AI Code
6. Agile Pain Relief, Definition of Done vs User Stories vs Acceptance Criteria
7. APIMatic, 14 Best Practices to Write OpenAPI
8. Atlassian, What is Acceptance Criteria
9. AltexSoft, Nonfunctional Requirements
10. JAF Consulting, Writing SMART Requirements
11. Fern, API Design Best Practices (2026)
12. IdeaPlan, AI Coding Agent Specs: The SCOPE Method (2026)
13. DEV Community, ANMS: A Spec Template Built for AI
14. GitHub Blog, Spec-Driven Development with AI (2025-09)
15. Kiro Docs, Specs
