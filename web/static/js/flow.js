/**
 * flow.js — 任务流转状态机（FSM）
 *
 * 设计目标：用一个明确的状态机统一管理任务的所有状态变化，
 * 替换之前散落在 task.js 各处的全局变量和补丁式竞态保护。
 *
 * 状态定义：
 *   IDLE                 — 无活跃任务
 *   SUBMITTING           — 正在提交新任务
 *   RUNNING              — 任务执行中（连接 SSE 监听）
 *   CLARIFYING           — 等待用户澄清
 *   SUBMITTING_CLARIFY   — 正在提交澄清答复
 *   REVIEWING            — 等待用户审阅 spec
 *   SUBMITTING_REVIEW    — 正在提交 spec 审阅
 *   DONE                 — 任务完成
 *   FAILED               — 任务失败
 *
 * 事件类型（dispatch 的输入）：
 *   { type: 'submit',        requirement }
 *   { type: 'submitted',     taskId }
 *   { type: 'submit_failed', error }
 *   { type: 'remote_status', status, currentGate }   // SSE/轮询统一入口
 *   { type: 'remote_event',  event }                 // SSE event 消息
 *   { type: 'remote_done' }
 *   { type: 'remote_error',  message }
 *   { type: 'submit_clarify',answer }
 *   { type: 'submit_review', approved, feedback }
 *   { type: 'reset' }                                // 用户回到 IDLE
 */

/* eslint-disable */

const FlowState = Object.freeze({
  IDLE: 'IDLE',
  SUBMITTING: 'SUBMITTING',
  RUNNING: 'RUNNING',
  CLARIFYING: 'CLARIFYING',
  SUBMITTING_CLARIFY: 'SUBMITTING_CLARIFY',
  REVIEWING: 'REVIEWING',
  SUBMITTING_REVIEW: 'SUBMITTING_REVIEW',
  DONE: 'DONE',
  FAILED: 'FAILED',
});

class TaskFlowController {
  constructor({ render, api } = {}) {
    /** 渲染回调：state 变化时调用 */
    this.render = render || (() => {});
    /** API 适配层 —— 便于测试时注入 mock */
    this.api = api || _defaultFlowApi();

    /** 单一状态源 */
    this.state = FlowState.IDLE;
    /** 当前任务 ID */
    this.taskId = null;
    /** 当前任务详情（来自后端） */
    this.task = null;
    /** 当前 Gate */
    this.currentGate = 'G0_Intake';
    /** 错误信息 */
    this.errorMessage = '';
    /** 最近的事件日志（仅保留最新若干条用于展示） */
    this.recentEvents = [];

    /** SSE 连接实例 */
    this._sse = null;
    /** 轮询定时器 */
    this._pollTimer = null;
    /** 重连延时计时器 */
    this._reconnectTimer = null;
    /** 是否已订阅 visibilitychange */
    this._visibilityBound = false;

    /** 异步动作锁（按动作类型独立） */
    this._inflight = new Set();

    /** 提交后的状态保护窗口（防止 SSE 重连后回放旧 CLARIFYING/REVIEWING） */
    this._submitGraceUntil = 0;
  }

  // ════════════════════════════════════════════════════════
  // 状态转换：唯一入口
  // ════════════════════════════════════════════════════════

  /**
   * 派发事件，触发状态机转换
   * 此方法是幂等的：同一个事件多次派发不会产生副作用
   */
  async dispatch(event) {
    const prev = this.state;
    try {
      switch (event.type) {
        case 'submit':           await this._onSubmit(event);          break;
        case 'submitted':        this._onSubmitted(event);             break;
        case 'submit_failed':    this._onSubmitFailed(event);          break;
        case 'remote_status':    await this._onRemoteStatus(event);    break;
        case 'remote_event':     this._onRemoteEvent(event);           break;
        case 'remote_done':      await this._onRemoteDone();           break;
        case 'remote_error':     this._onRemoteError(event);           break;
        case 'submit_clarify':   await this._onSubmitClarify(event);   break;
        case 'submit_review':    await this._onSubmitReview(event);    break;
        case 'reset':            this._onReset();                      break;
        default:
          console.warn('[Flow] unknown event:', event);
      }
    } catch (err) {
      console.error('[Flow] dispatch error:', err);
    }
    if (prev !== this.state) {
      console.log(`[Flow] ${prev} → ${this.state}`, event.type);
    }
    this.render(this);
  }

  // ════════════════════════════════════════════════════════
  // 事件处理器
  // ════════════════════════════════════════════════════════

