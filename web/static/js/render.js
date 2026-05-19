/**
 * render.js — 视图渲染层
 * 所有 DOM 渲染函数，输入数据，输出 HTML 字符串或直接操作 DOM
 */

// ═══════════════════════════════════════════════════════════
// 任务列表
// ═══════════════════════════════════════════════════════════

function renderTaskList(tasks) {
  const el = document.getElementById('taskList');
  if (!tasks.length) {
    el.innerHTML = '<div class="center-placeholder">暂无任务</div>';
    return;
  }
  el.innerHTML = tasks.map(t => `
    <div class="task-item ${t.id === currentTaskId ? 'active' : ''}"
         data-task-id="${escHtml(t.id)}"
         onclick="selectTask('${escHtml(t.id)}')">
      <div class="task-item-title">${escHtml(t.title || t.id)}</div>
      <div class="task-item-meta">
        ${statusBadge(t.status)}
        <span class="task-item-id">${t.id.substring(0, 10)}…</span>
        <span class="task-item-time">${formatRelativeTime(t.updated_at)}</span>
      </div>
    </div>
  `).join('');
}

// ═══════════════════════════════════════════════════════════
// Gate 流水线
// ═══════════════════════════════════════════════════════════

/**
 * 渲染可交互的 Gate 流水线
 * @param {string} currentGate
 * @param {string} status
 * @param {Array}  artifacts  用于统计每个 Gate 的产物数量
 * @returns {string} HTML
 */
function renderGatePipeline(currentGate, status, artifacts) {
  const currentIdx = GATES.indexOf(currentGate);

  // 统计每个 Gate 的产物数量
  const artifactsByGate = {};
  (artifacts || []).forEach(a => {
    const g = a.owner_agent ? _agentToGate(a.owner_agent) : null;
    if (g) artifactsByGate[g] = (artifactsByGate[g] || 0) + 1;
  });

  const nodes = GATES.map((g, i) => {
    let nodeState = 'pending';
    if (status === 'DONE')        nodeState = 'done';
    else if (i < currentIdx)      nodeState = 'done';
    else if (i === currentIdx)    nodeState = status === 'FAILED' ? 'failed' : 'active';

    const connState = i > 0
      ? (status === 'DONE' || i <= currentIdx ? 'done' : i === currentIdx ? 'active' : '')
      : '';

    const artCount = artifactsByGate[g] || 0;

    return `
      ${i > 0 ? `<div class="gate-connector ${connState}"></div>` : ''}
      <div class="gate-node ${nodeState}" data-gate="${escHtml(g)}" onclick="showGatePanel('${escHtml(g)}')">
        <div class="gate-circle ${nodeState}"><span>${i}</span></div>
        <div class="gate-label">${GATE_LABELS[i]}</div>
        <div class="gate-artifact-count">${artCount > 0 ? artCount + ' 文件' : '—'}</div>
      </div>
    `;
  }).join('');

  return `
    <div class="gate-pipeline-wrap">
      <div class="gate-pipeline-title">Pipeline 进度 <span style="color:var(--text4);font-weight:400;text-transform:none;letter-spacing:0">— 点击 Gate 查看详情</span></div>
      <div class="gate-track">${nodes}</div>
    </div>
  `;
}

/**
 * 根据 agent 名称推断所属 Gate（简单映射）
 * @param {string} agent
 * @returns {string|null}
 */
function _agentToGate(agent) {
  const lower = agent.toLowerCase();
  for (const g of GATES) {
    if (lower.includes(g.toLowerCase().replace('g0_','').replace('g1_','')
        .replace('g2_','').replace('g3_','').replace('g4_','')
        .replace('g5_','').replace('g6_','').replace('g7_','').replace('g8_',''))) {
      return g;
    }
  }
  // 按 agent 名称前缀匹配
  const prefixMap = {
    'intake': 'G0_Intake', 'plan': 'G1_Plan', 'arch': 'G2_Arch',
    'gen': 'G3_Gen', 'review': 'G4_Review', 'security': 'G5_Security',
    'qa': 'G6_QA', 'debug': 'G7_Debug', 'deliver': 'G8_Deliver',
  };
  for (const [k, v] of Object.entries(prefixMap)) {
    if (lower.includes(k)) return v;
  }
  return null;
}

