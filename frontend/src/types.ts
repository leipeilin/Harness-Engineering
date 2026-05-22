// 与后端 web/server.py 的 Pydantic 模型一一对应
// 任何字段调整都要求两端同步更新

export type TaskStatus =
  | "INTAKE"
  | "RUNNING"
  | "CLARIFYING"
  | "REVIEWING"
  | "RECOVERABLE_FAILED"
  | "DONE"
  | "FAILED"
  | string; // 兜底兼容未知后端状态

export type FailureCategory = "TRANSIENT" | "EXHAUSTED" | "FATAL";

// Phase 2i：面向用户的失败摘要（后端 _build_failure_summary 产出）
export interface FailureSummary {
  user_message?: string;
  failed_gate?: string;
  failed_agent?: string;
  business_stage?: string;
  agent_verdict?: string;
  agent_reason?: string;
  debugger_root_cause?: string;
  debugger_suggestion?: string;
}

export interface Task {
  id: string;
  title: string;
  status: TaskStatus;
  current_gate: string;
  created_at: string;
  updated_at: string;
  cost_used_usd: number;
  budget_usd: number;
  requirement?: string;
  clarification_answer?: string | null;
  clarification_questions?: string[] | null;
  // Phase 2h：失败信息（仅在 FAILED / RECOVERABLE_FAILED 状态时填充）
  failure_reason?: string | null;
  failure_category?: FailureCategory | null;
  is_recoverable?: boolean;
  auto_retry_attempts?: number;
  // Phase 2i：面向用户的聚合摘要
  failure_summary?: FailureSummary | null;
}

