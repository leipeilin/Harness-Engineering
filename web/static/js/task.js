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

  // 关闭旧的 SSE 连接（停止详情页 FSM）
  if (typeof _stopDetailFlow === 'function') _stopDetailFlow();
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

    // 任何非终态都启动 FSM（startSSE 内部幂等：同任务已在跑则跳过）
    // 包括 CLARIFYING/REVIEWING，让 FSM 在用户提交答复后能感知状态变化
    const nonTerminal = !['DONE', 'FAILED'].includes(task.status);
    if (nonTerminal) {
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
// 提交任务（首页内展示执行状态，不跳转）
// ═══════════════════════════════════════════════════════════

// ═══════════════════════════════════════════════════════════
// 首页交互（基于 TaskFlowController 状态机）
// ═══════════════════════════════════════════════════════════
//
// 旧的散落实现（_homeTaskId / _homeSseSource / _clarifySubmittedAt /
// _homeStatusPollTimer / _submitLock / _clarifyLock）已全部移除。
// 所有状态变化由 _flow.dispatch() 驱动，UI 是 _renderHomeFlow() 的纯输出。

/** 首页全局状态机实例（在第一次提交时懒初始化） */
let _flow = null;

/** 兼容旧代码中对 _homeTaskId 的访问（如详情页跳转） */
let _homeTaskId = null;

function _ensureFlow() {
  if (_flow) return _flow;
  _flow = new TaskFlowController({
    render: (fsm) => _renderHomeFlow(fsm),
  });
  return _flow;
}

/**
 * 根据 FSM 状态渲染首页 UI（纯函数：state → DOM）
 */
function _renderHomeFlow(fsm) {
  _homeTaskId = fsm.taskId;  // 同步给旧代码

  // 错误信息 toast
  if (fsm.errorMessage && fsm.state === FlowState.IDLE) {
    toast(fsm.errorMessage, 'error');
    fsm.errorMessage = '';
  }

  // 1) IDLE：恢复 Hero 输入区
  if (fsm.state === FlowState.IDLE) {
    document.getElementById('heroInputBox').closest('.hero-input-wrap').style.display = '';
    document.getElementById('heroPipelineStatic').style.display = '';
    document.getElementById('homeTaskPanel').classList.add('hidden');
    const btn = document.getElementById('submitBtn');
    if (btn) { btn.disabled = false; btn.innerHTML = '▶ 提交任务'; }
    setTimeout(() => { const ta = document.getElementById('requirementInput'); if (ta) ta.focus(); }, 50);
    refreshTasks();
    return;
  }

  // 2) SUBMITTING：禁用提交按钮，显示加载状态
  if (fsm.state === FlowState.SUBMITTING) {
    const btn = document.getElementById('submitBtn');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 提交中...';
    }
    return;
  }

  // 3) 隐藏 Hero 输入区
  document.getElementById('heroInputBox').closest('.hero-input-wrap').style.display = 'none';
  document.getElementById('heroPipelineStatic').style.display = 'none';
  document.getElementById('homeTaskPanel').classList.remove('hidden');

  // 4) 切到对应子面板
  const panelMap = {
    [FlowState.RUNNING]: 'htpRunning',
    [FlowState.SUBMITTING_CLARIFY]: 'htpRunning',
    [FlowState.SUBMITTING_REVIEW]: 'htpRunning',
    [FlowState.CLARIFYING]: 'htpClarifying',
    [FlowState.REVIEWING]: 'htpReviewing',
    [FlowState.DONE]: 'htpDone',
    [FlowState.FAILED]: 'htpFailed',
  };
  _switchHtpPanel(panelMap[fsm.state]);

  // 5) 各面板的内容渲染
  if (fsm.state === FlowState.RUNNING ||
      fsm.state === FlowState.SUBMITTING_CLARIFY ||
      fsm.state === FlowState.SUBMITTING_REVIEW) {
    _renderHtpRunning(fsm);
  } else if (fsm.state === FlowState.CLARIFYING) {
    _renderHtpClarifying(fsm);
  } else if (fsm.state === FlowState.REVIEWING) {
    _renderHtpReviewing(fsm);
  } else if (fsm.state === FlowState.DONE) {
    _renderHtpDone(fsm);
  } else if (fsm.state === FlowState.FAILED) {
    _renderHtpFailed(fsm);
  }

  refreshTasks();
}

