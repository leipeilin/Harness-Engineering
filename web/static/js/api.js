/**
 * api.js — API 请求层
 * 封装所有与后端的通信，统一错误处理
 */

/**
 * 通用 fetch 封装
 * @param {string} url  相对路径，如 /api/tasks
 * @param {RequestInit} opts
 * @returns {Promise<any>}
 */
async function apiFetch(url, opts = {}) {
  const res = await fetch(API + url, opts);
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || res.statusText);
  }
  return res.json();
}

/**
 * 加载全局统计并更新 Header
 */
async function loadStats() {
  try {
    const s = await apiFetch('/api/stats');
    document.getElementById('statDone').textContent    = s.done;
    document.getElementById('statRunning').textContent = s.running;
    document.getElementById('statFailed').textContent  = s.failed;
    document.getElementById('statCost').textContent    = parseFloat(s.total_cost_usd || 0).toFixed(4);
  } catch (_) {
    // 统计加载失败静默处理，不影响主流程
  }
}

/**
 * 拉取任务列表并渲染侧边栏，同时刷新统计
 * @returns {Promise<Array>} 任务列表，供调用方直接复用，避免二次请求
 */
async function refreshTasks() {
  try {
    const tasks = await apiFetch('/api/tasks');
    renderTaskList(tasks);
    loadStats();
    return tasks;
  } catch (e) {
    toast('加载任务列表失败: ' + e.message, 'error');
    return [];
  }
}