  async _onSubmit({ requirement }) {
    if (this._inflight.has('submit')) return;  // 幂等防重
    if (this.state !== FlowState.IDLE) return;
    if (!requirement || !requirement.trim()) {
      this.errorMessage = '请输入需求内容';
      this.state = FlowState.IDLE;
      return;
    }
    this._inflight.add('submit');
    this.state = FlowState.SUBMITTING;
    this.errorMessage = '';
    this.render(this);

    try {
      const resp = await this.api.submitTask(requirement);
      await this.dispatch({ type: 'submitted', taskId: resp.task_id });
    } catch (e) {
      await this.dispatch({ type: 'submit_failed', error: e.message || '提交失败' });
    } finally {
      this._inflight.delete('submit');
    }
  }

  _onSubmitted({ taskId }) {
    this.taskId = taskId;
    this.state = FlowState.RUNNING;
    this.currentGate = 'G0_Intake';
    this.recentEvents = [];
    this._connectRemote();
  }

  _onSubmitFailed({ error }) {
    this.errorMessage = error;
    this.state = FlowState.IDLE;
  }

  /**
   * 远程状态消息（SSE status 或轮询结果）
   * 这是关键的状态收敛入口
   */
  async _onRemoteStatus({ status, currentGate, task }) {
    if (currentGate) this.currentGate = currentGate;
    if (task) this.task = task;

    // 提交锁定中（SUBMITTING_*）的过滤：忽略对应的旧暂停态回放
    if (this.state === FlowState.SUBMITTING_CLARIFY && status === 'CLARIFYING') {
      return;
    }
    if (this.state === FlowState.SUBMITTING_REVIEW && status === 'REVIEWING') {
      return;
    }

    // 关键修复：刚提交完澄清/审阅切到 RUNNING 后，
    // SSE 重连可能立即回放旧的 CLARIFYING/REVIEWING 状态。
    // 保护窗口：1) 时间窗（< 5s）；2) 验证后端真实状态
    const inGracePeriod = this._submitGraceUntil > 0 &&
                          Date.now() < this._submitGraceUntil;
    if (this.state === FlowState.RUNNING && status === 'CLARIFYING' && inGracePeriod) {
      // 拉详情确认：如果 task.clarification_answer 已写入，说明后端已收到答复，
      // 此 CLARIFYING 是回放旧状态，应忽略
      const fresh = await this.api.getTask(this.taskId).catch(() => null);
      if (fresh && fresh.clarification_answer) {
        return;  // 旧状态回放，忽略
      }
    }
    if (this.state === FlowState.RUNNING && status === 'REVIEWING' && inGracePeriod) {
      // 同理：如果 latest spec revision 已 approved 或已被反馈过，则忽略回放
      // 简化处理：只用时间窗保护
      return;
    }

    switch (status) {
      case 'RUNNING':
        if (this.state !== FlowState.RUNNING) {
          this.state = FlowState.RUNNING;
        }
        break;
      case 'CLARIFYING':
        await this._refreshTask();
        this.state = FlowState.CLARIFYING;
        this._submitGraceUntil = 0;  // 清除保护窗口
        break;
      case 'REVIEWING':
        await this._refreshTask();
        this.state = FlowState.REVIEWING;
        this._submitGraceUntil = 0;
        break;
      case 'DONE':
        await this._refreshTask();
        this.state = FlowState.DONE;
        this._disconnectRemote();
        break;
      case 'FAILED':
        await this._refreshTask();
        this.errorMessage = `任务执行失败（${this.currentGate}）`;
        this.state = FlowState.FAILED;
        this._disconnectRemote();
        break;
    }
  }

  _onRemoteEvent({ event }) {
    if (!event) return;
    if (event.kind === 'gate_enter' && event.gate) {
      this.currentGate = event.gate;
    }
    // 仅保留最近 50 条事件
    this.recentEvents.push(event);
    if (this.recentEvents.length > 50) {
      this.recentEvents.splice(0, this.recentEvents.length - 50);
    }
  }

  async _onRemoteDone() {
    // SSE 推送的 done 不一定就是 DONE，可能是 REVIEWING/CLARIFYING（旧版兼容）
    // 主动拉一次任务详情以确认真实状态
    const task = await this.api.getTask(this.taskId).catch(() => null);
    if (!task) {
      this.state = FlowState.DONE;
      this._disconnectRemote();
      return;
    }
    await this.dispatch({
      type: 'remote_status',
      status: task.status,
      currentGate: task.current_gate,
      task,
    });
  }

