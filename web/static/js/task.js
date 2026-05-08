/**
 * task.js — 任务交互逻辑
 * 处理任务选择、详情加载、Tab 切换、任务提交、产物查看、Gate 面板等
 */

// ═══════════════════════════════════════════════════════════
// 移动端侧边栏
// ═══════════════════════════════════════════════════════════

function toggleSidebar() {
  document.querySelector('.sidebar').classList.toggle('open');
}

// 防止并发加载的竞态标记
let _loadingTaskId = null;

// ═══════════════════════════════════════════════════════════
// 选择任务
// ═══════════════════════════════════════════════════════════

async function selectTask(taskId) {
  // 如果点击的就是当前正在加载的任务，直接跳过，防止重复加载导致卡死
  if (taskId === currentTaskId && _loadingTaskId === taskId) return;

  currentTaskId = taskId;
  currentTab    = 'overview';

  document.querySelectorAll('.task-item').forEach(el => {
    el.classList.toggle('active', el.dataset.taskId === taskId);
  });

  document.getElementById('emptyState').style.display  = 'none';
  document.getElementById('taskDetail').style.display  = 'block';
  document.getElementById('taskDetail').innerHTML = `
    <div class="loading-block">
      <div class="spinner"></div>
      <div>加载任务详情...</div>
    </div>`;

  // 关闭旧的 SSE 连接
  if (sseSource) { sseSource.close(); sseSource = null; }
  document.querySelector('.sidebar').classList.remove('open');

  await loadTaskDetail(taskId);
}

// ═══════════════════════════════════════════════════════════
// 加载任务详情
// ═══════════════════════════════════════════════════════════

async function loadTaskDetail(taskId) {
  // 如果该任务已在加载中，跳过，防止并发请求堆积
  if (_loadingTaskId === taskId) return;
  _loadingTaskId = taskId;

  try {
    const [task, events, artifacts, llmCalls] = await Promise.all([
      apiFetch(`/api/tasks/${taskId}`),
      apiFetch(`/api/tasks/${taskId}/events`),
      apiFetch(`/api/tasks/${taskId}/artifacts`),
      apiFetch(`/api/tasks/${taskId}/llm-calls`),
    ]);

    // 加载期间用户已切换到其他任务，丢弃返回结果
    if (taskId !== currentTaskId) return;

    renderTaskDetail(task, events, artifacts, llmCalls);

    // 仅当任务仍在运行且当前无 SSE 连接时才启动
    if (task.status === 'RUNNING' && !sseSource) {
      startSSE(taskId);
    }
  } catch (e) {
    if (taskId !== currentTaskId) return;
    document.getElementById('taskDetail').innerHTML =
      `<div class="loading-block" style="color:var(--red)">
         <div style="font-size:24px">⚠</div>
         <div>加载失败: ${escHtml(e.message)}</div>
       </div>`;
  } finally {
    // 无论成功失败，都清除加载标记
    if (_loadingTaskId === taskId) _loadingTaskId = null;
  }
}

// ═══════════════════════════════════════════════════════════
// Tab 切换
// ═══════════════════════════════════════════════════════════

function switchTab(tab) {
  currentTab = tab;
  const d = _taskData;
  if (!d) return;
  document.querySelectorAll('.tab').forEach(el => {
    el.classList.toggle('active', el.dataset.tab === tab);
  });
  document.getElementById('tabContent').innerHTML =
    renderTab(tab, d.task, d.events, d.artifacts, d.llmCalls);
}

// ═══════════════════════════════════════════════════════════
// 提交任务
// ═══════════════════════════════════════════════════════════

async function submitTask() {
  const req = document.getElementById('requirementInput').value.trim();
  if (!req) { toast('请输入需求内容', 'error'); return; }

  const btn = document.getElementById('submitBtn');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 提交中...';

  try {
    await apiFetch('/api/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requirement: req }),
    });
    toast('✅ 任务已提交，正在后台运行', 'success');
    document.getElementById('requirementInput').value = '';
    // 重置输入框高度
    const ta = document.getElementById('requirementInput');
    if (ta) { ta.style.height = 'auto'; }
    // 跳转到任务视图
    showTasks();
    const tasks = await refreshTasks();
    if (tasks.length > 0) {
      setTimeout(() => selectTask(tasks[0].id), 300);
    }
  } catch (e) {
    toast('提交失败: ' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.innerHTML = '▶ 提交任务';
  }
}

// ═══════════════════════════════════════════════════════════
// 产物查看（代码预览器）
// ═══════════════════════════════════════════════════════════

async function viewArtifact(taskId, path) {
  const modal = document.getElementById('codeModal');
  document.getElementById('codeFilename').textContent = path;
  document.getElementById('codeFileIcon').textContent = getFileIcon(path);
  document.getElementById('codeContent').innerHTML = '<div class="loading-block"><div class="spinner"></div><div>加载中...</div></div>';
  modal.classList.remove('hidden');

  try {
    const data = await apiFetch(`/api/tasks/${taskId}/artifacts/${path}`);
    _currentArtifact = { taskId, path, content: data.content };
    _renderCodeContent(path, data.content);
  } catch (e) {
    document.getElementById('codeContent').innerHTML =
      `<div class="loading-block" style="color:var(--red)">加载失败: ${escHtml(e.message)}</div>`;
  }
}

/**
 * 根据文件类型选择渲染方式
 */
