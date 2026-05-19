/**
 * config.js — 全局常量与配置
 * 所有魔法字符串统一在此定义，避免散落在各模块中
 */

/** API 基础路径（同源部署时为空字符串） */
const API = '';

/** 轮询间隔（毫秒） */
const POLL_INTERVAL = 8000;

/** Gate 标识符列表（顺序即流水线顺序） */
const GATES = [
  'G0_Intake', 'G1_Plan', 'G2_Arch', 'G3_Gen',
  'G4_Review', 'G5_Security', 'G6_QA', 'G7_Debug', 'G8_Deliver',
];

/** Gate 显示名称（与 GATES 一一对应） */
const GATE_LABELS = [
  'Intake', 'Plan', 'Arch', 'Gen',
  'Review', 'Security', 'QA', 'Debug', 'Deliver',
];

/** 需要在概览页高亮显示的关键事件类型 */
const KEY_EVENT_KINDS = [
  'violation', 'budget_warning', 'budget_exceeded',
  'debug_decision', 'rewind', 'task_final',
  'spec_review_needed', 'spec_approved', 'spec_feedback_received',
];

/** 任务状态 → badge CSS 类名映射 */
const STATUS_CLASS_MAP = {
  DONE: 'done',
  FAILED: 'failed',
  RUNNING: 'running',
  CLARIFYING: 'clarifying',
  REVIEWING: 'reviewing',
  STALE: 'stale',
};
