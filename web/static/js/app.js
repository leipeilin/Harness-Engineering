/**
 * app.js — 应用入口
 * 负责初始化、轮询管理和全局键盘事件绑定
 */

// ── 应用状态（模块级，避免污染 window） ──
let currentTaskId  = null;   // 当前选中的任务 ID
let currentTab     = 'overview'; // 当前激活的 Tab
let refreshInterval = null;  // 轮询定时器句柄
let sseSource      = null;   // 当前 SSE 连接
let _taskData      = null;   // 当前任务详情数据缓存
let _currentArtifact = null; // 当前预览的产物

// ── 轮询管理 ──

/**
 * 启动定时轮询
 * 若已在运行则跳过，避免重复启动
 */
function startPolling() {
  if (refreshInterval) return;
  refreshInterval = setInterval(async () => {
    await refreshTasks();
    // 有 SSE 连接或正在加载时，不触发轮询详情，避免与 SSE 并发
    if (currentTaskId && !sseSource && !_loadingTaskId) {
      const task = await apiFetch(`/api/tasks/${currentTaskId}`).catch(() => null);
      // 仅 RUNNING 状态才需要轮询刷新详情（DONE/FAILED 状态无需轮询）
      if (task && task.status === 'RUNNING') {
        await loadTaskDetail(currentTaskId);
      }
    }
  }, POLL_INTERVAL);
}

/**
 * 停止定时轮询
 */
function stopPolling() {
  if (refreshInterval) {
    clearInterval(refreshInterval);
    refreshInterval = null;
  }
}

// ── 初始化 ──

/**
 * 应用入口，页面加载完成后执行
 */
async function init() {
  await refreshTasks();
  startPolling();

  // 页面隐藏时暂停轮询，恢复时重启，节省后台资源
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      stopPolling();
    } else {
      startPolling();
    }
  });
}

// ── 全局键盘快捷键 ──
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeCodeModal();
    closeGatePanel();
  }
  if (e.key === 'Enter' && e.ctrlKey) submitTask();
});

// 启动应用
init();
