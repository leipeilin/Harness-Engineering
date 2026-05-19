/**
 * sse.js — 详情页任务流转
 *
 * 重写后的实现：使用 TaskFlowController（与首页同一套）。
 * 详情页 FSM 与首页 FSM 是两个独立实例，但行为完全一致。
 *
 * 渲染层不直接绑定 FSM —— 而是由 FSM 驱动 loadTaskDetail 重新拉详情，
 * loadTaskDetail 内部仍按原方式渲染（不动 render.js）。
 */

/** 详情页 FSM 实例（按 taskId 复用，切换任务时重建） */
let _detailFlow = null;

/**
 * 启动指定任务的详情页流转监听
 * @param {string} taskId
 */
function startSSE(taskId) {
  // 同一任务复用现有 FSM
  if (_detailFlow && _detailFlow.taskId === taskId &&
      ![FlowState.IDLE, FlowState.DONE, FlowState.FAILED].includes(_detailFlow.state)) {
    return;
  }
  _stopDetailFlow();

  _detailFlow = new TaskFlowController({
    render: (fsm) => _renderDetailFlow(fsm),
  });
  _detailFlow.taskId = taskId;
  _detailFlow.state = FlowState.RUNNING;
  // 直接进入 RUNNING 状态并启动 SSE + 轮询
  _detailFlow._connectRemote();

  // 兼容旧代码：暴露 sseSource 供 task.js 中的某些位置检查（已逐步淘汰）
  // 通过 getter 桥接 FSM 内部的 _sse
  Object.defineProperty(window, 'sseSource', {
    configurable: true,
    get: () => _detailFlow ? _detailFlow._sse : null,
    set: (_) => {},  // 旧代码 sseSource = null 等赋值忽略
  });
}

/**
 * 停止详情页 FSM（用户切到其他任务、回到首页时调用）
 */
function _stopDetailFlow() {
  if (_detailFlow) {
    _detailFlow.dispatch({ type: 'reset' });
    _detailFlow = null;
  }
}

/**
 * FSM 状态变化时的渲染回调：
 * 详情页 UI 复用 loadTaskDetail / renderTaskDetail —— 我们只需在状态变化时
 * 触发"重新拉取并整体重渲染"，由 render.js 负责 CLARIFYING/REVIEWING 等差异化渲染。
 */
function _renderDetailFlow(fsm) {
  // FSM 关心的状态都需要让详情页重新加载（因为 task.status 已变）
  if (fsm.taskId !== currentTaskId) return;

  switch (fsm.state) {
    case FlowState.RUNNING:
      // RUNNING 状态：仅更新 Gate 进度条，避免整页重绘抖动
      _updateGateProgress('RUNNING', fsm.currentGate);
      refreshTasks();
      break;

    case FlowState.SUBMITTING_CLARIFY:
    case FlowState.SUBMITTING_REVIEW:
      // 提交中：仅刷新侧边栏即可
      refreshTasks();
      break;

    case FlowState.CLARIFYING:
    case FlowState.REVIEWING:
    case FlowState.DONE:
    case FlowState.FAILED:
      // 状态切换：完整刷新详情（让 render.js 切到对应卡片）
      loadTaskDetail(fsm.taskId);
      refreshTasks();
      break;
  }
}

/**
 * 详情页提交澄清答复（被 render.js 中的按钮 onclick 调用）
 */
async function submitDetailClarification(taskId, answer) {
  if (!_detailFlow || _detailFlow.taskId !== taskId) {
    // FSM 不存在或不匹配：兜底直接发请求
    return _fallbackSubmitClarify(taskId, answer);
  }
  // 强制 FSM 进入 CLARIFYING 以满足前置条件（task.status 已是 CLARIFYING）
  _detailFlow.state = FlowState.CLARIFYING;
  await _detailFlow.dispatch({ type: 'submit_clarify', answer });
}

/**
 * 详情页提交 spec 审阅
 */
async function submitDetailSpecReview(taskId, approved, feedback) {
  if (!_detailFlow || _detailFlow.taskId !== taskId) {
    return _fallbackSubmitReview(taskId, approved, feedback);
  }
  _detailFlow.state = FlowState.REVIEWING;
  await _detailFlow.dispatch({ type: 'submit_review', approved, feedback });
}

// ── 兜底：当 FSM 还没启动时，直接发请求（兼容深链接场景）──────────

async function _fallbackSubmitClarify(taskId, answer) {
  try {
    await apiFetch(`/api/tasks/${encodeURIComponent(taskId)}/clarify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answer }),
    });
    toast('✅ 答复已提交，任务正在恢复执行', 'success');
  } catch (e) {
    if (e.message && (e.message.includes('超时') || e.message.includes('Failed to fetch'))) {
      toast('⚠️ 网络异常，但任务可能已在后台恢复', 'info');
    } else {
      toast('提交失败: ' + e.message, 'error');
      return;
    }
  }
  startSSE(taskId);
  loadTaskDetail(taskId);
}

async function _fallbackSubmitReview(taskId, approved, feedback) {
  try {
    if (approved) {
      await apiFetch(`/api/tasks/${encodeURIComponent(taskId)}/spec/approve`,
                     { method: 'POST' });
    } else {
      await apiFetch(`/api/tasks/${encodeURIComponent(taskId)}/spec/feedback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ feedback }),
      });
    }
    toast('✅ 已提交，任务正在恢复执行', 'success');
  } catch (e) {
    toast('提交失败: ' + e.message, 'error');
    return;
  }
  startSSE(taskId);
  loadTaskDetail(taskId);
}

/**
 * 轻量更新 Gate 进度条，避免整页重渲染
 */
function _updateGateProgress(status, currentGate) {
  if (!_taskData) return;
  _taskData.task.status = status;
  _taskData.task.current_gate = currentGate;
  const pipelineEl = document.querySelector('.gate-pipeline-wrap');
  if (pipelineEl) {
    pipelineEl.outerHTML = renderGatePipeline(currentGate, status, _taskData.artifacts);
  }
}

// 暴露给 render.js 中按钮 onclick 直接使用
window.submitDetailClarification = submitDetailClarification;
window.submitDetailSpecReview = submitDetailSpecReview;
