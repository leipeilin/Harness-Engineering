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
async function apiFetch(url, opts = {}, timeoutMs = 30000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(API + url, { ...opts, signal: controller.signal });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || res.statusText);
    }
    return res.json();
  } catch (e) {
    if (e.name === 'AbortError') throw new Error('请求超时，请检查服务是否正常运行');
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * 加载全局统计并同步更新首页和任务页两个 Header
 */
async function loadStats() {
  try {
    const s = await apiFetch('/api/stats');
    const cost = parseFloat(s.total_cost_usd || 0).toFixed(4);
    // 首页 Header
    _setTextIfExists('statDone',    s.done);
    _setTextIfExists('statRunning', s.running);
    _setTextIfExists('statFailed',  s.failed);
    _setTextIfExists('statCost',    cost);
    // 任务页 Header
    _setTextIfExists('statDone2',    s.done);
    _setTextIfExists('statRunning2', s.running);
    _setTextIfExists('statFailed2',  s.failed);
    _setTextIfExists('statCost2',    cost);
  } catch (_) {
    // 统计加载失败静默处理
  }
}

function _setTextIfExists(id, val) {
  const el = document.getElementById(id);
  if (el) el.textContent = val;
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
