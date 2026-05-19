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
// 提交任务（首页内展示执行状态，不跳转）
// ═══════════════════════════════════════════════════════════

// 当前首页正在跟踪的任务 ID
let _homeTaskId = null;
// 防重复提交锁：避免用户连点产生多个并发请求
let _submitLock = false;
// 澄清提交锁
let _clarifyLock = false;

async function submitTask() {
  if (_submitLock) return;  // 防止连点重复提交
  const req = document.getElementById('requirementInput').value.trim();
  if (!req) { toast('请输入需求内容', 'error'); return; }

  _submitLock = true;
  const btn = document.getElementById('submitBtn');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 提交中...';

  try {
    const resp = await apiFetch('/api/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requirement: req }),
    });
    const taskId = resp.task_id;
    _homeTaskId = taskId;

    // 清空输入框
    const ta = document.getElementById('requirementInput');
    if (ta) { ta.value = ''; ta.style.height = 'auto'; }

    // 切换首页到 running 状态面板
    _showHomePanel('running');
    document.getElementById('htpTaskId').textContent = taskId.substring(0, 12) + '…';
    document.getElementById('htpTitle').textContent = '正在分析需求...';
    document.getElementById('htpSub').textContent = 'Planner Agent 正在解析需求';
    document.getElementById('htpLog').innerHTML = '';
    _renderHtpPipeline('G0_Intake', 'RUNNING');

    // 订阅 SSE，实时更新首页状态
    _startHomeSSE(taskId);
    refreshTasks();
  } catch (e) {
    toast('提交失败: ' + e.message, 'error');
    btn.disabled = false;
    btn.innerHTML = '▶ 提交任务';
    _submitLock = false;
  }
  // 注意：btn 在 running 状态下不恢复，等任务结束后 resetHomeToIdle 恢复
}

// ── 首页状态面板切换 ──────────────────────────────────────

function _showHomePanel(state) {
  // 隐藏 Hero 输入区和静态流水线
  document.getElementById('heroInputBox').closest('.hero-input-wrap').style.display = 'none';
  document.getElementById('heroPipelineStatic').style.display = 'none';
  // 显示任务面板
  document.getElementById('homeTaskPanel').classList.remove('hidden');
  // 切换子状态
  ['htpRunning','htpClarifying','htpReviewing','htpDone','htpFailed'].forEach(id => {
    document.getElementById(id).classList.add('hidden');
  });
  const map = { running:'htpRunning', clarifying:'htpClarifying', reviewing:'htpReviewing', done:'htpDone', failed:'htpFailed' };
  if (map[state]) {
    const el = document.getElementById(map[state]);
    el.classList.remove('hidden');
    // 触发高亮动画（清除后重新添加，确保每次切换都重放）
    el.classList.remove('htp-pulse');
    void el.offsetWidth;  // 强制重排
    el.classList.add('htp-pulse');
  }
}

function resetHomeToIdle() {
  _homeTaskId = null;
  if (_homeSseSource) { _homeSseSource.close(); _homeSseSource = null; }
  _stopHomeStatusPolling();
  // 恢复 Hero 输入区
  document.getElementById('heroInputBox').closest('.hero-input-wrap').style.display = '';
  document.getElementById('heroPipelineStatic').style.display = '';
  document.getElementById('homeTaskPanel').classList.add('hidden');
  // 恢复提交按钮
  const btn = document.getElementById('submitBtn');
  if (btn) { btn.disabled = false; btn.innerHTML = '▶ 提交任务'; }
  // 解锁澄清按钮，避免 stale 状态保留
  _unlockClarifyButton();
  // 聚焦输入框
  setTimeout(() => { const ta = document.getElementById('requirementInput'); if (ta) ta.focus(); }, 50);
}

// ── 首页 Gate 进度条渲染 ──────────────────────────────────

function _renderHtpPipeline(currentGate, status) {
  const el = document.getElementById('htpPipeline');
  if (!el) return;
  const currentIdx = GATES.indexOf(currentGate);
  const nodes = GATES.map((g, i) => {
    let s = 'pending';
    if (status === 'DONE') s = 'done';
    else if (i < currentIdx) s = 'done';
    else if (i === currentIdx) s = status === 'FAILED' ? 'failed' : (status === 'CLARIFYING' ? 'clarifying' : 'active');
    return `
      ${i > 0 ? `<div class="htp-gate-line ${s === 'done' || (i <= currentIdx && status !== 'FAILED') ? 'done' : ''}"></div>` : ''}
      <div class="htp-gate-node ${s}">
        <div class="htp-gate-circle">${i}</div>
        <div class="htp-gate-label">${GATE_LABELS[i]}</div>
      </div>`;
  }).join('');
  el.innerHTML = `<div class="htp-gate-track">${nodes}</div>`;
}