// ═══════════════════════════════════════════════════════════
// 任务详情整体
// ═══════════════════════════════════════════════════════════

function renderTaskDetail(task, events, artifacts, llmCalls) {
  const totalTokensIn  = llmCalls.reduce((s, c) => s + c.tokens_in,  0);
  const totalTokensOut = llmCalls.reduce((s, c) => s + c.tokens_out, 0);
  const totalCost      = llmCalls.reduce((s, c) => s + c.usd,        0);
  const cacheHits      = llmCalls.filter(c => c.cache_hit).length;
  const cacheRate      = llmCalls.length > 0 ? Math.round(cacheHits / llmCalls.length * 100) : 0;

  // CLARIFYING 状态：展示澄清问题卡片，不展示其他内容
  if (task.status === 'CLARIFYING') {
    const html = `
      <div class="task-header">
        <div class="task-title-block">
          <div class="task-title">${escHtml(task.title || '待确认任务')}</div>
          <div class="task-meta-row">
            ${statusBadge(task.status)}
            <span class="task-id-display">${escHtml(task.id)}</span>
          </div>
        </div>
      </div>
      ${renderClarificationCard(task)}
    `;
    document.getElementById('taskDetail').innerHTML = html;
    _taskData = { task, events, artifacts, llmCalls };
    return;
  }

  // REVIEWING 状态：展示 spec 审阅卡片
  if (task.status === 'REVIEWING') {
    const html = `
      <div class="task-header">
        <div class="task-title-block">
          <div class="task-title">${escHtml(task.title || '规格文档审阅')}</div>
          <div class="task-meta-row">
            ${statusBadge(task.status)}
            <span class="task-id-display">${escHtml(task.id)}</span>
          </div>
        </div>
      </div>
      ${renderGatePipeline(task.current_gate, task.status, artifacts)}
      <div id="specReviewContainer">
        <div class="loading-block"><div class="spinner"></div><div>加载规格文档...</div></div>
      </div>
    `;
    document.getElementById('taskDetail').innerHTML = html;
    _taskData = { task, events, artifacts, llmCalls };
    // 异步加载 spec 审阅内容
    _loadSpecReviewContent(task.id);
    return;
  }

  const html = `
    <div class="task-header">
      <div class="task-title-block">
        <div class="task-title">${escHtml(task.title || '未命名任务')}</div>
        <div class="task-meta-row">
          ${statusBadge(task.status)}
          <span class="task-id-display">${escHtml(task.id)}</span>
          <span class="task-time-display">创建于 ${formatDate(task.created_at)}</span>
        </div>
      </div>
      <div class="task-actions">
        ${task.status === 'RUNNING'
          ? `<button class="btn btn-ghost btn-sm" onclick="loadTaskDetail('${escHtml(task.id)}')">
               <span class="spinner" style="width:12px;height:12px;border-width:2px"></span> 刷新
             </button>`
          : ''}
      </div>
    </div>

    ${renderGatePipeline(task.current_gate, task.status, artifacts)}

    <div class="stats-grid">
      <div class="stat-card" data-color="blue">
        <div class="stat-label">LLM 调用</div>
        <div class="stat-value blue">${llmCalls.length}</div>
        <div class="stat-sub">缓存命中率 ${cacheRate}%</div>
      </div>
      <div class="stat-card" data-color="green">
        <div class="stat-label">产物文件</div>
        <div class="stat-value green">${artifacts.length}</div>
        <div class="stat-sub">跨 ${_countGates(artifacts)} 个 Gate</div>
      </div>
      <div class="stat-card" data-color="purple">
        <div class="stat-label">总 Token</div>
        <div class="stat-value purple">${_shortNum(totalTokensIn + totalTokensOut)}</div>
        <div class="stat-sub">In ${_shortNum(totalTokensIn)} / Out ${_shortNum(totalTokensOut)}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">总成本</div>
        <div class="stat-value" style="font-size:20px;color:var(--text)">${formatUSD(totalCost)}</div>
        <div class="stat-sub">预算 ${formatUSD(task.budget_usd || 0)}</div>
      </div>
    </div>

    <div class="tabs">
      <div class="tab ${currentTab === 'overview'  ? 'active' : ''}" data-tab="overview"  onclick="switchTab('overview')">
        概览
      </div>
      <div class="tab ${currentTab === 'artifacts' ? 'active' : ''}" data-tab="artifacts" onclick="switchTab('artifacts')">
        产物 <span class="tab-count">${artifacts.length}</span>
      </div>
      <div class="tab ${currentTab === 'events'    ? 'active' : ''}" data-tab="events"    onclick="switchTab('events')">
        事件流 <span class="tab-count">${events.length}</span>
      </div>
      <div class="tab ${currentTab === 'llm'       ? 'active' : ''}" data-tab="llm"       onclick="switchTab('llm')">
        LLM 调用 <span class="tab-count">${llmCalls.length}</span>
      </div>
    </div>

    <div id="tabContent">
      ${renderTab(currentTab, task, events, artifacts, llmCalls)}
    </div>
  `;

  document.getElementById('taskDetail').innerHTML = html;
  _taskData = { task, events, artifacts, llmCalls };
}