export interface TaskEvent {
  id: number | null;
  seq: number;
  kind: string;
  gate: string | null;
  agent: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface Artifact {
  path: string;
  owner_agent: string;
  size_bytes: number;
  hash: string;
  created_at: string;
}

export interface LLMCall {
  id: number | null;
  agent: string;
  gate: string | null;
  model: string;
  tokens_in: number;
  tokens_out: number;
  usd: number;
  cache_hit: boolean;
  status: string;
  duration_ms: number;
  created_at: string;
}

export interface SpecRevision {
  id: number | null;
  task_id: string;
  version: number;
  status: string;
  feedback: string | null;
  spec_content: string;
  interfaces_content: string;
  feasibility_content: string;
  impl_plan_content: string;
  created_at: string;
}

export interface GlobalStats {
  total_tasks: number;
  done: number;
  failed: number;
  running: number;
  total_cost_usd: number;
}

// Phase 3: 代码变更补丁集 (Generator 输出的 patch_set.json 与后端接口对齐)
export type PatchOp = "keep" | "modify" | "add" | "delete";

export interface PatchSetSummaryStats {
  keep?: number;
  modify?: number;
  add?: number;
  delete?: number;
  skipped?: number;
}

export interface PatchEntry {
  path: string;
  op: PatchOp;
  added: number;
  removed: number;
  diff?: string;        // 仅在详情/latest 接口中返回
  old_size?: number;
  new_size?: number;
}

export interface PatchSetSummary {
  round: number;
  is_rewind: boolean;
  generated_at: string;
  summary: PatchSetSummaryStats;
  response_to_debugger: string;
  file_count: number;
  files: PatchEntry[];      // 列表接口不含 diff
}

export interface PatchSet extends PatchSetSummary {
  task_id: string;
  files: PatchEntry[];      // 详情接口含 diff 文本
}

// P1：沙箱运行报告（后端 RuntimeReport 输出的 runtime.json）
export type SandboxFailureClass =
  | "ok"
  | "env_fail"
  | "boot_fail"
  | "runtime_business_err"
  | "disabled"
  | "unsupported";

export type SandboxRuntimeKind =
  | "python_http"
  | "python_cli"
  | "node_vite"
  | "static_html"
  | "unknown";

export interface RuntimeReport {
  failure_class: SandboxFailureClass;
  runtime_kind: SandboxRuntimeKind;
  isolation: string;
  port: number | null;
  preview_url: string | null;
  probe_path: string;
  probe_status_code: number | null;
  pid: number | null;
  container_id: string | null;
  exit_code: number | null;
  duration_sec: number;
  env_retry_count: number;
  cpu_limit: number;
  mem_limit_mb: number;
  wall_timeout_sec: number;
  log_tail: string;
  error_message: string;
  diagnostics: string[];
  debugger_hint: string;
}

// SSE 推送的消息类型（联合类型，覆盖 server.py 中所有分支）
export type SSEMessage =
  | { type: "event"; seq: number; kind: string; gate: string | null; agent: string | null; payload: Record<string, unknown>; created_at: string }
  | { type: "status"; status: TaskStatus; current_gate: string }
  | { type: "done"; task_id: string }
  | { type: "error"; message: string }
  | { type: "ping" };

// 9-Gate 流水线的固定阶段定义（与 docs / orchestrator 一致）
export interface GateDef {
  code: string;        // G0..G8
  name: string;        // Intake/Plan/...
  fullName: string;    // 中文长名
  description: string;
}

export const GATE_DEFS: readonly GateDef[] = [
  { code: "G0", name: "Intake",   fullName: "需求录入", description: "解析用户需求并生成 TaskCard" },
  { code: "G1", name: "Plan",     fullName: "任务拆解", description: "Planner 拆分子任务" },
  { code: "G2", name: "Arch",     fullName: "架构设计", description: "Architect 输出 Spec / 接口 / 可行性" },
  { code: "G3", name: "Gen",      fullName: "代码生成", description: "Generator 生成业务代码" },
  { code: "G4", name: "Review",   fullName: "代码审查", description: "Code Reviewer 审查质量" },
  { code: "G5", name: "Security", fullName: "安全审查", description: "Security Reviewer 审查风险" },
  { code: "G6", name: "QA",       fullName: "测试验证", description: "QA 编写并执行测试" },
  { code: "G7", name: "Debug",    fullName: "缺陷修复", description: "Debugger 闭环失败用例" },
  { code: "G8", name: "Deliver",  fullName: "交付归档", description: "Observer 生成交付物" },
] as const;

export function gateIndex(gateCode: string | null | undefined): number {
  if (!gateCode) return -1;
  // 兼容两种命名风格：
  //   - 短码：G0 / G1 / ... / G8（前端展示风格）
  //   - 长码：G0_Intake / G1_Plan / ...（后端 orchestrator 内部）
  const code = gateCode.split("_")[0];
  const i = GATE_DEFS.findIndex((g) => g.code === code);
  return i;
}

// UI 内部使用的对话消息（与 SSE event 不是一个东西，由 store 派生）
export type ChatRole = "system" | "agent" | "user" | "card";

// P3：代码版本（timeline 分叉点）
export interface CodeRevisionSummary {
  id: number;
  task_id: string;
  version: number;
  trigger: "generator" | "manual" | "debugger" | string;
  round_no: number | null;
  file_count: number;
  total_bytes: number;
  summary: string;
  created_at: string | null;
}

export interface CodeRevisionDetail extends CodeRevisionSummary {
  files_manifest: Record<string, { hash: string; size: number }>;
  diff_unified: string;
}

export interface BaseMessage {
  id: string;
  role: ChatRole;
  ts: number;
}
export interface TextMessage extends BaseMessage {
  role: "system" | "agent" | "user";
  text: string;
  agent?: string | null;
  gate?: string | null;
}
export interface CardMessage extends BaseMessage {
  role: "card";
  card:
    | { type: "clarification"; questions: string[] }
    | { type: "spec_review"; revision: SpecRevision }
    | { type: "done"; taskId: string }
    | { type: "failed"; message: string }
    | { type: "recoverable";
        reason: string;
        category: FailureCategory;
        gate: string;
        autoRetryAttempts: number;
        summary?: FailureSummary | null;
      }
    | { type: "patch_set"; patchSet: PatchSet }
    | { type: "runtime"; runtime: RuntimeReport }
    | { type: "code_revision"; revision: CodeRevisionSummary }
    | { type: "gate_progress"; gate: string; status: "started" | "completed" };
}
export type ChatMessage = TextMessage | CardMessage;

// Composer 的输入态（决定输入框语义）
export type ComposerMode =
  | { kind: "idle" }                 // 无任务 → 提交需求
  | { kind: "clarifying"; taskId: string }
  | { kind: "reviewing"; taskId: string; revision: SpecRevision }
  | { kind: "running"; taskId: string }   // 任务在跑，禁用
  | {
      kind: "recoverable";              // 可重试失败：输入可选反馈，点击重试/放弃
      taskId: string;
      reason: string;
      category: FailureCategory;
      gate: string;
      autoRetryAttempts: number;
      summary?: FailureSummary | null;
    }
  | { kind: "terminal"; taskId: string; status: "DONE" | "FAILED" }; // 终态