/** 切换子面板（仅 DOM，不涉及业务） */
function _switchHtpPanel(panelId) {
  ['htpRunning','htpClarifying','htpReviewing','htpDone','htpFailed'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.add('hidden');
  });
  if (!panelId) return;
  const el = document.getElementById(panelId);
  if (!el) return;
  el.classList.remove('hidden');
  el.classList.remove('htp-pulse');
  void el.offsetWidth;
  el.classList.add('htp-pulse');
}

/** Running 面板：进度条 + 阶段提示 + 日志 */
function _renderHtpRunning(fsm) {
  const taskIdEl = document.getElementById('htpTaskId');
  if (taskIdEl) taskIdEl.textContent = fsm.taskId ? fsm.taskId.substring(0, 12) + '…' : '';

  // 阶段提示
  const titleEl = document.getElementById('htpTitle');
  const subEl = document.getElementById('htpSub');
  if (fsm.state === FlowState.SUBMITTING_CLARIFY) {
    if (titleEl) titleEl.textContent = '正在提交澄清答复...';
    if (subEl) subEl.textContent = 'Planner 即将重新解析需求';
  } else if (fsm.state === FlowState.SUBMITTING_REVIEW) {
    if (titleEl) titleEl.textContent = '已提交审阅结果...';
    if (subEl) subEl.textContent = '流水线正在恢复执行';
  } else {
    const hint = (typeof _GATE_PROGRESS_HINTS !== 'undefined' && _GATE_PROGRESS_HINTS[fsm.currentGate])
      || { title: `正在执行 ${fsm.currentGate}...`, sub: 'Agent 处理中' };
    if (titleEl) titleEl.textContent = hint.title;
    if (subEl) subEl.textContent = hint.sub;
  }

  // 进度条
  _renderHtpPipeline(fsm.currentGate, 'RUNNING');

  // 日志（增量追加，避免抖动）
  const log = document.getElementById('htpLog');
  if (log) {
    const rendered = parseInt(log.dataset.renderedCount || '0', 10);
    const newEvents = fsm.recentEvents.slice(rendered);
    newEvents.forEach(ev => {
      const line = document.createElement('div');
      line.className = 'htp-log-line';
      const kindClass = {
        gate_enter: 'log-gate', gate_exit: 'log-gate',
        agent_start: 'log-agent', agent_end: 'log-agent',
        task_final: 'log-final', clarification_needed: 'log-clarify',
        spec_review_needed: 'log-clarify',
      }[ev.kind] || '';
      line.innerHTML =
        `<span class="htp-log-kind ${kindClass}">${escHtml(ev.kind)}</span>` +
        (ev.gate ? ` <span class="htp-log-gate">${escHtml(ev.gate)}</span>` : '') +
        (ev.agent ? ` <span class="htp-log-agent">${escHtml(ev.agent)}</span>` : '');
      log.appendChild(line);
    });
    if (newEvents.length > 0) {
      log.dataset.renderedCount = String(fsm.recentEvents.length);
      log.scrollTop = log.scrollHeight;
    }
    // 状态切换回 RUNNING 时清空日志计数（如二次澄清后）
    if (fsm.recentEvents.length === 0) {
      log.innerHTML = '';
      log.dataset.renderedCount = '0';
    }
  }
}

/** Clarifying 面板：渲染问题列表 */
function _renderHtpClarifying(fsm) {
  const questions = fsm.task?.clarification_questions || [];
  const container = document.getElementById('htpQuestions');
  if (container) {
    container.innerHTML = questions.map((q, i) => `
      <div class="clarification-question">
        <span class="clarification-q-num">Q${i + 1}</span>
        <span class="clarification-q-text">${escHtml(q)}</span>
      </div>`).join('');
  }
  const input = document.getElementById('htpClarifyInput');
  if (input && document.activeElement !== input) input.value = '';
  // 重置提交按钮（用户刚进入 CLARIFYING 状态）
  const btn = document.getElementById('htpClarifyBtn');
  if (btn) { btn.disabled = false; btn.innerHTML = '✔ 提交答复'; }
}

/** Reviewing 面板：异步加载 spec 内容 */
function _renderHtpReviewing(fsm) {
  if (typeof _showHomeReviewing === 'function' && fsm.task) {
    _showHomeReviewing(fsm.task);
  }
}

/** Done 面板 */
function _renderHtpDone(fsm) {
  const titleEl = document.getElementById('htpDoneTitle');
  if (titleEl) titleEl.textContent = fsm.task?.title ? `「${fsm.task.title}」执行完成` : '任务执行完成';
  const subEl = document.getElementById('htpDoneSub');
  if (subEl) subEl.textContent = `任务 ID：${fsm.taskId ? fsm.taskId.substring(0, 12) + '…' : '-'}`;
  const btn = document.getElementById('htpViewReportBtn');
  if (btn && fsm.taskId) {
    const tid = fsm.taskId;
    btn.onclick = () => { showTasks(); setTimeout(() => selectTask(tid), 300); };
  }
}