/** 统计产物涉及的 Gate 数量 */
function _countGates(artifacts) {
  const gates = new Set(artifacts.map(a => _agentToGate(a.owner_agent)).filter(Boolean));
  return gates.size || (artifacts.length > 0 ? 1 : 0);
}

/** 数字缩写 */
function _shortNum(n) {
  if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
  if (n >= 1000)    return (n / 1000).toFixed(1) + 'K';
  return String(n);
}

// ═══════════════════════════════════════════════════════════
// Spec 审阅卡片
// ═══════════════════════════════════════════════════════════

/**
 * 异步加载 spec 审阅内容（当前版本 + 历史版本列表）
 */
async function _loadSpecReviewContent(taskId) {
  const container = document.getElementById('specReviewContainer');
  if (!container) return;
  try {
    const [current, revisions] = await Promise.all([
      apiFetch(`/api/tasks/${taskId}/spec/current`),
      apiFetch(`/api/tasks/${taskId}/spec/revisions`),
    ]);
    container.innerHTML = renderSpecReviewCard(taskId, current, revisions);
  } catch (e) {
    container.innerHTML = `
      <div class="card" style="text-align:center;padding:28px">
        <div style="font-size:28px;margin-bottom:8px">⚠️</div>
        <div style="color:var(--red)">加载规格文档失败: ${escHtml(e.message)}</div>
        <button class="btn btn-ghost" style="margin-top:12px" onclick="_loadSpecReviewContent('${escHtml(taskId)}')">重试</button>
      </div>`;
  }
}

/**
 * 渲染 spec 审阅卡片（含文档内容、反馈输入、历史版本）
 */