  _onRemoteError({ message }) {
    this.errorMessage = message || '任务执行失败';
    this.state = FlowState.FAILED;
    this._disconnectRemote();
  }

  async _onSubmitClarify({ answer }) {
    if (this._inflight.has('clarify')) return;
    if (this.state !== FlowState.CLARIFYING) {
      console.warn('[Flow] submit_clarify ignored, state=', this.state);
      return;
    }
    if (!answer || !answer.trim()) {
      this.errorMessage = '请输入澄清答复';
      return;
    }
    this._inflight.add('clarify');
    this.state = FlowState.SUBMITTING_CLARIFY;
    this.errorMessage = '';
    this.render(this);

    try {
      await this.api.submitClarify(this.taskId, answer);
      // 后端 BackgroundTasks 异步执行；切到 RUNNING，等远程状态推送
      this.state = FlowState.RUNNING;
      this.recentEvents = [];
      // 设置 5s 保护窗口，避免 SSE 重连后回放旧 CLARIFYING
      this._submitGraceUntil = Date.now() + 5000;
      this._connectRemote();  // 确保 SSE 连接（如已断则重建）
      this.render(this);
    } catch (e) {
      // 网络层错误：可能后端已收到但响应被中断 → 启动轮询兑底
      if (_isTransientError(e)) {
        this.state = FlowState.RUNNING;
        this.recentEvents = [];
        this._submitGraceUntil = Date.now() + 5000;
        this._connectRemote();
        this.render(this);
      } else {        // 业务错误（如 4xx）：回退到 CLARIFYING
        this.errorMessage = '提交失败：' + (e.message || '未知错误');
        this.state = FlowState.CLARIFYING;
        this.render(this);
      }
    } finally {
      this._inflight.delete('clarify');
    }
  }

  async _onSubmitReview({ approved, feedback }) {
    if (this._inflight.has('review')) return;
    if (this.state !== FlowState.REVIEWING) {
      console.warn('[Flow] submit_review ignored, state=', this.state);
      return;
    }
    if (!approved && (!feedback || !feedback.trim())) {
      this.errorMessage = '请输入修改意见';
      return;
    }
    this._inflight.add('review');
    this.state = FlowState.SUBMITTING_REVIEW;
    this.errorMessage = '';
    this.render(this);

    try {
      if (approved) {
        await this.api.approveSpec(this.taskId);
      } else {
        await this.api.submitSpecFeedback(this.taskId, feedback);
      }
      this.state = FlowState.RUNNING;
      this.recentEvents = [];
      this._submitGraceUntil = Date.now() + 5000;
      this._connectRemote();
      this.render(this);
    } catch (e) {
      if (_isTransientError(e)) {
        this.state = FlowState.RUNNING;
        this.recentEvents = [];
        this._submitGraceUntil = Date.now() + 5000;
        this._connectRemote();
        this.render(this);
      } else {
        this.errorMessage = '提交失败：' + (e.message || '未知错误');
        this.state = FlowState.REVIEWING;
        this.render(this);
      }
    } finally {
      this._inflight.delete('review');
    }
  }

  _onReset() {
    this._disconnectRemote();
    this.state = FlowState.IDLE;
    this.taskId = null;
    this.task = null;
    this.currentGate = 'G0_Intake';
    this.errorMessage = '';
    this.recentEvents = [];
    this._inflight.clear();
  }

  // ════════════════════════════════════════════════════════
  // 远程连接管理（SSE + 轮询兜底）
  // ════════════════════════════════════════════════════════

  _connectRemote() {
    if (!this.taskId) return;
    this._connectSSE();
    this._startPolling();
    this._bindVisibility();
  }

