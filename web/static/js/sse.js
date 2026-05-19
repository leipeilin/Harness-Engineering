/**
 * sse.js — SSE 实时推送
 * 订阅任务事件流，收到消息后触发详情刷新
 */

// 当前 SSE 订阅的任务 ID，用于防止旧连接回调污染新连接
let _sseTaskId = null;
// 竞态保护：记录澄清提交的时间戳，用于区分「初始状态回放」和「二次澄清」
// - 距提交 < 5s 内收到的 CLARIFYING 视为旧状态回放，忽略
// - 距提交 ≥ 5s 或收到过 event/done 后的 CLARIFYING 视为合法的二次澄清
let _sseClarifySubmittedAt = 0;

/**
 * 启动 SSE 连接，监听指定任务的实时事件
 * 同一任务重复调用时直接跳过，避免重复订阅
 * @param {string} taskId
 */
function startSSE(taskId) {
  // 同一任务已有活跃连接，直接跳过，防止重复订阅
  if (sseSource && _sseTaskId === taskId) return;

  // 关闭旧连接
  if (sseSource) {
    sseSource.close();
    sseSource = null;
  }

  _sseTaskId = taskId;
  const source = new EventSource(`${API}/api/tasks/${encodeURIComponent(taskId)}/stream`);
  sseSource = source;

  source.onmessage = (e) => {
    // 旧连接的回调：若当前 SSE 已切换到其他任务，直接丢弃
    if (source !== sseSource || _sseTaskId !== taskId) return;

    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }

    // ping 心跳包，忽略
    if (msg.type === 'ping') return;

    // 收到新事件：仅刷新侧边栏任务列表（轻量操作，不重建 SSE）
    if (msg.type === 'event') {
      // 收到真实事件说明后台已开始执行，清除竞态保护窗口
      _sseClarifySubmittedAt = 0;
      refreshTasks();
      return;
    }

    // 任务完成或出错：做一次完整详情刷新，然后关闭连接
    if (msg.type === 'done' || msg.type === 'error') {
      source.close();
      sseSource = null;
      _sseTaskId = null;
      // 任务已结束，重新加载详情（此时 status 为 DONE/FAILED，不会再触发 startSSE）
      if (taskId === currentTaskId) {
        loadTaskDetail(taskId);
      }
      refreshTasks();
      return;
    }

    // status 消息：仅更新 Gate 进度条，不重新加载全部详情
    // 特例：CLARIFYING 状态需要完整刷新以展示澄清问题卡片
    if (msg.type === 'status' && taskId === currentTaskId) {
      if (msg.status === 'CLARIFYING') {
        // 竞态保护：判断是「初始状态回放」还是「合法的二次澄清」
        if (_sseClarifySubmittedAt > 0 && (Date.now() - _sseClarifySubmittedAt) < 5000) {
          return;
        }
        // 关闭 SSE（任务已暂停，不再有新事件）
        source.close();
        sseSource = null;
        _sseTaskId = null;
        loadTaskDetail(taskId);
        refreshTasks();
      } else if (msg.status === 'REVIEWING') {
        // Architect 生成 spec 完成，进入审阅状态
        source.close();
        sseSource = null;
        _sseTaskId = null;
        loadTaskDetail(taskId);
        refreshTasks();
      } else {
        // 收到非 CLARIFYING 状态，说明后台已成功恢复，清除竞态保护窗口
        _sseClarifySubmittedAt = 0;
        _updateGateProgress(msg.status, msg.current_gate);
        refreshTasks();
      }
    }
  };

  source.onerror = () => {
    if (source !== sseSource) return; // 已被新连接替换，忽略
    source.close();
    sseSource = null;
    _sseTaskId = null;
  };
}

/**
 * 轻量更新 Gate 进度条，避免整页重渲染
 * @param {string} status
 * @param {string} currentGate
 */
function _updateGateProgress(status, currentGate) {
  if (!_taskData) return;
  // 更新缓存中的任务状态
  _taskData.task.status       = status;
  _taskData.task.current_gate = currentGate;
  // 仅重渲染 Gate 流水线区域
  const pipelineEl = document.querySelector('.gate-pipeline-wrap');
  if (pipelineEl) {
    pipelineEl.outerHTML = renderGatePipeline(currentGate, status, _taskData.artifacts);
  }
}