// ── 首页 SSE 订阅 ─────────────────────────────────────────

let _homeSseSource = null;
// 竞态保护：记录澄清提交的时间戳，用于区分「初始状态回放」和「二次澄清」
// - 距提交 < 5s 内收到的 CLARIFYING 视为旧状态回放，忽略
// - 距提交 ≥ 5s 或收到过 event/done 后的 CLARIFYING 视为合法的二次澄清
let _clarifySubmittedAt = 0;

function _startHomeSSE(taskId) {
  if (_homeSseSource) { _homeSseSource.close(); _homeSseSource = null; }
  // 启动 SSE 时先停止轮询（如果之前启动了），避免重复
  _stopHomeStatusPolling();
  const source = new EventSource(`${API}/api/tasks/${encodeURIComponent(taskId)}/stream`);
  _homeSseSource = source;

  source.onmessage = async (e) => {
    if (_homeTaskId !== taskId) { source.close(); return; }
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    if (msg.type === 'ping') return;

    if (msg.type === 'event') {
      // 收到真实事件说明后台已开始执行，清除竞态保护窗口
      _clarifySubmittedAt = 0;
      // 追加日志
      _appendHtpLog(msg);
      // 更新进度条
      if (msg.kind === 'gate_enter' && msg.gate) {
        _renderHtpPipeline(msg.gate, 'RUNNING');
        const gateInfo = _GATE_PROGRESS_HINTS[msg.gate] || { title: `正在执行 ${msg.gate}...`, sub: 'Agent 处理中' };
        document.getElementById('htpTitle').textContent = gateInfo.title;
        document.getElementById('htpSub').textContent = gateInfo.sub;
      }
      refreshTasks();
      return;
    }

    if (msg.type === 'status') {
      if (msg.status === 'CLARIFYING') {
        // 竞态保护：判断是「初始状态回放」还是「合法的二次澄清」
        // 如果距离澄清提交时间 < 5s，说明是 SSE 连接建立时回放的旧状态，忽略
        // 如果 ≥ 5s 或已清零（收到过 event），说明是后台执行完毕后的二次澄清
        if (_clarifySubmittedAt > 0 && (Date.now() - _clarifySubmittedAt) < 5000) {
          return;
        }
        source.close(); _homeSseSource = null;
        // 拉取任务详情获取问题列表
        try {
          const task = await apiFetch(`/api/tasks/${taskId}`);
          _showHomeClarifying(task);
        } catch {}
        refreshTasks();
      } else if (msg.status === 'REVIEWING') {
        // Architect 生成 spec 完成，进入审阅状态
        source.close(); _homeSseSource = null;
        try {
          const task = await apiFetch(`/api/tasks/${taskId}`);
          _showHomeReviewing(task);
        } catch {}
        refreshTasks();
      } else {
        // 收到非 CLARIFYING 状态，说明后台已成功恢复，清除竞态保护窗口
        _clarifySubmittedAt = 0;
        _renderHtpPipeline(msg.current_gate, msg.status);
      }
      return;
    }

    if (msg.type === 'done') {
      source.close(); _homeSseSource = null;
      try {
        const task = await apiFetch(`/api/tasks/${taskId}`);
        _showHomeDone(task);
      } catch { _showHomeDone(null); }
      refreshTasks();
      return;
    }

    if (msg.type === 'error') {
      source.close(); _homeSseSource = null;
      _stopHomeStatusPolling();
      _showHomeFailed(msg.message || '未知错误');
      refreshTasks();
    }
  };

  source.onerror = () => {
    // SSE 连接异常（服务器 reload / 网络抖动 / 浏览器节流）
    // 兜底策略：关闭连接 + 启动状态轮询，避免 UI 卡住
    if (source !== _homeSseSource) return;
    source.close();
    _homeSseSource = null;
    _startHomeStatusPolling(taskId);
  };
}

// ── 首页状态轮询兜底（SSE 失效时的安全网）─────────────────

let _homeStatusPollTimer = null;

