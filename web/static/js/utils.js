/**
 * utils.js — 通用工具函数
 * 无业务依赖，可独立测试
 */

/**
 * HTML 转义，防止 XSS
 * @param {*} s
 * @returns {string}
 */
function escHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/**
 * 显示 Toast 通知
 * @param {string} msg
 * @param {'info'|'success'|'error'} type
 */
function toast(msg, type = 'info') {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  document.getElementById('toastContainer').appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

/**
 * 生成任务状态 Badge HTML
 * @param {string} status
 * @returns {string}
 */
function statusBadge(status) {
  const cls = STATUS_CLASS_MAP[status] || 'stale';
  return `<span class="badge badge-${cls}">${escHtml(status)}</span>`;
}

/**
 * 格式化 ISO 日期字符串为可读形式
 * @param {string|null} s
 * @returns {string}
 */
function formatDate(s) {
  if (!s) return '-';
  return s.replace('T', ' ').substring(0, 19);
}

/**
 * 格式化美元金额
 * @param {number|string} v
 * @returns {string}
 */
function formatUSD(v) {
  return '$' + parseFloat(v || 0).toFixed(4);
}

/**
 * 根据文件扩展名返回对应 Emoji 图标
 * @param {string} path
 * @returns {string}
 */
function getFileIcon(path) {
  if (path.endsWith('.py'))                        return '🐍';
  if (path.endsWith('.md'))                        return '📝';
  if (path.endsWith('.json'))                      return '📋';
  if (path.endsWith('.yaml') || path.endsWith('.yml')) return '⚙';
  if (path.endsWith('.txt'))                       return '📄';
  if (path.endsWith('.html'))                      return '🌐';
  if (path.endsWith('.js'))                        return '📜';
  return '📁';
}
