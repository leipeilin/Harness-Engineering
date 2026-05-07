/**
 * render.js — 视图渲染层
 * 所有 DOM 渲染函数，输入数据，输出 HTML 字符串或直接操作 DOM
 */

// ── 任务列表 ──

/**
 * 渲染侧边栏任务列表
 * @param {Array} tasks
 */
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
        <span class="task-item-id">${t.id.substring(0, 12)}…</span>
      </div>
    </div>
  `).join('');
}

// ── Gate 进度条 ──

/**
 * 渲染 Gate 进度轨道
 * @param {string} currentGate
 * @param {string} status  任务状态
 * @returns {string} HTML
 */
function renderGateProgress(currentGate, status) {
  const currentIdx = GATES.indexOf(currentGate);
  return `
    <div class="gate-progress">
      <div class="card-title">Gate 进度</div>
      <div class="gate-track">
        ${GATES.map((g, i) => {
          let cls = '';
          if (status === 'DONE')        cls = 'done';
          else if (i < currentIdx)      cls = 'done';
          else if (i === currentIdx)    cls = status === 'FAILED' ? 'failed' : 'active';
          const connectorDone = i <= currentIdx && status === 'DONE' ? 'done' : i < currentIdx ? 'done' : '';
          return `
            ${i > 0 ? `<div class="gate-connector ${connectorDone}"></div>` : ''}
            <div class="gate-node">
              <div class="gate-circle ${cls}">${i}</div>
              <div class="gate-label">${GATE_LABELS[i]}</div>
            </div>
          `;
        }).join('')}
      </div>
    </div>
  `;
}

// ── 任务详情整体 ──

/**
 * 渲染完整任务详情页并写入 DOM
 * @param {object} task
 * @param {Array}  events
 * @param {Array}  artifacts
 * @param {Array}  llmCalls
 */
function renderTaskDetail(task, events, artifacts, llmCalls) {
  const totalTokensIn  = llmCalls.reduce((s, c) => s + c.tokens_in,  0);
  const totalTokensOut = llmCalls.reduce((s, c) => s + c.tokens_out, 0);
  const totalCost      = llmCalls.reduce((s, c) => s + c.usd,        0);
  const cacheHits      = llmCalls.filter(c => c.cache_hit).length;

  const html = `
    <div class="task-header">
      <div class="task-title-block">
        <div class="task-title">${escHtml(task.title || '未命名任务')}</div>
        <div class="task-id-display">${escHtml(task.id)}</div>
      </div>
      <div class="task-actions">
        ${statusBadge(task.status)}
        ${task.status === 'RUNNING'
          ? `<button class="btn btn-ghost btn-sm" onclick="loadTaskDetail('${escHtml(task.id)}')">↻ 刷新</button>`
          : ''}
      </div>
    </div>

    ${renderGateProgress(task.current_gate, task.status)}

    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-label">LLM 调用</div>
        <div class="stat-value blue">${llmCalls.length}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">缓存命中</div>
        <div class="stat-value green">${cacheHits}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">总 Token</div>
        <div class="stat-value purple">${(totalTokensIn + totalTokensOut).toLocaleString()}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">总成本</div>
        <div class="stat-value" style="font-size:18px;">${formatUSD(totalCost)}</div>
      </div>
    </div>

    <div class="tabs">
      <div class="tab ${currentTab === 'overview'  ? 'active' : ''}" data-tab="overview"   onclick="switchTab('overview')">概览</div>
      <div class="tab ${currentTab === 'events'    ? 'active' : ''}" data-tab="events"     onclick="switchTab('events')">事件流 <span class="text-muted text-sm">(${events.length})</span></div>
      <div class="tab ${currentTab === 'artifacts' ? 'active' : ''}" data-tab="artifacts"  onclick="switchTab('artifacts')">产物 <span class="text-muted text-sm">(${artifacts.length})</span></div>
      <div class="tab ${currentTab === 'llm'       ? 'active' : ''}" data-tab="llm"        onclick="switchTab('llm')">LLM 调用 <span class="text-muted text-sm">(${llmCalls.length})</span></div>
    </div>

    <div id="tabContent">
      ${renderTab(currentTab, task, events, artifacts, llmCalls)}
    </div>
  `;

  document.getElementById('taskDetail').innerHTML = html;
  // 保存数据供 tab 切换复用（模块级变量，不污染 window）
  _taskData = { task, events, artifacts, llmCalls };
}

// ── Tab 分发 ──

/**
 * 根据当前 tab 分发到对应渲染函数
 */
function renderTab(tab, task, events, artifacts, llmCalls) {
  if (tab === 'overview')  return renderOverview(task, events, llmCalls);
  if (tab === 'events')    return renderEvents(events);
  if (tab === 'artifacts') return renderArtifacts(artifacts, task.id);
  if (tab === 'llm')       return renderLLMCalls(llmCalls);
  return '';
}

// ── 概览 Tab ──

function renderOverview(task, events, llmCalls) {
  const keyEvents = events.filter(e => KEY_EVENT_KINDS.includes(e.kind));
  const totalCost = llmCalls.reduce((s, c) => s + c.usd, 0);
  const budget    = task.budget_usd || 0;
  const ratio     = budget > 0 ? (totalCost / budget * 100).toFixed(1) : null;

  return `
    <div class="card">
      <div class="card-title">任务信息</div>
      <table style="width:100%">
        <tr><td class="label-cell">状态</td>      <td class="value-cell">${statusBadge(task.status)}</td></tr>
        <tr><td class="label-cell">当前 Gate</td> <td class="value-cell text-mono text-accent">${escHtml(task.current_gate)}</td></tr>
        <tr><td class="label-cell">创建时间</td>  <td class="value-cell">${formatDate(task.created_at)}</td></tr>
        <tr><td class="label-cell">更新时间</td>  <td class="value-cell">${formatDate(task.updated_at)}</td></tr>
        <tr><td class="label-cell">预算</td>      <td class="value-cell">${formatUSD(budget)} ${ratio ? `<span class="text-muted text-sm">(已用 ${ratio}%)</span>` : ''}</td></tr>
        <tr><td class="label-cell">实际花费</td>  <td class="value-cell text-green">${formatUSD(totalCost)}</td></tr>
      </table>
    </div>

    ${keyEvents.length ? `
    <div class="card">
      <div class="card-title">⚠ 关键事件</div>
      <div class="event-list">
        ${keyEvents.map(e => `
          <div class="event-row">
            <span class="event-seq">#${e.seq}</span>
            <span class="event-kind ${escHtml(e.kind)}">${escHtml(e.kind)}</span>
            <span class="event-gate">${escHtml(e.gate  || '-')}</span>
            <span class="event-agent">${escHtml(e.agent || '-')}</span>
            <span class="event-time">${formatDate(e.created_at)}</span>
          </div>
        `).join('')}
      </div>
    </div>
    ` : `
    <div class="card" style="text-align:center;color:var(--green);padding:20px">
      ✅ 主路径一次通过，无异常事件
    </div>
    `}
  `;
}

// ── 事件流 Tab ──

function renderEvents(events) {
  if (!events.length) return '<div class="card center-placeholder">暂无事件</div>';
  return `
    <div class="card">
      <div class="card-title">事件流（共 ${events.length} 条）</div>
      <div class="event-list">
        <div class="event-row" style="color:var(--text3);font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:0.6px">
          <span>SEQ</span><span>KIND</span><span>GATE</span><span>AGENT</span><span>TIME</span>
        </div>
        ${events.map(e => `
          <div class="event-row">
            <span class="event-seq">${e.seq}</span>
            <span class="event-kind ${escHtml(e.kind)}">${escHtml(e.kind)}</span>
            <span class="event-gate">${escHtml(e.gate  || '-')}</span>
            <span class="event-agent">${escHtml(e.agent || '-')}</span>
            <span class="event-time">${formatDate(e.created_at)}</span>
          </div>
        `).join('')}
      </div>
    </div>
  `;
}

// ── 产物 Tab ──

function renderArtifacts(artifacts, taskId) {
  if (!artifacts.length) return '<div class="card center-placeholder">暂无产物</div>';
  return `
    <div class="card">
      <div class="card-title">产物清单（共 ${artifacts.length} 个）</div>
      ${artifacts.map(a => `
        <div class="artifact-item" onclick="viewArtifact('${escHtml(taskId)}', '${escHtml(a.path)}')">
          <div class="artifact-icon">${getFileIcon(a.path)}</div>
          <div class="artifact-info">
            <div class="artifact-path">${escHtml(a.path)}</div>
            <div class="artifact-meta">${a.size_bytes} bytes · ${escHtml(a.hash.substring(0, 12))}…</div>
          </div>
          <div class="artifact-owner">${escHtml(a.owner_agent)}</div>
        </div>
      `).join('')}
    </div>
  `;
}

// ── LLM 调用 Tab ──

function renderLLMCalls(llmCalls) {
  if (!llmCalls.length) return '<div class="card center-placeholder">无 LLM 调用（Stub 模式）</div>';

  // 按 agent 汇总
  const byAgent = {};
  llmCalls.forEach(c => {
    if (!byAgent[c.agent]) byAgent[c.agent] = { calls: 0, tokens_in: 0, tokens_out: 0, usd: 0 };
    byAgent[c.agent].calls++;
    byAgent[c.agent].tokens_in  += c.tokens_in;
    byAgent[c.agent].tokens_out += c.tokens_out;
    byAgent[c.agent].usd        += c.usd;
  });

  return `
    <div class="card">
      <div class="card-title">Agent 汇总</div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Agent</th>
              <th class="text-right">调用次数</th>
              <th class="text-right">Tokens In</th>
              <th class="text-right">Tokens Out</th>
              <th class="text-right">成本</th>
            </tr>
          </thead>
          <tbody>
            ${Object.entries(byAgent).map(([agent, s]) => `
              <tr>
                <td class="text-purple">${escHtml(agent)}</td>
                <td class="text-right mono">${s.calls}</td>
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
      <div class="card-title">调用明细</div>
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
                <td class="text-purple">${escHtml(c.agent)}</td>
                <td class="mono text-sm">${escHtml(c.gate || '-')}</td>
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