function renderSpecReviewCard(taskId, current, revisions) {
  const versionList = revisions.map(r => {
    const statusLabel = { pending_review: '待审阅', revision_requested: '已反馈', approved: '已通过' }[r.status] || r.status;
    const statusCls = { pending_review: 'reviewing', revision_requested: 'clarifying', approved: 'done' }[r.status] || 'stale';
    const isActive = r.version === current.version;
    return `
      <div class="spec-version-item ${isActive ? 'active' : ''}" onclick="_viewSpecVersion('${escHtml(taskId)}', ${r.version})">
        <span class="spec-version-num">v${r.version}</span>
        <span class="badge badge-${statusCls}" style="font-size:10px">${statusLabel}</span>
        <span class="spec-version-time">${formatDate(r.created_at)}</span>
        ${r.feedback ? '<span class="spec-version-feedback" title="有反馈">💬</span>' : ''}
      </div>`;
  }).join('');

  return `
    <div class="spec-review-card">
      <div class="spec-review-header">
        <div class="spec-review-icon">📋</div>
        <div>
          <div class="spec-review-title">规格文档审阅</div>
          <div class="spec-review-desc">Architect 已生成规格文档（第 ${current.version} 版），请审阅后确认通过或提出修改意见</div>
        </div>
      </div>

      <!-- 版本历史 -->
      ${revisions.length > 1 ? `
      <div class="spec-versions-panel">
        <div class="spec-versions-title">📚 版本历史 (${revisions.length} 个版本)</div>
        <div class="spec-versions-list">${versionList}</div>
      </div>` : ''}

      <!-- Spec 内容展示 -->
      <div class="spec-content-panel">
        <div class="spec-content-tabs">
          <button class="spec-tab active" onclick="_switchSpecTab(this, 'spec')">📝 spec.md</button>
          <button class="spec-tab" onclick="_switchSpecTab(this, 'interfaces')">⚙️ interfaces.yaml</button>
          <button class="spec-tab" onclick="_switchSpecTab(this, 'feasibility')">✅ feasibility.md</button>
        </div>
        <div class="spec-content-body" id="specContentBody">
          <div class="md-preview">${_renderMarkdown(current.spec_content || '（空）')}</div>
        </div>
      </div>

      <!-- 操作区 -->
      <div class="spec-review-actions-wrap">
        <div class="spec-feedback-section">
          <textarea
            id="specFeedbackInput"
            class="spec-feedback-textarea"
            placeholder="如有修改意见，请在此输入（例如：需要增加分页接口、字段命名不合理等）..."
            rows="4"
          ></textarea>
        </div>
        <div class="spec-review-actions">
          <span class="spec-review-hint">确认通过后流水线将继续推进到代码生成阶段</span>
          <div class="spec-review-btns">
            <button class="btn btn-ghost" onclick="submitSpecFeedback('${escHtml(taskId)}')" id="specFeedbackBtn">
              💬 提交修改意见
            </button>
            <button class="btn btn-primary" onclick="approveSpec('${escHtml(taskId)}')" id="specApproveBtn">
              ✅ 确认通过
            </button>
          </div>
        </div>
      </div>
    </div>
  `;
}

// ═══════════════════════════════════════════════════════════
// 澄清问题卡片
// ═══════════════════════════════════════════════════════════

/**
 * 渲染 CLARIFYING 状态的澄清问题卡片
 * @param {object} task
 * @returns {string} HTML
 */
function renderClarificationCard(task) {
  const questions = task.clarification_questions || [];
  return `
    <div class="clarification-card">
      <div class="clarification-header">
        <div class="clarification-icon">🤔</div>
        <div>
          <div class="clarification-title">AI 需要进一步确认</div>
          <div class="clarification-desc">Planner 在解析需求时发现了一些歧义或缺失信息，请回答以下问题后继续执行</div>
        </div>
      </div>

      <div class="clarification-questions">
        ${questions.map((q, i) => `
          <div class="clarification-question">
            <span class="clarification-q-num">Q${i + 1}</span>
            <span class="clarification-q-text">${escHtml(q)}</span>
          </div>
        `).join('')}
      </div>

      <div class="clarification-input-wrap">
        <textarea
          id="clarificationInput"
          class="clarification-textarea"
          placeholder="请针对以上问题进行回答，可以逐条回答或综合说明..."
          rows="4"
        ></textarea>
        <div class="clarification-actions">
          <span class="clarification-hint">Ctrl + Enter 快速提交</span>
          <button class="btn btn-primary" onclick="submitClarification('${escHtml(task.id)}')" id="clarifyBtn">
            ✔ 提交答复
          </button>
        </div>
      </div>
    </div>
  `;
}

// ═══════════════════════════════════════════════════════════
// Tab 分发
// ═══════════════════════════════════════════════════════════

function renderTab(tab, task, events, artifacts, llmCalls) {
  if (tab === 'overview')  return renderOverview(task, events, llmCalls);
  if (tab === 'artifacts') return renderArtifacts(artifacts, task.id);
  if (tab === 'events')    return renderEvents(events);
  if (tab === 'llm')       return renderLLMCalls(llmCalls);
  return '';
}

