/**
 * task.js — 任务交互逻辑
 * 处理任务选择、详情加载、Tab 切换、任务提交、产物查看等
 */

// ── 移动端侧边栏 ──

function toggleSidebar() {
  document.querySelector('.sidebar').classList.toggle('open');
}

// ── 选择任务 ──

/**
 * 选中一个任务，更新高亮并加载详情
 * @param {string} taskId
 */
async function selectTask(taskId) {
  currentTaskId = taskId;
  currentTab    = 'overview';

  // 通过 data-task-id 精确匹配高亮，避免子串误判
  document.querySelectorAll('.task-item').forEach(el => {
    el.classList.toggle('active', el.dataset.taskId === taskId);
  });

  document.getElementById('emptyState').style.display  = 'none';
  document.getElementById('taskDetail').style.display  = 'block';
  document.getElementById('taskDetail').innerHTML =
    '<div class="loading-block"><div class="spinner"></div><div style="margin-top:12px">加载中...</div></div>';

  // 停止旧的 SSE 连接
  if (sseSource) { sseSource.close(); sseSource = null; }

  // 移动端选中后自动收起侧边栏
  document.querySelector('.sidebar').classList.remove('open');

  await loadTaskDetail(taskId);
}

// ── 加载任务详情 ──

/**
 * 并发拉取任务的四类数据并渲染
 * @param {string} taskId
 */
async function loadTaskDetail(taskId) {
  try {
    const [task, events, artifacts, llmCalls] = await Promise.all([
      apiFetch(`/api/tasks/${taskId}`),
      apiFetch(`/api/tasks/${taskId}/events`),
      apiFetch(`/api/tasks/${taskId}/artifacts`),
      apiFetch(`/api/tasks/${taskId}/llm-calls`),
    ]);

    renderTaskDetail(task, events, artifacts, llmCalls);

    // 任务仍在运行时启动 SSE 实时推送
    if (task.status === 'RUNNING') {
      startSSE(taskId);
    }
  } catch (e) {
    document.getElementById('taskDetail').innerHTML =
      `<div class="loading-block text-red">加载失败: ${escHtml(e.message)}</div>`;
  }
}

// ── Tab 切换 ──

/**
 * 切换详情页 Tab
 * @param {'overview'|'events'|'artifacts'|'llm'} tab
 */
function switchTab(tab) {
  currentTab = tab;
  const d = _taskData;
  if (!d) return;
  // 通过 data-tab 属性精确匹配，不依赖文本内容
  document.querySelectorAll('.tab').forEach(el => {
    el.classList.toggle('active', el.dataset.tab === tab);
  });
  document.getElementById('tabContent').innerHTML =
    renderTab(tab, d.task, d.events, d.artifacts, d.llmCalls);
}

// ── 提交任务 ──

/**
 * 读取输入框内容，提交新任务
 */
async function submitTask() {
  const req = document.getElementById('requirementInput').value.trim();
  if (!req) { toast('请输入需求内容', 'error'); return; }

  const btn = document.getElementById('submitBtn');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span> 提交中...';

  try {
    await apiFetch('/api/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requirement: req }),
    });
    toast('任务已提交，正在后台运行', 'success');
    document.getElementById('requirementInput').value = '';
    // refreshTasks 返回最新列表，直接复用，无需二次请求
    const tasks = await refreshTasks();
    if (tasks.length > 0) {
      setTimeout(() => selectTask(tasks[0].id), 500);
    }
  } catch (e) {
    toast('提交失败: ' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.innerHTML = '<span>▶ 提交任务</span>';
  }
}

// ── 产物查看 ──

/**
 * 打开代码查看弹窗并加载产物内容
 * @param {string} taskId
 * @param {string} path
 */
async function viewArtifact(taskId, path) {
  document.getElementById('codeFilename').textContent  = path;
  document.getElementById('codeContent').textContent   = '加载中...';
  document.getElementById('codeModal').classList.remove('hidden');
  try {
    const data = await apiFetch(`/api/tasks/${taskId}/artifacts/${path}`);
    document.getElementById('codeContent').textContent = data.content;
  } catch (e) {
    document.getElementById('codeContent').textContent = '加载失败: ' + e.message;
  }
}

/**
 * 关闭代码查看弹窗
 * @param {MouseEvent} [e]  点击事件，仅点击遮罩时关闭
 */
function closeCodeModal(e) {
  if (!e || e.target === document.getElementById('codeModal')) {
    document.getElementById('codeModal').classList.add('hidden');
  }
}