/**
 * 启动状态轮询：每 3 秒主动拉一次任务状态，
 * 确保即使 SSE 断开也能感知 RUNNING → CLARIFYING/REVIEWING/DONE 的转换
 */
function _startHomeStatusPolling(taskId) {
  if (_homeStatusPollTimer) return;  // 已在轮询中
  _homeStatusPollTimer = setInterval(async () => {
    if (_homeTaskId !== taskId) {
      _stopHomeStatusPolling();
      return;
    }
    try {
      const task = await apiFetch(`/api/tasks/${taskId}`);
      if (task.status === 'CLARIFYING') {
        _stopHomeStatusPolling();
        _showHomeClarifying(task);
      } else if (task.status === 'REVIEWING') {
        _stopHomeStatusPolling();
        _showHomeReviewing(task);
      } else if (task.status === 'DONE') {
        _stopHomeStatusPolling();
        _showHomeDone(task);
      } else if (task.status === 'FAILED') {
        _stopHomeStatusPolling();
        _showHomeFailed(`任务执行失败（${task.current_gate}）`);
      } else if (task.status === 'RUNNING') {
        // 仍在执行：刷新进度条和侧边栏
        _renderHtpPipeline(task.current_gate, 'RUNNING');
        // 尝试重连 SSE（可能已恢复）
        if (!_homeSseSource) _startHomeSSE(taskId);
      }
      refreshTasks();
    } catch (e) {
      // 单次失败容忍：保持轮询继续尝试
    }
  }, 3000);
}

function _stopHomeStatusPolling() {
  if (_homeStatusPollTimer) {
    clearInterval(_homeStatusPollTimer);
    _homeStatusPollTimer = null;
  }
}

function _appendHtpLog(msg) {
  const log = document.getElementById('htpLog');
  if (!log) return;
  const line = document.createElement('div');
  line.className = 'htp-log-line';
  const kindClass = { gate_enter:'log-gate', gate_exit:'log-gate', agent_start:'log-agent',
    agent_end:'log-agent', task_final:'log-final', clarification_needed:'log-clarify' }[msg.kind] || '';
  line.innerHTML = `<span class="htp-log-kind ${kindClass}">${escHtml(msg.kind)}</span>`
    + (msg.gate ? ` <span class="htp-log-gate">${escHtml(msg.gate)}</span>` : '')
    + (msg.agent ? ` <span class="htp-log-agent">${escHtml(msg.agent)}</span>` : '');
  log.appendChild(line);
  log.scrollTop = log.scrollHeight;
}

function _showHomeClarifying(task) {
  _showHomePanel('clarifying');
  const questions = task?.clarification_questions || [];
  document.getElementById('htpQuestions').innerHTML = questions.map((q, i) => `
    <div class="clarification-question">
      <span class="clarification-q-num">Q${i+1}</span>
      <span class="clarification-q-text">${escHtml(q)}</span>
    </div>`).join('');
  document.getElementById('htpClarifyInput').value = '';
}

function _showHomeDone(task) {
  _showHomePanel('done');
  document.getElementById('htpDoneTitle').textContent = task?.title ? `「${task.title}」执行完成` : '任务执行完成';
  document.getElementById('htpDoneSub').textContent = `任务 ID：${_homeTaskId?.substring(0,12)}…`;
  const btn = document.getElementById('htpViewReportBtn');
  if (btn && _homeTaskId) {
    btn.onclick = () => { showTasks(); setTimeout(() => selectTask(_homeTaskId), 300); };
  }
}

function _showHomeFailed(reason) {
  _showHomePanel('failed');
  document.getElementById('htpFailedSub').textContent = reason || '请前往历史任务查看详情';
}