/** Failed 面板 */
function _renderHtpFailed(fsm) {
  const subEl = document.getElementById('htpFailedSub');
  if (subEl) subEl.textContent = fsm.errorMessage || '请前往历史任务查看详情';
}

/** Gate 流水线（首页迷你版） */
function _renderHtpPipeline(currentGate, status) {
  const el = document.getElementById('htpPipeline');
  if (!el) return;
  const currentIdx = GATES.indexOf(currentGate);
  const nodes = GATES.map((g, i) => {
    let s = 'pending';
    if (status === 'DONE') s = 'done';
    else if (i < currentIdx) s = 'done';
    else if (i === currentIdx) s = status === 'FAILED' ? 'failed'
      : (status === 'CLARIFYING' ? 'clarifying' : 'active');
    return `
      ${i > 0 ? `<div class="htp-gate-line ${s === 'done' || (i <= currentIdx && status !== 'FAILED') ? 'done' : ''}"></div>` : ''}
      <div class="htp-gate-node ${s}">
        <div class="htp-gate-circle">${i}</div>
        <div class="htp-gate-label">${GATE_LABELS[i]}</div>
      </div>`;
  }).join('');
  el.innerHTML = `<div class="htp-gate-track">${nodes}</div>`;
}

// ────────────────────────────────────────────────────────────
// 用户交互入口（按钮 onclick 调用）—— 全部委托给 FSM
// ────────────────────────────────────────────────────────────

async function submitTask() {
  const req = document.getElementById('requirementInput').value.trim();
  if (!req) { toast('请输入需求内容', 'error'); return; }
  // 清空输入框（乐观）
  const ta = document.getElementById('requirementInput');
  if (ta) { ta.value = ''; ta.style.height = 'auto'; }
  await _ensureFlow().dispatch({ type: 'submit', requirement: req });
}

async function submitHomeClarification() {
  const input = document.getElementById('htpClarifyInput');
  if (!input) return;
  const answer = input.value.trim();
  if (!answer) { toast('请输入澄清答复内容', 'error'); return; }
  if (!_flow) return;
  await _flow.dispatch({ type: 'submit_clarify', answer });
}

function resetHomeToIdle() {
  if (_flow) _flow.dispatch({ type: 'reset' });
  else {
    // 兜底：直接显示 IDLE UI（FSM 未初始化）
    document.getElementById('heroInputBox').closest('.hero-input-wrap').style.display = '';
    document.getElementById('heroPipelineStatic').style.display = '';
    document.getElementById('homeTaskPanel').classList.add('hidden');
    const btn = document.getElementById('submitBtn');
    if (btn) { btn.disabled = false; btn.innerHTML = '▶ 提交任务'; }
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
 * 提交用户对 Planner 澄清问题的答复（详情页）
 * 委托给 sse.js 中的 FSM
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
    await submitDetailClarification(taskId, answer);
    toast('✅ 答复已提交，任务正在恢复执行', 'success');
  } catch (e) {
    toast('提交失败: ' + (e.message || e), 'error');
    if (btn) { btn.disabled = false; btn.innerHTML = '✔ 提交答复'; }
  }
}

// ═══════════════════════════════════════════════════════════
// Spec 审阅交互（详情页）
// ═══════════════════════════════════════════════════════════

/**
 * 提交 spec 修改意见（详情页）
 */
async function submitSpecFeedback(taskId) {
  const input = document.getElementById('specFeedbackInput');
  if (!input) return;
  const feedback = input.value.trim();
  if (!feedback) { toast('请输入修改意见', 'error'); return; }

  const btn = document.getElementById('specFeedbackBtn');
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 提交中...'; }
  const approveBtn = document.getElementById('specApproveBtn');
  if (approveBtn) approveBtn.disabled = true;

  try {
    await submitDetailSpecReview(taskId, false, feedback);
    toast('✅ 修改意见已提交，Architect 正在修订规格文档', 'success');
  } catch (e) {
    toast('提交失败: ' + (e.message || e), 'error');
    if (btn) { btn.disabled = false; btn.innerHTML = '💬 提交修改意见'; }
    if (approveBtn) approveBtn.disabled = false;
  }
}

/**
 * 确认 spec 通过审阅（详情页）
 */