  _disconnectRemote() {
    this._disconnectSSE();
    this._stopPolling();
    if (this._reconnectTimer) {
      clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
  }

  _connectSSE() {
    this._disconnectSSE();
    if (!this.taskId) return;
    const taskId = this.taskId;
    const url = `${API}/api/tasks/${encodeURIComponent(taskId)}/stream`;
    let source;
    try {
      source = new EventSource(url);
    } catch (e) {
      console.warn('[Flow] EventSource not supported, fallback to polling only');
      return;
    }
    this._sse = source;

    source.onmessage = (e) => {
      // 旧连接的回调：丢弃
      if (source !== this._sse || taskId !== this.taskId) return;
      let msg;
      try { msg = JSON.parse(e.data); } catch { return; }
      if (msg.type === 'ping') return;

      if (msg.type === 'event') {
        this.dispatch({ type: 'remote_event', event: msg });
      } else if (msg.type === 'status') {
        this.dispatch({
          type: 'remote_status',
          status: msg.status,
          currentGate: msg.current_gate,
        });
      } else if (msg.type === 'done') {
        this.dispatch({ type: 'remote_done' });
      } else if (msg.type === 'error') {
        this.dispatch({ type: 'remote_error', message: msg.message });
      }
    };

    source.onerror = () => {
      // SSE 异常：关闭并依靠轮询兜底，2 秒后尝试重连
      if (source !== this._sse) return;
      this._disconnectSSE();
      if (!_isTerminal(this.state) && this.taskId) {
        this._reconnectTimer = setTimeout(() => {
          this._reconnectTimer = null;
          if (!_isTerminal(this.state) && this.taskId) this._connectSSE();
        }, 2000);
      }
    };
  }

  _disconnectSSE() {
    if (this._sse) {
      try { this._sse.close(); } catch (_) {}
      this._sse = null;
    }
  }

  /**
   * 轮询：每 4 秒主动拉一次任务状态。
   * - 是 SSE 的兜底（SSE 可能因服务器 reload / 浏览器节流失效）
   * - 也是状态收敛的安全网（确保最终一致性）
   */
  _startPolling() {
    if (this._pollTimer) return;
    this._pollTimer = setInterval(async () => {
      if (!this.taskId || _isTerminal(this.state)) {
        this._stopPolling();
        return;
      }
      // 提交中状态：不打扰，避免与正在飞行的请求冲突
      if (this.state === FlowState.SUBMITTING_CLARIFY ||
          this.state === FlowState.SUBMITTING_REVIEW ||
          this.state === FlowState.SUBMITTING) {
        return;
      }
      try {
        const task = await this.api.getTask(this.taskId);
        if (!task) return;
        // 只有状态变化或 Gate 变化时才 dispatch，避免 UI 抖动
        if (task.status !== this._lastSeenStatus ||
            task.current_gate !== this._lastSeenGate) {
          this._lastSeenStatus = task.status;
          this._lastSeenGate = task.current_gate;
          this.dispatch({
            type: 'remote_status',
            status: task.status,
            currentGate: task.current_gate,
            task,
          });
        }
      } catch (_) {
        // 单次失败容忍
      }
    }, 4000);
  }

  _stopPolling() {
    if (this._pollTimer) {
      clearInterval(this._pollTimer);
      this._pollTimer = null;
    }
  }

  _bindVisibility() {
    if (this._visibilityBound) return;
    this._visibilityBound = true;
    document.addEventListener('visibilitychange', () => {
      // 切回前台时立即拉一次，避免长时间隐藏后状态滞后
      if (!document.hidden && this.taskId && !_isTerminal(this.state)) {
        this.api.getTask(this.taskId).then(task => {
          if (task) this.dispatch({
            type: 'remote_status',
            status: task.status,
            currentGate: task.current_gate,
            task,
          });
        }).catch(() => {});
      }
    });
  }

  async _refreshTask() {
    try {
      this.task = await this.api.getTask(this.taskId);
    } catch (_) { /* 容忍 */ }
  }
}

// ════════════════════════════════════════════════════════
// 工具函数
// ════════════════════════════════════════════════════════

function _isTerminal(state) {
  return state === FlowState.DONE ||
         state === FlowState.FAILED ||
         state === FlowState.IDLE;
}

function _isTransientError(e) {
  if (!e || !e.message) return false;
  return e.message.includes('超时') ||
         e.message.includes('Failed to fetch') ||
         e.message.includes('NetworkError');
}

/**
 * 默认 API 适配器：基于 apiFetch
 * 测试时可注入 mock 替换
 */
function _defaultFlowApi() {
  return {
    submitTask: (requirement) => apiFetch('/api/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requirement }),
    }),
    getTask: (taskId) => apiFetch(`/api/tasks/${encodeURIComponent(taskId)}`),
    submitClarify: (taskId, answer) => apiFetch(
      `/api/tasks/${encodeURIComponent(taskId)}/clarify`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ answer }),
      }
    ),
    approveSpec: (taskId) => apiFetch(
      `/api/tasks/${encodeURIComponent(taskId)}/spec/approve`,
      { method: 'POST' }
    ),
    submitSpecFeedback: (taskId, feedback) => apiFetch(
      `/api/tasks/${encodeURIComponent(taskId)}/spec/feedback`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ feedback }),
      }
    ),
  };
}

// 导出到全局作用域
window.FlowState = FlowState;
window.TaskFlowController = TaskFlowController;