async function submitHomeClarification() {
  if (_clarifyLock) return;  // 防重复提交
  const input = document.getElementById('htpClarifyInput');
  if (!input || !_homeTaskId) return;
  const answer = input.value.trim();
  if (!answer) { toast('请输入澄清答复内容', 'error'); return; }

  _clarifyLock = true;
  const btn = document.getElementById('htpClarifyBtn');
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 提交中...'; }

  // ── 乐观更新：立即切换到 running 面板 ────────────────────────────
  // 设计理念：后端使用 BackgroundTasks，API 只是"接收"答复然后立即返回。
  // 即使 API 请求因网络问题失败/超时/被服务器 reload 中断，
  // 只要后端曾收到请求，后台任务就已经在执行了。
  // 因此前端应该乐观地切换状态，而不是等待 API 响应。
  _clarifySubmittedAt = Date.now();
  _showHomePanel('running');
  document.getElementById('htpTitle').textContent = '正在继续执行...';
  document.getElementById('htpSub').textContent = 'Planner 已收到答复，重新解析需求';
  document.getElementById('htpLog').innerHTML = '';
  _renderHtpPipeline('G0_Intake', 'RUNNING');
  _startHomeSSE(_homeTaskId);
  // 同时启动轮询兑底，避免 SSE 在服务器 reload 后幽默失效
  _startHomeStatusPolling(_homeTaskId);
  refreshTasks();

  // ── 异步发起 API 请求（不阻塞 UI 切换）─────────────────────
  try {
    await apiFetch(`/api/tasks/${_homeTaskId}/clarify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answer }),
    });
    toast('✅ 答复已提交，任务正在恢复执行', 'success');
  } catch (e) {
    // 超时或网络错误：后台任务可能已经在运行，不回退 UI
    if (e.message && (e.message.includes('超时') || e.message.includes('Failed to fetch'))) {
      toast('⚠️ 网络异常，但任务可能已在后台恢复，继续监听中...', 'info');
    } else {
      // 真实的业务错误（如4xx：任务状态不是 CLARIFYING）：回退到澄清界面
      toast('提交失败: ' + e.message, 'error');
      _showHomePanel('clarifying');
      _unlockClarifyButton();
      return;
    }
  } finally {
    // 业务路径成功（包含超时兑底）：释放锁，但保持按钮禁用（UI 已切换到 running）
    _clarifyLock = false;
  }
}

/**
 * 释放澄清提交锁并恢复按钮（仅在需要让用户重新提交时调用）
 */
function _unlockClarifyButton() {
  _clarifyLock = false;
  const btn = document.getElementById('htpClarifyBtn');
  if (btn) { btn.disabled = false; btn.innerHTML = '✔ 提交答复'; }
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

  // ── 乐观更新：立即启动 SSE 并刷新详情 ──────────────────────────
  // 不等待 API 响应，避免因网络中断/服务器 reload 导致 UI 卡死
  _sseClarifySubmittedAt = Date.now();
  startSSE(taskId);
  loadTaskDetail(taskId);

  // ── 异步发起 API 请求 ──────────────────────────────────────────
  try {
    await apiFetch(`/api/tasks/${taskId}/clarify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answer }),
    });
    toast('✅ 答复已提交，任务正在恢复执行', 'success');
  } catch (e) {
    if (e.message && (e.message.includes('超时') || e.message.includes('Failed to fetch'))) {
      toast('⚠️ 网络异常，但任务可能已在后台恢复，继续监听中...', 'info');
    } else {
      toast('提交失败: ' + e.message, 'error');
      // 业务错误：重新加载详情以恢复正确的 UI 状态
      await loadTaskDetail(taskId);
    }
  }
}

// ═══════════════════════════════════════════════════════════
// Spec 审阅交互
// ═══════════════════════════════════════════════════════════

/**
 * 提交 spec 修改意见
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
    await apiFetch(`/api/tasks/${taskId}/spec/feedback`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ feedback }),
    });
    toast('✅ 修改意见已提交，Architect 正在修订规格文档', 'success');
    // 启动 SSE 监听后续状态变化
    startSSE(taskId);
    // 切换到 running 状态显示
    await loadTaskDetail(taskId);
  } catch (e) {
    toast('提交失败: ' + e.message, 'error');
    if (btn) { btn.disabled = false; btn.innerHTML = '💬 提交修改意见'; }
    if (approveBtn) approveBtn.disabled = false;
  }
}

/**
 * 确认 spec 通过审阅
 */
async function approveSpec(taskId) {
  const btn = document.getElementById('specApproveBtn');
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 确认中...'; }
  const feedbackBtn = document.getElementById('specFeedbackBtn');
  if (feedbackBtn) feedbackBtn.disabled = true;

  try {
    await apiFetch(`/api/tasks/${taskId}/spec/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
    });
    toast('✅ 规格文档已通过审阅，流水线继续推进', 'success');
    // 启动 SSE 监听后续状态变化
    startSSE(taskId);
    await loadTaskDetail(taskId);
  } catch (e) {
    toast('确认失败: ' + e.message, 'error');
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
 * 首页显示 REVIEWING 状态面板
 */
async function _showHomeReviewing(task) {
  _showHomePanel('reviewing');
  // 加载 spec 内容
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