// ═══════════════════════════════════════════════════════════
// 概览 Tab
// ═══════════════════════════════════════════════════════════

function renderOverview(task, events, llmCalls) {
  const keyEvents = events.filter(e => KEY_EVENT_KINDS.includes(e.kind));
  const totalCost = llmCalls.reduce((s, c) => s + c.usd, 0);
  const budget    = task.budget_usd || 0;
  const ratio     = budget > 0 ? Math.min(totalCost / budget * 100, 100) : 0;
  const ratioStr  = budget > 0 ? ratio.toFixed(1) + '%' : null;

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">任务信息</div>
      </div>
      <table class="info-table">
        <tr>
          <td class="label">状态</td>
          <td class="value">${statusBadge(task.status)}</td>
        </tr>
        <tr>
          <td class="label">当前 Gate</td>
          <td class="value"><span class="mono text-accent">${escHtml(task.current_gate)}</span></td>
        </tr>
        <tr>
          <td class="label">创建时间</td>
          <td class="value">${formatDate(task.created_at)}</td>
        </tr>
        <tr>
          <td class="label">更新时间</td>
          <td class="value">${formatDate(task.updated_at)}</td>
        </tr>
        <tr>
          <td class="label">预算 / 花费</td>
          <td class="value">
            <span class="text-green">${formatUSD(totalCost)}</span>
            <span class="text-muted"> / ${formatUSD(budget)}</span>
            ${ratioStr ? `
            <div class="budget-bar-wrap">
              <div class="budget-bar-track">
                <div class="budget-bar-fill ${ratio > 80 ? 'warn' : ''}" style="width:${ratio}%"></div>
              </div>
              <span class="text-xs text-muted" style="margin-top:3px;display:block">已用 ${ratioStr}</span>
            </div>` : ''}
          </td>
        </tr>
      </table>
    </div>

    ${keyEvents.length ? `
    <div class="card">
      <div class="card-header">
        <div class="card-title" style="color:var(--yellow)">⚠ 关键事件</div>
        <span class="text-xs text-muted">${keyEvents.length} 条</span>
      </div>
      <div class="event-list">
        ${keyEvents.map(e => `
          <div class="event-row">
            <span class="event-seq">#${e.seq}</span>
            <span class="event-kind-tag ${escHtml(e.kind)}">${escHtml(e.kind)}</span>
            <span class="event-gate">${escHtml(e.gate  || '-')}</span>
            <span class="event-agent">${escHtml(e.agent || '-')}</span>
            <span class="event-time">${formatDate(e.created_at)}</span>
          </div>
        `).join('')}
      </div>
    </div>
    ` : `
    <div class="card" style="text-align:center;padding:28px">
      <div style="font-size:28px;margin-bottom:8px">✅</div>
      <div style="color:var(--green);font-weight:600;margin-bottom:4px">主路径一次通过</div>
      <div class="text-sm text-muted">无违规、无预算警告、无回滚事件</div>
    </div>
    `}
  `;
}

// ═══════════════════════════════════════════════════════════
// 产物 Tab — 按 Gate 分组
// ═══════════════════════════════════════════════════════════

function renderArtifacts(artifacts, taskId) {
  if (!artifacts.length) {
    return `<div class="card center-placeholder">
      <div style="font-size:24px;margin-bottom:8px">📭</div>
      <div>暂无产物文件</div>
    </div>`;
  }

  // 按 Gate 分组
  const groups = {};
  const ungrouped = [];
  artifacts.forEach(a => {
    const gate = _agentToGate(a.owner_agent);
    if (gate) {
      if (!groups[gate]) groups[gate] = [];
      groups[gate].push(a);
    } else {
      ungrouped.push(a);
    }
  });

  // 按 GATES 顺序排列
  const orderedGroups = GATES
    .filter(g => groups[g])
    .map(g => ({ gate: g, items: groups[g] }));
  if (ungrouped.length) orderedGroups.push({ gate: null, items: ungrouped });

  const totalSize = artifacts.reduce((s, a) => s + a.size_bytes, 0);

  return `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:14px">
      <div class="text-muted text-sm">${artifacts.length} 个文件 · ${_formatBytes(totalSize)}</div>
      <button class="btn btn-ghost btn-sm" onclick="expandAllGroups()">展开全部</button>
    </div>
    ${orderedGroups.map(({ gate, items }) => {
      const gateIdx  = gate ? GATES.indexOf(gate) : -1;
      const gateLabel = gate ? GATE_LABELS[gateIdx] : '其他';
      const gateId   = gate || 'other';
      return `
        <div class="gate-group" id="group-${escHtml(gateId)}">
          <div class="gate-group-header" onclick="toggleGroup('${escHtml(gateId)}')">
            ${gate ? `<span class="gate-group-badge">G${gateIdx}</span>` : ''}
            <span class="gate-group-name">${escHtml(gateLabel)}</span>
            <span class="gate-group-count">${items.length} 个文件</span>
            <span class="gate-group-chevron">▼</span>
          </div>
          <div class="gate-group-body">
            ${items.map(a => `
              <div class="artifact-item">
                <div class="artifact-icon">${getFileIcon(a.path)}</div>
                <div class="artifact-info" onclick="viewArtifact('${escHtml(taskId)}', '${escHtml(a.path)}')">
                  <div class="artifact-path">${escHtml(a.path)}</div>
                  <div class="artifact-meta">${_formatBytes(a.size_bytes)} · ${escHtml(a.hash.substring(0, 10))}… · ${formatDate(a.created_at)}</div>
                </div>
                <span class="artifact-owner">${escHtml(a.owner_agent)}</span>
                <div class="artifact-actions">
                  <button class="btn-icon" title="预览" onclick="viewArtifact('${escHtml(taskId)}', '${escHtml(a.path)}')">👁</button>
                  <button class="btn-icon" title="下载" onclick="downloadArtifact('${escHtml(taskId)}', '${escHtml(a.path)}')">⬇</button>
                </div>
              </div>
            `).join('')}
          </div>
        </div>
      `;
    }).join('')}
  `;
}

/** 格式化字节数 */
function _formatBytes(bytes) {
  if (bytes < 1024)       return bytes + ' B';
  if (bytes < 1024*1024)  return (bytes/1024).toFixed(1) + ' KB';
  return (bytes/1024/1024).toFixed(2) + ' MB';
}

// ═══════════════════════════════════════════════════════════
// 事件流 Tab
// ═══════════════════════════════════════════════════════════

function renderEvents(events) {
  if (!events.length) return '<div class="card center-placeholder">暂无事件</div>';
  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">事件流</div>
        <span class="text-xs text-muted">${events.length} 条</span>
      </div>
      <div class="event-list">
        <div class="event-row header-row">
          <span>SEQ</span><span>KIND</span><span>GATE</span><span>AGENT</span><span>TIME</span>
        </div>
        ${events.map(e => `
          <div class="event-row">
            <span class="event-seq">${e.seq}</span>
            <span class="event-kind-tag ${escHtml(e.kind)}">${escHtml(e.kind)}</span>
            <span class="event-gate">${escHtml(e.gate  || '-')}</span>
            <span class="event-agent">${escHtml(e.agent || '-')}</span>
            <span class="event-time">${formatDate(e.created_at)}</span>
          </div>
        `).join('')}
      </div>
    </div>
  `;
}

