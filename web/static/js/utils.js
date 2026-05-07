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
  // 后端返回 UTC 时间，末尾补 'Z' 让浏览器正确解析为 UTC，再转本地时间
  const d = new Date(s.endsWith('Z') ? s : s + 'Z');
  if (isNaN(d)) return s.replace('T', ' ').substring(0, 19);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ` +
         `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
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
  if (path.endsWith('.py'))                            return '🐍';
  if (path.endsWith('.md') || path.endsWith('.markdown')) return '📝';
  if (path.endsWith('.json'))                          return '📋';
  if (path.endsWith('.yaml') || path.endsWith('.yml')) return '⚙️';
  if (path.endsWith('.txt'))                           return '📄';
  if (path.endsWith('.html'))                          return '🌐';
  if (path.endsWith('.js') || path.endsWith('.ts'))    return '📜';
  if (path.endsWith('.css'))                           return '🎨';
  if (path.endsWith('.sh') || path.endsWith('.bash'))  return '🖥️';
  if (path.endsWith('.sql'))                           return '🗄️';
  if (path.endsWith('.go'))                            return '🔵';
  if (path.endsWith('.rs'))                            return '🦀';
  if (path.endsWith('.java'))                          return '☕';
  return '📁';
}

/**
 * 格式化为相对时间（如 "3 分钟前"）
 * @param {string|null} s  ISO 日期字符串
 * @returns {string}
 */
function formatRelativeTime(s) {
  if (!s) return '';
  // 同样补 'Z' 确保按 UTC 解析
  const d = new Date(s.endsWith('Z') ? s : s + 'Z');
  const diff = Date.now() - d.getTime();
  const mins  = Math.floor(diff / 60000);
  const hours = Math.floor(diff / 3600000);
  const days  = Math.floor(diff / 86400000);
  if (mins  < 1)   return '刚刚';
  if (mins  < 60)  return `${mins}m 前`;
  if (hours < 24)  return `${hours}h 前`;
  return `${days}d 前`;
}
