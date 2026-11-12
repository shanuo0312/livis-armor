const state = { runs: [], approvals: [], ledger: [], stats: {}, selectedRun: null, paused: false, filter: "all", ledgerRun: "all", ledgerEvent: "all", view: "overview" };
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const statusNames = { received: "已接收", planned: "已规划", queued: "排队中", claimed: "已领取", running: "执行中", waiting_approval: "待审批", waiting_input: "待输入", scheduled: "已调度", succeeded: "已完成", failed: "异常", fused: "已熔断", cancelled: "已取消" };
const viewNames = { overview: ["态势中心", "OVERVIEW"], runs: ["运行矩阵", "RUN MATRIX"], ledger: ["事件账本", "EVENT LEDGER"], plugins: ["插件网络", "PLUGIN NETWORK"] };

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.message || `HTTP ${response.status}`);
  return body;
}

function formatTime(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(new Date(value));
}

function shortId(value = "") { return value.length > 18 ? `${value.slice(0, 10)}…${value.slice(-5)}` : value; }
function escapeHtml(value = "") { return String(value).replace(/[&<>'"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" }[c])); }

function setView(view) {
  state.view = view;
  $$(".nav-item").forEach(node => node.classList.toggle("active", node.dataset.view === view));
  $$(".view").forEach(node => node.classList.toggle("active", node.id === `view-${view}`));
  $("#viewTitle").textContent = viewNames[view][0];
  $("#viewCode").textContent = viewNames[view][1];
  if (view === "ledger") renderLedger();
}

async function refresh() {
  if (state.paused) return;
  try {
    const [stats, runs, approvals, ledger] = await Promise.all([api("/api/v1/stats"), api("/api/v1/runs"), api("/api/v1/approvals"), api("/api/v1/ledger")]);
    state.stats = stats; state.runs = runs.items || []; state.approvals = approvals.items || []; state.ledger = ledger.items || [];
    render();
  } catch (error) { toast(error.message, true); }
}

function render() {
  const by = state.stats.runsByStatus || {};
  const active = ["queued", "claimed", "running", "scheduled"].reduce((sum, key) => sum + (by[key] || 0), 0);
  $("#activeRuns").textContent = active;
  $("#eventCount").textContent = state.stats.eventCount || 0;
  $("#pendingApprovals").textContent = state.stats.pendingApprovals || 0;
  $("#runnerCount").textContent = (state.stats.runners || []).length;
  $("#nodeEvents").textContent = `${state.stats.eventCount || 0} RECEIVED`;
  $("#nodeRunners").textContent = `${(state.stats.runners || []).length} READY`;
  $("#approvalBadge").textContent = state.approvals.length;
  renderRuns(); renderApprovals(); renderPlugins(); renderEventStream(); renderLedgerFilters(); renderLedger();
}

function runRow(run) {
  return `<div class="run-row" data-run-id="${escapeHtml(run.runId)}"><span class="status-light ${escapeHtml(run.status)}"></span><span class="run-name"><strong>${escapeHtml(shortId(run.runId))}</strong><small>${escapeHtml(run.summary || run.ruleId)}</small></span><span class="run-meta">${escapeHtml(run.runner)}</span><span class="status-pill">${escapeHtml(statusNames[run.status] || run.status)}</span><time class="run-time">${formatTime(run.updatedAt)}</time></div>`;
}

function renderRuns() {
  $("#recentRuns").innerHTML = state.runs.length ? state.runs.slice(0, 5).map(runRow).join("") : '<div class="empty-state">尚无运行记录</div>';
  const filtered = state.filter === "all" ? state.runs : state.runs.filter(run => run.status === state.filter);
  $("#runTableBody").innerHTML = filtered.length ? filtered.map(run => `<tr data-run-id="${escapeHtml(run.runId)}"><td><code>${escapeHtml(shortId(run.runId))}</code></td><td><span class="status-pill">${escapeHtml(statusNames[run.status] || run.status)}</span></td><td>${escapeHtml(run.runner)}</td><td>${escapeHtml(run.ruleId)} · v${run.ruleVersion}</td><td>${formatTime(run.updatedAt)}</td><td><button class="row-arrow">→</button></td></tr>`).join("") : '<tr><td colspan="6"><div class="empty-state">没有匹配的运行记录</div></td></tr>';
  $$('[data-run-id]').forEach(node => node.addEventListener("click", () => selectRun(node.dataset.runId)));
}

function renderApprovals() {
  $("#approvalList").innerHTML = state.approvals.length ? state.approvals.slice(0, 3).map(item => `<article class="approval-item"><strong>${escapeHtml(item.request.title || item.actionKey)}</strong><p>${escapeHtml(item.request.text || `Run ${shortId(item.runId)} 正在等待你的决策`)}</p><div class="approval-actions"><button class="approve" data-approval="${escapeHtml(item.approvalId)}" data-decision="approved">授权继续</button><button class="reject" data-approval="${escapeHtml(item.approvalId)}" data-decision="rejected">拒绝</button></div></article>`).join("") : '<div class="empty-state">没有等待中的审批</div>';
  $$('[data-approval]').forEach(button => button.addEventListener("click", event => { event.stopPropagation(); decide(button.dataset.approval, button.dataset.decision); }));
}

function renderEventStream() {
  const events = state.runs.slice(0, 6).map((run, index) => ({ type: run.status === "waiting_approval" ? "approval.requested" : `run.${run.status}`, label: run.summary || run.ruleId, time: run.updatedAt, icon: ["◇", "⌁", "◌", "↗"][index % 4] }));
  $("#eventStream").innerHTML = events.length ? events.map(item => `<div class="event-item"><span class="event-glyph">${item.icon}</span><span><strong>${escapeHtml(item.type)}</strong><p>${escapeHtml(item.label)}</p></span><time>${formatTime(item.time)}</time></div>`).join("") : '<div class="empty-state compact">等待事件信号…</div>';
}

function renderPlugins() {
  const runners = state.stats.runners || [];
  const staticPlugins = [
    ["⌾", "Event Intake", "CLI / SDK event normalization", "CORE"],
    ["≋", "SQLite Ledger", "Append-only event store with WAL", "CONNECTED"],
    ["◇", "Policy Guard", "Approval and effect boundaries", "ACTIVE"],
    ["⌁", "Command Host", "Language-agnostic JSONL runners", "READY"],
  ];
  runners.forEach(name => staticPlugins.push(["◉", name, "Registered Agent Runner", "READY"]));
  $("#pluginScore").textContent = staticPlugins.length;
  $("#pluginGrid").innerHTML = staticPlugins.map(item => `<article class="plugin-card glass-panel"><span class="plugin-icon">${item[0]}</span><h3>${escapeHtml(item[1])}</h3><p>${escapeHtml(item[2])}</p><footer><span class="live-dot"></span>${item[3]}</footer></article>`).join("");
}

async function selectRun(runId, openDrawer = true) {
  try {
    const detail = await api(`/api/v1/runs/${encodeURIComponent(runId)}`);
    state.selectedRun = detail;
    if (openDrawer) showDrawer(detail);
  } catch (error) { toast(error.message, true); }
}

function renderLedgerFilters() {
  const runSelect = $("#ledgerRunFilter");
  const eventSelect = $("#ledgerEventFilter");
  const runOptions = state.ledger.map(group => `<option value="${escapeHtml(group.run.runId)}">${escapeHtml(shortId(group.run.runId))} · ${escapeHtml(statusNames[group.run.status] || group.run.status)}</option>`).join("");
  const eventTypes = [...new Set(state.ledger.flatMap(group => group.events.map(event => event.event_type)))].sort();
  runSelect.innerHTML = `<option value="all">全部任务（${state.ledger.length}）</option>${runOptions}`;
  eventSelect.innerHTML = `<option value="all">全部事件类型</option>${eventTypes.map(type => `<option value="${escapeHtml(type)}">${escapeHtml(type)}</option>`).join("")}`;
  runSelect.value = state.ledgerRun;
  eventSelect.value = state.ledgerEvent;
  if (runSelect.value !== state.ledgerRun) state.ledgerRun = "all";
  if (eventSelect.value !== state.ledgerEvent) state.ledgerEvent = "all";
}

function renderLedger() {
  const groups = state.ledger
    .filter(group => state.ledgerRun === "all" || group.run.runId === state.ledgerRun)
    .map(group => ({ ...group, visibleEvents: group.events.filter(event => state.ledgerEvent === "all" || event.event_type === state.ledgerEvent) }))
    .filter(group => group.visibleEvents.length);
  const visibleCount = groups.reduce((sum, group) => sum + group.visibleEvents.length, 0);
  const totalCount = state.ledger.reduce((sum, group) => sum + group.events.length, 0);
  $("#ledgerSummary").textContent = `显示 ${groups.length} 个任务 · ${visibleCount} 条事件 / 共 ${totalCount} 条 Run 事件`;
  $("#ledgerGroups").innerHTML = groups.length ? groups.map(group => {
    const run = group.run;
    const events = group.visibleEvents.slice().reverse().map(event => `<article class="ledger-event"><header><strong>${event.stream === "source" ? "SRC" : "RUN"}#${event.sequence} · ${escapeHtml(event.event_type)}</strong><time>${formatTime(event.occurred_at)}</time></header><details><summary>查看事件载荷</summary><pre>${escapeHtml(JSON.stringify(event.payload, null, 2))}</pre></details></article>`).join("");
    return `<section class="ledger-run-group"><header class="ledger-run-header"><span class="status-light ${escapeHtml(run.status)}"></span><div><strong>${escapeHtml(shortId(run.runId))}</strong><p>${escapeHtml(run.summary || `${run.ruleId} · ${run.runner}`)}</p></div><span class="status-pill">${escapeHtml(statusNames[run.status] || run.status)}</span><span class="event-count">${group.visibleEvents.length} EVENTS</span></header><div class="ledger-timeline">${events}</div></section>`;
  }).join("") : '<div class="empty-state">当前筛选条件下没有事件</div>';
}

function showDrawer(detail) {
  const run = detail.run;
  $("#drawerContent").innerHTML = `<div class="micro-label">RUN INTELLIGENCE</div><h2>${escapeHtml(shortId(run.runId))}</h2><p>${escapeHtml(run.summary || "该执行单元正在等待进一步信号。")}</p><div class="detail-section"><h3>CORE STATE</h3><div class="detail-grid"><div class="detail-kv"><small>STATUS</small><strong>${escapeHtml(statusNames[run.status] || run.status)}</strong></div><div class="detail-kv"><small>RUNNER</small><strong>${escapeHtml(run.runner)}</strong></div><div class="detail-kv"><small>RULE</small><strong>${escapeHtml(run.ruleId)} v${run.ruleVersion}</strong></div><div class="detail-kv"><small>HOPS LEFT</small><strong>${run.remainingHops}</strong></div><div class="detail-kv"><small>ROOT RUN</small><strong>${escapeHtml(shortId(run.rootRunId))}</strong></div><div class="detail-kv"><small>UPDATED</small><strong>${formatTime(run.updatedAt)}</strong></div></div></div><div class="detail-section"><h3>EVENT TRACE</h3><div class="detail-events">${(detail.events || []).slice().reverse().slice(0, 8).map(event => `<div class="detail-event"><strong>#${event.sequence} ${escapeHtml(event.event_type)}</strong><small>${formatTime(event.occurred_at)}</small></div>`).join("")}</div></div>`;
  $("#detailDrawer").classList.add("open"); $("#drawerScrim").classList.add("open"); $("#detailDrawer").setAttribute("aria-hidden", "false");
}

function closeDrawer() { $("#detailDrawer").classList.remove("open"); $("#drawerScrim").classList.remove("open"); $("#detailDrawer").setAttribute("aria-hidden", "true"); }

async function decide(approvalId, decision) {
  try { await api(`/api/v1/approvals/${encodeURIComponent(approvalId)}/decisions`, { method: "POST", body: JSON.stringify({ decision, comment: "Decision from Armor Nexus" }) }); toast(decision === "approved" ? "授权已写入事件账本" : "拒绝决定已记录"); await refresh(); }
  catch (error) { toast(error.message, true); }
}

async function createDemo() {
  const runner = (state.stats.runners || [])[0];
  if (!runner) return toast("没有可用 Runner，请先在配置中注册", true);
  try { const result = await api("/api/v1/demo-events", { method: "POST", body: JSON.stringify({ runner, text: "Run a diagnostic scan and report the current Armor Core status." }) }); toast(`演示任务已创建：${shortId((result.run_ids || [])[0] || "queued")}`); await refresh(); }
  catch (error) { toast(error.message, true); }
}

function toast(message, error = false) { const node = document.createElement("div"); node.className = `toast${error ? " error" : ""}`; node.textContent = message; $("#toastStack").append(node); setTimeout(() => node.remove(), 3800); }

function tickClock() { $("#liveClock").textContent = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(new Date()); }

function bind() {
  $$(".nav-item").forEach(node => node.addEventListener("click", () => setView(node.dataset.view)));
  $$('[data-view-link]').forEach(node => node.addEventListener("click", () => setView(node.dataset.viewLink)));
  $("#drawerClose").addEventListener("click", closeDrawer); $("#drawerScrim").addEventListener("click", closeDrawer);
  $("#demoButton").addEventListener("click", createDemo);
  $("#pauseButton").addEventListener("click", () => { state.paused = !state.paused; $("#pauseButton").textContent = state.paused ? "▶" : "Ⅱ"; $("#pauseButton").title = state.paused ? "恢复实时刷新" : "暂停实时刷新"; toast(state.paused ? "实时刷新已暂停" : "实时刷新已恢复"); if (!state.paused) refresh(); });
  $$("#runFilters button").forEach(button => button.addEventListener("click", () => { state.filter = button.dataset.status; $$("#runFilters button").forEach(node => node.classList.toggle("active", node === button)); renderRuns(); }));
  $("#ledgerRunFilter").addEventListener("change", event => { state.ledgerRun = event.target.value; renderLedger(); });
  $("#ledgerEventFilter").addEventListener("change", event => { state.ledgerEvent = event.target.value; renderLedger(); });
  $("#ledgerReset").addEventListener("click", () => { state.ledgerRun = "all"; state.ledgerEvent = "all"; renderLedgerFilters(); renderLedger(); });
  document.addEventListener("keydown", event => { if (event.key === "Escape") closeDrawer(); });
}

bind(); tickClock(); setInterval(tickClock, 1000); refresh(); setInterval(refresh, 4000);

