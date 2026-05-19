/**
 * app.js — 应用入口
 * 负责初始化、视图切换、轮询管理和全局键盘事件绑定
 */

// 全局状态变量
let currentTaskId    = null;
let currentTab       = 'overview';
let refreshInterval  = null;
// sseSource 已迁移到 sse.js 中的 _detailFlow.内部，这里保留 stub 以免其他地方报未定义
let _taskData        = null;
let _currentArtifact = null;

// ── 当前视图：'home' | 'tasks' ──
let _currentView = 'home';

// ═══════════════════════════════════════════════════════════
// 视图切换
// ═══════════════════════════════════════════════════════════

/**
 * 切换到首页视图
 */
function showHome() {
  _currentView = 'home';
  document.getElementById('viewHome').style.display = 'flex';
  document.getElementById('viewTasks').style.display = 'none';
  // 仅在 idle 状态（无正在执行的任务）时聚焦输入框
  if (!_homeTaskId) {
    setTimeout(() => {
      const ta = document.getElementById('requirementInput');
      if (ta) ta.focus();
    }, 50);
  }
}

/**
 * 切换到历史任务视图
 */
function showTasks() {
  _currentView = 'tasks';
  document.getElementById('viewHome').style.display = 'none';
  document.getElementById('viewTasks').style.display = 'flex';
  // 进入任务视图时刷新列表
  refreshTasks();
}

// ═══════════════════════════════════════════════════════════
// 轮询管理
// ═══════════════════════════════════════════════════════════

function startPolling() {
  if (refreshInterval) return;
  refreshInterval = setInterval(async () => {
    await refreshTasks();
    // 仅在 未加载中 且 详情页 FSM 未启动时，轮询补上详情刷新
    const detailRunning = (typeof _detailFlow !== 'undefined' && _detailFlow);
    if (currentTaskId && !detailRunning && !_loadingTaskId) {
      const task = await apiFetch(`/api/tasks/${currentTaskId}`).catch(() => null);
      if (task && task.status === 'RUNNING') {
        await loadTaskDetail(currentTaskId);
      }
    }
  }, POLL_INTERVAL);
}

function stopPolling() {
  if (refreshInterval) {
    clearInterval(refreshInterval);
    refreshInterval = null;
  }
}

// ═══════════════════════════════════════════════════════════
// 初始化
// ═══════════════════════════════════════════════════════════

async function init() {
  // 首次加载统计数据（首页 Header 展示）
  await loadStats();
  startPolling();

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopPolling();
    else startPolling();
  });
}

// ═══════════════════════════════════════════════════════════
// 全局键盘快捷键
// ═══════════════════════════════════════════════════════════
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeCodeModal();
    closeGatePanel();
  }
  if (e.key === 'Enter' && e.ctrlKey) submitTask();
});

// ═══════════════════════════════════════════════════════════
// 首页输入框辅助函数
// ═══════════════════════════════════════════════════════════

/**
 * 自动撑高 textarea
 */
function autoResizeTextarea(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 280) + 'px';
}

/**
 * Ctrl+Enter 提交
 */
function handleHeroKeydown(e) {
  if (e.key === 'Enter' && e.ctrlKey) {
    e.preventDefault();
    submitTask();
  }
}

// 启动应用
init();