function _renderCodeContent(path, content) {
  const el = document.getElementById('codeContent');
  const isMarkdown = path.endsWith('.md') || path.endsWith('.markdown');
  const isWrap = path.endsWith('.txt') || path.endsWith('.json') || isMarkdown;

  if (isMarkdown) {
    el.innerHTML = `<div class="md-preview">${_renderMarkdown(content)}</div>`;
    return;
  }

  // 带行号的代码视图
  const lines = content.split('\n');
  const lineHtml = lines.map((line, i) =>
    `<div class="code-line"><span class="code-line-num">${i + 1}</span><span class="code-line-content">${escHtml(line)}</span></div>`
  ).join('');

  el.innerHTML = `<pre class="${isWrap ? 'wrap' : ''}">${lineHtml}</pre>`;
}

/**
 * 极简 Markdown 渲染（无外部依赖）
 */
function _renderMarkdown(md) {
  return md
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    // 代码块
    .replace(/```[\w]*\n([\s\S]*?)```/g, (_, code) =>
      `<pre><code>${code}</code></pre>`)
    // 行内代码
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    // 标题
    .replace(/^### (.+)$/gm, '<h3>$1</h3>')
    .replace(/^## (.+)$/gm,  '<h2>$1</h2>')
    .replace(/^# (.+)$/gm,   '<h1>$1</h1>')
    // 粗体 / 斜体
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g,     '<em>$1</em>')
    // 链接
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank">$1</a>')
    // 水平线
    .replace(/^---+$/gm, '<hr>')
    // 无序列表
    .replace(/^[-*] (.+)$/gm, '<li>$1</li>')
    .replace(/(<li>.*<\/li>)/s, '<ul>$1</ul>')
    // 有序列表
    .replace(/^\d+\. (.+)$/gm, '<li>$1</li>')
    // 引用
    .replace(/^> (.+)$/gm, '<blockquote>$1</blockquote>')
    // 段落
    .replace(/\n\n/g, '</p><p>')
    .replace(/^(?!<[hupblo])(.+)$/gm, (line) =>
      line.startsWith('<') ? line : `<p>${line}</p>`);
}

/**
 * 复制代码到剪贴板
 */
async function copyCode() {
  if (!_currentArtifact) return;
  try {
    await navigator.clipboard.writeText(_currentArtifact.content);
    toast('✅ 已复制到剪贴板', 'success');
  } catch {
    // 降级方案
    const ta = document.createElement('textarea');
    ta.value = _currentArtifact.content;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
    toast('✅ 已复制到剪贴板', 'success');
  }
}

/**
 * 下载产物文件
 */
async function downloadArtifact(taskId, path) {
  try {
    const data = await apiFetch(`/api/tasks/${taskId}/artifacts/${path}`);
    const blob = new Blob([data.content], { type: 'text/plain;charset=utf-8' });
    const url  = URL.createObjectURL(blob);
    const a    = document.createElement('a');
    a.href     = url;
    a.download = path.split('/').pop();
    a.click();
    URL.revokeObjectURL(url);
    toast('⬇ 下载已开始', 'info');
  } catch (e) {
    toast('下载失败: ' + e.message, 'error');
  }
}

/**
 * 切换代码换行模式
 */
function toggleWrap() {
  const pre = document.querySelector('#codeContent pre');
  if (pre) pre.classList.toggle('wrap');
}

/**
 * 关闭代码查看弹窗
 */
function closeCodeModal(e) {
  if (!e || e.target === document.getElementById('codeModal')) {
    document.getElementById('codeModal').classList.add('hidden');
    _currentArtifact = null;
  }
}

// ═══════════════════════════════════════════════════════════
// Gate 详情侧滑面板
// ═══════════════════════════════════════════════════════════

/**
 * 打开 Gate 详情面板
 * @param {string} gate  Gate 标识符
 */
function showGatePanel(gate) {
  if (!_taskData) return;
  const content = renderGatePanelContent(gate, _taskData);
  document.getElementById('gatePanelBody').innerHTML = content;
  document.getElementById('gatePanelOverlay').classList.remove('hidden');
  // 触发动画（需要在下一帧）
  requestAnimationFrame(() => {
    document.getElementById('gatePanel').classList.add('open');
  });
}

/**
 * 关闭 Gate 详情面板
 */
function closeGatePanel() {
  document.getElementById('gatePanel').classList.remove('open');
  setTimeout(() => {
    document.getElementById('gatePanelOverlay').classList.add('hidden');
  }, 300);
}

// ═══════════════════════════════════════════════════════════
// 产物分组折叠/展开
// ═══════════════════════════════════════════════════════════

function toggleGroup(gateId) {
  const el = document.getElementById(`group-${gateId}`);
  if (el) el.classList.toggle('collapsed');
}

function expandAllGroups() {
  document.querySelectorAll('.gate-group').forEach(el => el.classList.remove('collapsed'));
}

// ═══════════════════════════════════════════════════════════
// 澄清答复提交
// ═══════════════════════════════════════════════════════════

/**
 * 提交用户对 Planner 澄清问题的答复
 * @param {string} taskId
 */
async function submitClarification(taskId) {
  const input = document.getElementById('clarificationInput');
  if (!input) return;
  const answer = input.value.trim();
  if (!answer) { toast('请输入澄清答复内容', 'error'); return; }

  const btn = document.getElementById('clarifyBtn');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 提交中...';
  }

  try {
    await apiFetch(`/api/tasks/${taskId}/clarify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answer }),
    });
    toast('✅ 答复已提交，任务正在恢复执行', 'success');
    // 启动 SSE 监听任务恢复进度
    startSSE(taskId);
    // 刷新任务详情（此时状态已变为 RUNNING）
    await loadTaskDetail(taskId);
  } catch (e) {
    toast('提交失败: ' + e.message, 'error');
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '✔ 提交答复';
    }
  }
}
