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

/** Gate 进度提示文案 —— 让用户了解每个阶段在做什么 */
const _GATE_PROGRESS_HINTS = {
  G0_Intake:    { title: '需求接入中...',    sub: 'Orchestrator 正在创建任务记录' },
  G1_Plan:      { title: '正在规划任务...',  sub: 'Planner 正在解析需求并生成任务卡' },
  G2_Arch:      { title: '正在设计架构...',  sub: 'Architect 正在生成规格文档与接口定义' },
  G3_Gen:       { title: '正在生成代码...',  sub: 'Generator 正在按 spec 生成源码' },
  G4_LintBuild: { title: '正在 Lint / 构建...', sub: 'Generator 正在执行代码检查与构建' },
  G5_Review:    { title: '正在评审代码...',  sub: 'CodeReviewer 正在检查代码质量' },
  G6_Security:  { title: '正在安全扫描...',  sub: 'SecurityReviewer 正在排查安全风险' },
  G7_Test:      { title: '正在执行测试...',  sub: 'QA 正在跑测试用例与覆盖率分析' },
  G8_Deliver:   { title: '正在交付...',      sub: 'Observer 正在生成交付报告' },
};