// ═══════════════════════════════════════════════════════════
// LLM 调用 Tab
// ═══════════════════════════════════════════════════════════

function renderLLMCalls(llmCalls) {
  if (!llmCalls.length) {
    return '<div class="card center-placeholder">无 LLM 调用记录（Stub 模式）</div>';
  }

  // 按 agent 汇总
  const byAgent = {};
  llmCalls.forEach(c => {
    if (!byAgent[c.agent]) byAgent[c.agent] = { calls: 0, tokens_in: 0, tokens_out: 0, usd: 0, cache: 0 };
    byAgent[c.agent].calls++;
    byAgent[c.agent].tokens_in  += c.tokens_in;
    byAgent[c.agent].tokens_out += c.tokens_out;
    byAgent[c.agent].usd        += c.usd;
    if (c.cache_hit) byAgent[c.agent].cache++;
  });

  return `
    <div class="card">
      <div class="card-header"><div class="card-title">Agent 汇总</div></div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Agent</th>
              <th class="text-right">调用</th>
              <th class="text-right">缓存</th>
              <th class="text-right">Tokens In</th>
              <th class="text-right">Tokens Out</th>
              <th class="text-right">成本</th>
            </tr>
          </thead>
          <tbody>
            ${Object.entries(byAgent).map(([agent, s]) => `
              <tr>
                <td style="color:var(--purple)">${escHtml(agent)}</td>
                <td class="text-right mono">${s.calls}</td>
                <td class="text-right"><span class="cache-hit">${s.cache}</span> / ${s.calls}</td>
                <td class="text-right mono">${s.tokens_in.toLocaleString()}</td>
                <td class="text-right mono">${s.tokens_out.toLocaleString()}</td>
                <td class="text-right mono text-green">${formatUSD(s.usd)}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">调用明细</div></div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>#</th><th>Agent</th><th>Gate</th><th>Model</th>
              <th class="text-right">In</th><th class="text-right">Out</th>
              <th>Cache</th><th>Status</th>
              <th class="text-right">Cost</th><th class="text-right">ms</th>
            </tr>
          </thead>
          <tbody>
            ${llmCalls.map((c, i) => `
              <tr>
                <td class="mono text-muted">${i + 1}</td>
                <td style="color:var(--purple)">${escHtml(c.agent)}</td>
                <td class="mono text-sm text-muted">${escHtml(c.gate || '-')}</td>
                <td class="mono text-sm text-muted">${escHtml(c.model)}</td>
                <td class="text-right mono">${c.tokens_in.toLocaleString()}</td>
                <td class="text-right mono">${c.tokens_out.toLocaleString()}</td>
                <td class="text-right ${c.cache_hit ? 'cache-hit' : 'cache-miss'}">${c.cache_hit ? '✓' : '—'}</td>
                <td class="text-sm">${escHtml(c.status)}</td>
                <td class="text-right mono text-green">${formatUSD(c.usd)}</td>
                <td class="text-right mono text-muted">${c.duration_ms}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

// ═══════════════════════════════════════════════════════════
// Gate 详情面板内容
// ═══════════════════════════════════════════════════════════

/**
 * 渲染 Gate 侧滑面板内容
 * @param {string} gate   Gate 标识符
 * @param {object} data   { task, events, artifacts, llmCalls }
 */
function renderGatePanelContent(gate, data) {
  const { task, events, artifacts, llmCalls } = data;
  const gateIdx   = GATES.indexOf(gate);
  const gateLabel = GATE_LABELS[gateIdx] || gate;

  // 该 Gate 的数据
  const gateEvents   = events.filter(e => e.gate === gate);
  const gateArtifacts = artifacts.filter(a => _agentToGate(a.owner_agent) === gate);
  const gateLLM      = llmCalls.filter(c => c.gate === gate);

  // Gate 状态
  const currentIdx = GATES.indexOf(task.current_gate);
  let gateState = 'pending';
  if (task.status === 'DONE')     gateState = 'done';
  else if (gateIdx < currentIdx)  gateState = 'done';
  else if (gateIdx === currentIdx) gateState = task.status === 'FAILED' ? 'failed' : 'active';

  const gateCost = gateLLM.reduce((s, c) => s + c.usd, 0);
  const gateTokens = gateLLM.reduce((s, c) => s + c.tokens_in + c.tokens_out, 0);

  // 更新面板头部
  document.getElementById('gatePanelIcon').className = `gate-panel-icon ${gateState}`;
  document.getElementById('gatePanelIcon').textContent = gateIdx;
  document.getElementById('gatePanelName').textContent = gateLabel;
  document.getElementById('gatePanelSub').textContent  = gate;

  return `
    ${gateState !== 'pending' ? `
    <div class="gate-panel-section">
      <div class="gate-panel-section-title">统计</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
        ${_miniStat('事件', gateEvents.length, 'var(--blue)')}
        ${_miniStat('产物', gateArtifacts.length, 'var(--green)')}
        ${_miniStat('LLM 调用', gateLLM.length, 'var(--purple)')}
        ${_miniStat('成本', formatUSD(gateCost), 'var(--text)')}
      </div>
    </div>
    ` : ''}

    ${gateArtifacts.length ? `
    <div class="gate-panel-section">
      <div class="gate-panel-section-title">产物文件 (${gateArtifacts.length})</div>
      ${gateArtifacts.map(a => `
        <div class="artifact-item" style="padding:8px 0;border-top:1px solid var(--border)">
          <div class="artifact-icon" style="width:28px;height:28px;font-size:13px">${getFileIcon(a.path)}</div>
          <div class="artifact-info" onclick="viewArtifact('${escHtml(task.id)}', '${escHtml(a.path)}');closeGatePanel()">
            <div class="artifact-path" style="font-size:11px">${escHtml(a.path)}</div>
            <div class="artifact-meta">${_formatBytes(a.size_bytes)}</div>
          </div>
          <div class="artifact-actions">
            <button class="btn-icon" title="预览" onclick="viewArtifact('${escHtml(task.id)}', '${escHtml(a.path)}');closeGatePanel()">👁</button>
            <button class="btn-icon" title="下载" onclick="downloadArtifact('${escHtml(task.id)}', '${escHtml(a.path)}')">⬇</button>
          </div>
        </div>
      `).join('')}
    </div>
    ` : ''}

    ${gateEvents.length ? `
    <div class="gate-panel-section">
      <div class="gate-panel-section-title">事件 (${gateEvents.length})</div>
      ${gateEvents.map(e => `
        <div style="display:flex;align-items:center;gap:8px;padding:5px 0;border-bottom:1px solid var(--border)">
          <span class="event-kind-tag ${escHtml(e.kind)}" style="font-size:10px">${escHtml(e.kind)}</span>
          <span style="font-size:11px;color:var(--purple)">${escHtml(e.agent || '-')}</span>
          <span style="font-size:10px;color:var(--text4);margin-left:auto">${formatDate(e.created_at)}</span>
        </div>
      `).join('')}
    </div>
    ` : ''}

    ${gateLLM.length ? `
    <div class="gate-panel-section">
      <div class="gate-panel-section-title">LLM 调用 (${gateLLM.length}) · ${_shortNum(gateTokens)} tokens</div>
      ${gateLLM.map((c, i) => `
        <div style="display:flex;align-items:center;gap:8px;padding:5px 0;border-bottom:1px solid var(--border)">
          <span style="font-size:10px;color:var(--text4);font-family:var(--mono)">#${i+1}</span>
          <span style="font-size:11px;color:var(--purple)">${escHtml(c.agent)}</span>
          <span style="font-size:10px;color:var(--text3);font-family:var(--mono)">${c.tokens_in+c.tokens_out} tok</span>
          <span class="${c.cache_hit ? 'cache-hit' : 'cache-miss'}" style="font-size:10px">${c.cache_hit ? '✓ cache' : '—'}</span>
          <span style="font-size:10px;color:var(--green);margin-left:auto">${formatUSD(c.usd)}</span>
        </div>
      `).join('')}
    </div>
    ` : ''}

    ${gateState === 'pending' ? `
    <div style="text-align:center;padding:32px;color:var(--text3)">
      <div style="font-size:24px;margin-bottom:8px">⏳</div>
      <div>此 Gate 尚未执行</div>
    </div>
    ` : ''}
  `;
}

function _miniStat(label, value, color) {
  return `
    <div style="background:var(--bg3);border:1px solid var(--border);border-radius:var(--r-sm);padding:10px 12px">
      <div style="font-size:10px;color:var(--text3);margin-bottom:4px">${label}</div>
      <div style="font-size:18px;font-weight:700;color:${color}">${value}</div>
    </div>
  `;
}