async function approveSpec(taskId) {
  const btn = document.getElementById('specApproveBtn');
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 确认中...'; }
  const feedbackBtn = document.getElementById('specFeedbackBtn');
  if (feedbackBtn) feedbackBtn.disabled = true;

  try {
    await submitDetailSpecReview(taskId, true, '');
    toast('✅ 规格文档已通过审阅，流水线继续推进', 'success');
  } catch (e) {
    toast('确认失败: ' + (e.message || e), 'error');
    if (btn) { btn.disabled = false; btn.innerHTML = '✅ 确认通过'; }
    if (feedbackBtn) feedbackBtn.disabled = false;
  }
}

/**
 * 切换 spec 内容 Tab（spec.md / interfaces.yaml / feasibility.md）
 */
function _switchSpecTab(el, tab) {
  // 更新 tab 按钮状态
  el.parentElement.querySelectorAll('.spec-tab').forEach(t => t.classList.remove('active'));
  el.classList.add('active');

  const body = document.getElementById('specContentBody');
  if (!body || !_taskData) return;

  // 从当前加载的 spec revision 数据中获取内容
  const container = document.getElementById('specReviewContainer');
  if (!container) return;

  // 重新从 API 获取当前版本内容
  const taskId = _taskData.task.id;
  apiFetch(`/api/tasks/${taskId}/spec/current`).then(current => {
    if (tab === 'spec') {
      body.innerHTML = `<div class="md-preview">${_renderMarkdown(current.spec_content || '（空）')}</div>`;
    } else if (tab === 'interfaces') {
      const lines = (current.interfaces_content || '（空）').split('\n');
      body.innerHTML = `<pre class="wrap">${lines.map((l, i) =>
        `<div class="code-line"><span class="code-line-num">${i+1}</span><span class="code-line-content">${escHtml(l)}</span></div>`
      ).join('')}</pre>`;
    } else if (tab === 'feasibility') {
      body.innerHTML = `<div class="md-preview">${_renderMarkdown(current.feasibility_content || '（空）')}</div>`;
    }
  }).catch(() => {
    body.innerHTML = '<div style="padding:16px;color:var(--red)">加载失败</div>';
  });
}

/**
 * 查看指定版本的 spec
 */
async function _viewSpecVersion(taskId, version) {
  const body = document.getElementById('specContentBody');
  if (!body) return;
  body.innerHTML = '<div class="loading-block"><div class="spinner"></div><div>加载中...</div></div>';

  try {
    const rev = await apiFetch(`/api/tasks/${taskId}/spec/revisions/${version}`);
    body.innerHTML = `
      <div style="padding:8px 12px;background:var(--bg3);border-bottom:1px solid var(--border);font-size:12px;color:var(--text3)">
        📌 版本 v${rev.version} · ${formatDate(rev.created_at)}
        ${rev.feedback ? `<br>💬 反馈: <em>${escHtml(rev.feedback.substring(0, 100))}${rev.feedback.length > 100 ? '...' : ''}</em>` : ''}
      </div>
      <div class="md-preview">${_renderMarkdown(rev.spec_content || '（空）')}</div>
    `;
    // 更新版本列表高亮
    document.querySelectorAll('.spec-version-item').forEach(el => el.classList.remove('active'));
    document.querySelectorAll('.spec-version-item').forEach((el, i) => {
      if (i === version - 1) el.classList.add('active');
    });
  } catch (e) {
    body.innerHTML = `<div style="padding:16px;color:var(--red)">加载版本 v${version} 失败: ${escHtml(e.message)}</div>`;
  }
}

// ═══════════════════════════════════════════════════════════
// 首页 Spec 审阅面板
// ═══════════════════════════════════════════════════════════

/**
 * 首页 REVIEWING 面板：异步加载并渲染 spec 内容
 * （面板切换由 _renderHomeFlow 负责，此处只填充内容）
 */
async function _showHomeReviewing(task) {
  const container = document.getElementById('htpReviewContent');
  if (!container) return;
  container.innerHTML = '<div class="loading-block"><div class="spinner"></div><div>加载规格文档...</div></div>';
  try {
    const [current, revisions] = await Promise.all([
      apiFetch(`/api/tasks/${task.id}/spec/current`),
      apiFetch(`/api/tasks/${task.id}/spec/revisions`),
    ]);
    container.innerHTML = renderSpecReviewCard(task.id, current, revisions);
  } catch (e) {
    container.innerHTML = `<div style="padding:16px;color:var(--red)">加载失败: ${escHtml(e.message)}</div>`;
  }
}
