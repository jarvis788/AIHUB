/* AIHUB — Minimal 2-Column Multi-Machine AI Overview, Handoff Wall & Token Monitor */

const DEFAULT_HOST_LABELS = {
  WIN: { name: "Windows", icon: "💻", color: "#38bdf8" },
  MAC: { name: "Mac", icon: "🍎", color: "#c084fc" },
  MBA: { name: "MacBook", icon: "💻", color: "#fbbf24" },
  LINUX: { name: "Linux", icon: "🐧", color: "#34d399" },
  SERVER: { name: "Server", icon: "🖥️", color: "#34d399" },
};
const PALETTE = ["#38bdf8", "#c084fc", "#fbbf24", "#34d399", "#fb7185", "#818cf8"];

function hashColor(str) {
  let h = 0;
  for (const ch of String(str || "")) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

const state = {
  ws: null,
  appTitle: "AIHUB",
  homeLink: null,
  hostLabels: { ...DEFAULT_HOST_LABELS },
  settings: {
    routing_mode: "auto",
    max_auto_hops: 0,
    sensitive_keywords: [],
    stuck_alert_minutes: 15,
    token_monitor: {
      enabled: true,
      bark_url: "",
      bark_group: "AIHUB",
      webhook_url: "",
      public_url: "",
      window_minutes: 10,
      agent_effective_10m: 300000,
      agent_total_10m: 15000000,
      unattended_effective_10m: 150000,
      unattended_total_10m: 6000000,
      unattended_idle_minutes: 15,
      unattended_auto_hops: 6,
      global_effective_1h: 1500000,
      global_total_1h: 60000000,
      rate_limit_enabled: true,
      rate_limit_pcts: [80, 90, 95],
      cooldown_minutes: 20,
      retention_days: 7,
      daily_digest_enabled: false,
      daily_digest_hour: 22,
      last_digest_date: "",
      fx_cny: 7.2,
      pricing: {
        antigravity: { uncached_input: 2.0, cached_input: 0.2, output: 12.0 },
        codex: { uncached_input: 2.5, cached_input: 0.25, output: 10.0 },
        claude: { uncached_input: 3.0, cached_input: 0.3, output: 15.0 },
        gemini: { uncached_input: 1.25, cached_input: 0.125, output: 10.0 },
        default: { uncached_input: 2.5, cached_input: 0.25, output: 10.0 },
      },
    },
  },
  hosts: [],
  connectedDaemons: [],
  projects: [],
  agents: [],
  tasks: [],
  locks: [],
  pendingApprovals: [],
  messages: [],
  tokenSummary: null,

  activeView: "board", // board | analytics
  analyticsRange: "1h", // 10m | 1h | 24h | 7d | all
  analyticsCurrency: "cny", // cny | usd
  analyticsGroupTab: "host", // host | tool | project
  analyticsChartMode: "effective", // effective | total
  analyticsHostFilter: "",
  analyticsToolFilter: "",
  analyticsSortKey: "effective_tokens",
  analyticsSortDir: "desc",
  analyticsPkIds: [],
  analyticsData: null,

  groupBy: "host", // host (default!) | project
  filterProjectId: "",
  selectedAgentId: "",
};

const $ = (id) => document.getElementById(id);

function hostInfo(hostId) {
  const hid = String(hostId || "").toUpperCase();
  if (Object.hasOwn(state.hostLabels, hid)) return state.hostLabels[hid];
  if (Object.hasOwn(DEFAULT_HOST_LABELS, hid)) return DEFAULT_HOST_LABELS[hid];
  return { name: hid || "设备", icon: "🖥️", color: hashColor(hid) };
}

function hostName(hostId, withIcon = true) {
  const h = hostInfo(hostId);
  return withIcon ? `${h.icon} ${h.name}` : h.name;
}

function getOrderedHostIds() {
  const set = new Set();
  const preferred = ["WIN", "MAC", "MBA", "LINUX", "SERVER"];
  for (const h of state.hosts) set.add(h.host_id);
  for (const h of state.connectedDaemons) set.add(h);
  for (const a of state.agents) if (a.status !== "offline" && a.host) set.add(a.host);
  if (set.size === 0) return ["WIN", "MAC"];
  return [...set].sort((a, b) => {
    const ia = preferred.indexOf(a);
    const ib = preferred.indexOf(b);
    if (ia !== -1 || ib !== -1) return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    return a.localeCompare(b);
  });
}

const MSG_TYPE_LABEL = {
  TASK: "📋 派单",
  RESULT: "✅ 交稿",
  QUESTION: "❓ 提问",
  CONSULT: "🩺 会诊",
  APPROVAL: "⚠️ 待拍板",
  STATUS: "📢 进展",
  ACK: "👌 已收到",
  CHAT: "💬 传话",
};

const DELIVERY_LABEL = {
  opening_chat: "正在等待 Windows 新聊天登记",
  delivered: "✅ 对面已自动接收",
  read: "✅ 对面已读",
  notified_gui: "🔔 已弹桌面提醒",
  awaiting_approval: "⏸ 等你拍板",
  queued_paused: "⏸ 已暂停自动投递",
  queued_offline: "💤 对面电脑离线，待上线读取",
  stored_no_wake: "📝 已存档",
  rejected: "❌ 已驳回",
  failed: "⚠️ 投递失败",
};

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtTokens(n) {
  const v = Number(n || 0);
  const abs = Math.abs(v);
  if (abs >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (abs >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return String(Math.round(v));
}

function fmtRelative(iso) {
  if (!iso) return "";
  const diff = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}小时前`;
  return `${Math.floor(diff / 86400)}天前`;
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function renderMarkdown(md) {
  let html = esc(md || "");
  html = html.replace(/```([\s\S]*?)```/g, (_, code) => `<pre><code>${code.trim()}</code></pre>`);
  html = html.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+|\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  const lines = html.split("\n");
  const out = [];
  let inList = false;
  for (const line of lines) {
    if (/^\s*[-*]\s+/.test(line)) {
      if (!inList) { out.push("<ul>"); inList = true; }
      out.push(`<li>${line.replace(/^\s*[-*]\s+/, "")}</li>`);
    } else {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(line);
    }
  }
  if (inList) out.push("</ul>");
  return out.join("<br />").replace(/<\/ul><br \/>/g, "</ul>").replace(/<\/pre><br \/>/g, "</pre>");
}

function toast(text, level = "info") {
  const el = document.createElement("div");
  el.className = `toast ${level}`;
  el.textContent = text;
  $("toastStack").appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

// ---------- WebSocket ----------

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/ui`);
  state.ws = ws;

  ws.onopen = () => $("wsStatusDot").classList.add("connected");
  ws.onclose = () => {
    $("wsStatusDot").classList.remove("connected");
    setTimeout(connectWS, 2500);
  };

  ws.onmessage = (ev) => {
    let pkt;
    try { pkt = JSON.parse(ev.data); } catch { return; }
    const { event, data } = pkt;

    if (event === "snapshot") {
      if (data.app_title) state.appTitle = data.app_title;
      state.homeLink = data.home_link || null;
      if (data.host_labels) state.hostLabels = { ...DEFAULT_HOST_LABELS, ...data.host_labels };
      state.settings = data.settings || state.settings;
      state.hosts = data.hosts || [];
      state.connectedDaemons = data.connected_daemons || [];
      state.projects = data.projects || [];
      state.agents = data.agents || [];
      state.tasks = data.tasks || [];
      state.locks = data.locks || [];
      state.pendingApprovals = data.pending_approvals || [];
      state.tokenSummary = data.token_summary || null;
      renderAll();
      loadMessages();
    } else if (event === "state_sync") {
      state.hosts = data.hosts || state.hosts;
      state.agents = data.agents || state.agents;
      state.locks = data.locks || state.locks;
      state.connectedDaemons = data.connected_daemons || state.connectedDaemons;
      if (data.token_summary) state.tokenSummary = data.token_summary;
      renderTopbar();
      renderAgentList();
      renderSelectedBanner();
    } else if (event === "hosts_updated") {
      state.hosts = data;
      renderTopbar();
    } else if (event === "projects_updated") {
      state.projects = data;
      renderFilterChips();
      renderAgentList();
    } else if (event === "agents_updated") {
      state.agents = data;
      renderAgentList();
      renderSelectedBanner();
    } else if (event === "tasks_updated") {
      state.tasks = data;
      renderAgentList();
      renderSelectedBanner();
    } else if (event === "locks_updated") {
      state.locks = data;
      renderTopbar();
    } else if (event === "settings_updated") {
      state.settings = data;
      renderTopbar();
    } else if (event === "approvals_updated") {
      state.pendingApprovals = data;
      renderTopbar();
      renderApprovalStrip();
    } else if (event === "token_alert") {
      toast(`🚨 ${data.title}: ${data.body}`, "warn");
      refreshTokenSummary();
      if (state.activeView === "analytics") refreshAnalytics();
    } else if (event === "message_created") {
      if (!state.messages.some((m) => m.id === data.id)) {
        state.messages.push(data);
        renderMessages(true);
      }
      if (data.approval_status === "pending") {
        toast(`⚠️ 有敏感操作待你拍板：${data.approval_reason}`, "warn");
      }
    } else if (event === "message_updated") {
      const idx = state.messages.findIndex((m) => m.id === data.id);
      if (idx >= 0) {
        state.messages[idx] = data;
        renderMessages(false);
      }
    }
  };
}

async function refreshTokenSummary() {
  try {
    state.tokenSummary = await api("/api/tokens/summary");
    renderTopbar();
  } catch {}
}

function fmtMoney(usd, cny) {
  if (state.analyticsCurrency === "usd") {
    const v = Number(usd || 0);
    return v >= 100 ? `$${v.toFixed(1)}` : `$${v.toFixed(2)}`;
  }
  const v = Number(cny || 0);
  return v >= 100 ? `¥${v.toFixed(1)}` : `¥${v.toFixed(2)}`;
}

function fmtRate(r) {
  const v = Number(r || 0);
  if (v <= 0) return "0/m";
  return `${fmtTokens(Math.round(v))}/m`;
}

function switchMainView(viewName) {
  const target = viewName === "analytics" ? "analytics" : "board";
  state.activeView = target;
  const board = $("boardMain");
  const anView = $("analyticsView");
  if (board) board.classList.toggle("hidden", target !== "board");
  if (anView) anView.classList.toggle("hidden", target !== "analytics");
  document.querySelectorAll(".view-tab[data-view]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === target);
  });
  document.querySelectorAll(".mob-tab").forEach((btn) => {
    if (target === "analytics") {
      btn.classList.toggle("active", btn.dataset.pane === "analytics");
    } else if (btn.dataset.pane === "analytics") {
      btn.classList.remove("active");
    }
  });
  if (target === "analytics") {
    refreshAnalytics();
  }
}

async function refreshAnalytics() {
  const el = $("analyticsView");
  if (!el) return;
  if (!state.analyticsData) renderAnalyticsView();
  try {
    state.analyticsData = await api(`/api/tokens/analytics?range=${encodeURIComponent(state.analyticsRange)}`);
    renderAnalyticsView();
  } catch (err) {
    el.innerHTML = `<div class="an-wrap"><div class="an-card">加载用量分析失败：${esc(err.message)}</div></div>`;
  }
}

function renderTrendSvg(series, mode) {
  if (!series || !series.length) {
    return `<div style="color:var(--text-muted);font-size:13px;padding:30px 0;text-align:center">当前时间段暂无采样趋势数据</div>`;
  }
  const W = 720;
  const H = 205;
  const padL = 52;
  const padR = 14;
  const padT = 14;
  const padB = 30;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const vals = series.map((s) => (mode === "total" ? (s.total_tokens || 0) : (s.effective_tokens || 0)));
  const maxV = Math.max(1, ...vals);
  const n = series.length;
  const step = plotW / Math.max(1, n);
  const barW = Math.max(4, Math.min(28, step * 0.68));
  const labelStride = Math.max(1, Math.ceil(n / 8));

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((frac) => {
    const y = padT + plotH * (1 - frac);
    const tickVal = Math.round(maxV * frac);
    return `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="rgba(148,163,184,0.14)" stroke-dasharray="${frac === 0 ? "" : "3,3"}" />
      <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#64748b" font-size="10.5">${esc(fmtTokens(tickVal))}</text>
    `;
  }).join("");

  const bars = series.map((s, i) => {
    const cx = padL + step * i + step / 2;
    const x = cx - barW / 2;
    const eff = s.effective_tokens || 0;
    const out = s.output_tokens || 0;
    const cached = s.cached_tokens || 0;
    const tot = s.total_tokens || 0;
    let barHtml = "";
    if (mode === "total") {
      const totH = (tot / maxV) * plotH;
      const effH = (eff / maxV) * plotH;
      const cachedH = Math.max(0, totH - effH);
      const yTot = padT + plotH - totH;
      const yEff = padT + plotH - effH;
      if (cachedH > 0.5) {
        barHtml += `<rect x="${x.toFixed(1)}" y="${yTot.toFixed(1)}" width="${barW.toFixed(1)}" height="${cachedH.toFixed(1)}" rx="2" fill="rgba(192,132,252,0.42)" />`;
      }
      if (effH > 0.5) {
        barHtml += `<rect x="${x.toFixed(1)}" y="${yEff.toFixed(1)}" width="${barW.toFixed(1)}" height="${effH.toFixed(1)}" rx="2" fill="#38bdf8" />`;
      }
    } else {
      const effH = (eff / maxV) * plotH;
      const outH = Math.min(effH, (out / maxV) * plotH);
      const inH = Math.max(0, effH - outH);
      const yEff = padT + plotH - effH;
      const yOut = padT + plotH - outH;
      if (inH > 0.5) {
        barHtml += `<rect x="${x.toFixed(1)}" y="${yEff.toFixed(1)}" width="${barW.toFixed(1)}" height="${inH.toFixed(1)}" rx="2" fill="#38bdf8" />`;
      }
      if (outH > 0.5) {
        barHtml += `<rect x="${x.toFixed(1)}" y="${yOut.toFixed(1)}" width="${barW.toFixed(1)}" height="${outH.toFixed(1)}" rx="2" fill="#34d399" />`;
      }
    }
    const tip = `${s.label}\n有效新增: ${fmtTokens(eff)} (输出 ${fmtTokens(out)})\n缓存读取: ${fmtTokens(cached)}\n含缓存总计: ${fmtTokens(tot)}`;
    const xLbl = (i % labelStride === 0 || i === n - 1)
      ? `<text x="${cx.toFixed(1)}" y="${H - 9}" text-anchor="middle" fill="#94a3b8" font-size="10.5">${esc(s.label)}</text>`
      : "";
    return `
      <g>
        <title>${esc(tip)}</title>
        <rect x="${(cx - step / 2).toFixed(1)}" y="${padT}" width="${step.toFixed(1)}" height="${plotH}" fill="transparent" />
        ${barHtml}
        ${xLbl}
      </g>
    `;
  }).join("");

  return `<svg class="an-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${gridLines}${bars}</svg>`;
}

function renderPkSection(allWindows) {
  const winMap = new Map(allWindows.map((w) => [w.agent_id, w]));
  const picked = state.analyticsPkIds.map((id) => winMap.get(id)).filter(Boolean);
  if (picked.length === 0) return "";
  if (picked.length === 1) {
    const w = picked[0];
    return `
      <div class="an-pk-card">
        <div class="an-card-head" style="margin-bottom:0">
          <div class="an-card-title">
            ⚔️ 窗口并排 PK 模式
            <span class="an-card-sub">已选 <strong>#${esc(w.short_code || w.agent_id)} ${esc(w.display_name)}</strong>，在下方表格再勾选 1–3 个窗口即可并排对比</span>
          </div>
          <button class="sm-btn" id="btnPkClear">清空已选</button>
        </div>
      </div>
    `;
  }

  const maxEff = Math.max(1, ...picked.map((w) => w.effective_tokens || 0));
  const maxTot = Math.max(1, ...picked.map((w) => w.total_tokens || 0));
  const maxCost = Math.max(0.0001, ...picked.map((w) => (state.analyticsCurrency === "usd" ? w.est_usd : w.est_cny) || 0));
  const nonZeroEff = picked.filter((w) => (w.effective_tokens || 0) > 0);
  const minEffVal = nonZeroEff.length ? Math.min(...nonZeroEff.map((w) => w.effective_tokens)) : -1;
  const maxEffVal = Math.max(...picked.map((w) => w.effective_tokens || 0));
  const maxCacheVal = Math.max(...picked.map((w) => w.cache_hit_pct || 0));

  const cols = picked.map((w) => {
    const badges = [];
    if (minEffVal > 0 && w.effective_tokens === minEffVal && maxEffVal > minEffVal) {
      badges.push(`<span class="pk-badge best">💚 最省有效 Token</span>`);
    }
    if (maxCacheVal > 0 && w.cache_hit_pct === maxCacheVal) {
      badges.push(`<span class="pk-badge cache">⚡ 缓存命中最高</span>`);
    }
    if (maxEffVal > 0 && w.effective_tokens === maxEffVal && picked.length >= 2) {
      badges.push(`<span class="pk-badge hot">🔥 消耗主力</span>`);
    }
    const costVal = state.analyticsCurrency === "usd" ? w.est_usd : w.est_cny;
    const effPct = Math.round(((w.effective_tokens || 0) / maxEff) * 100);
    const totPct = Math.round(((w.total_tokens || 0) / maxTot) * 100);
    const costPct = Math.round(((costVal || 0) / maxCost) * 100);
    return `
      <div class="an-pk-col">
        <div class="an-pk-name">
          <span title="${esc(w.display_name)}">${w.short_code ? `[#${esc(w.short_code)}] ` : ""}${esc(w.display_name)}</span>
          <button class="modal-close" data-pk-remove="${esc(w.agent_id)}" title="移出对比">✕</button>
        </div>
        <div class="tok-sub">${esc(hostName(w.host, true))} · ${esc(w.tool)}${w.model ? ` · ${esc(w.model)}` : ""}</div>
        <div class="an-pk-badges">${badges.join("") || `<span class="tok-muted">并排对比中</span>`}</div>
        <div class="an-pk-metric">
          <div class="an-pk-mrow"><span>有效新增</span><strong>${fmtTokens(w.effective_tokens)} (${w.share_pct}%)</strong></div>
          <div class="an-bar-track"><div class="an-bar-fill" style="width:${effPct}%"></div></div>
        </div>
        <div class="an-pk-metric">
          <div class="an-pk-mrow"><span>输出量 / 占比</span><strong>${fmtTokens(w.output_tokens)} (${w.output_ratio_pct}%)</strong></div>
        </div>
        <div class="an-pk-metric">
          <div class="an-pk-mrow"><span>缓存命中率</span><strong>${w.cache_hit_pct}% (${fmtTokens(w.cached_tokens)})</strong></div>
          <div class="an-bar-track"><div class="an-bar-fill green" style="width:${Math.min(100, w.cache_hit_pct)}%"></div></div>
        </div>
        <div class="an-pk-metric">
          <div class="an-pk-mrow"><span>含缓存总吞吐</span><strong>${fmtTokens(w.total_tokens)}</strong></div>
          <div class="an-bar-track"><div class="an-bar-fill" style="width:${totPct}%"></div></div>
        </div>
        <div class="an-pk-metric">
          <div class="an-pk-mrow"><span>消耗速率</span><strong>${fmtRate(w.rate_per_min)}</strong></div>
        </div>
        <div class="an-pk-metric">
          <div class="an-pk-mrow"><span>等效 API 参考费用</span><strong>${fmtMoney(w.est_usd, w.est_cny)}</strong></div>
          <div class="an-bar-track"><div class="an-bar-fill amber" style="width:${costPct}%"></div></div>
        </div>
      </div>
    `;
  }).join("");

  return `
    <div class="an-pk-card">
      <div class="an-card-head">
        <div class="an-card-title">
          ⚔️ 窗口并排 PK（${picked.length}/4）
          <span class="an-card-sub">横向对比有效消耗、缓存效率、速率与等效费用</span>
        </div>
        <button class="sm-btn" id="btnPkClear">清空对比</button>
      </div>
      <div class="an-pk-grid">${cols}</div>
    </div>
  `;
}

function renderAnalyticsView() {
  const el = $("analyticsView");
  if (!el) return;
  const d = state.analyticsData;
  if (!d) {
    el.innerHTML = `<div class="an-wrap"><div class="an-card">正在加载用量分析数据…</div></div>`;
    return;
  }

  const g = d.global || {};
  const allWindows = d.windows || [];
  const hostSet = Array.from(new Set(allWindows.map((w) => w.host))).sort();
  const toolSet = Array.from(new Set(allWindows.map((w) => w.tool))).sort();

  const filtered = allWindows.filter((w) => {
    if (state.analyticsHostFilter && w.host !== state.analyticsHostFilter) return false;
    if (state.analyticsToolFilter && w.tool !== state.analyticsToolFilter) return false;
    return true;
  });

  const sortKey = state.analyticsSortKey;
  const dir = state.analyticsSortDir === "asc" ? 1 : -1;
  const sorted = [...filtered].sort((a, b) => {
    const va = a[sortKey];
    const vb = b[sortKey];
    if (typeof va === "string" || typeof vb === "string") {
      return String(va || "").localeCompare(String(vb || "")) * dir;
    }
    return ((Number(va) || 0) - (Number(vb) || 0)) * dir;
  });

  const ranges = [
    ["10m", `近 ${d.window_minutes || 10} 分钟`],
    ["1h", "近 1 小时"],
    ["24h", "近 24 小时"],
    ["7d", "近 7 天"],
    ["all", "会话累计"],
  ];

  const topWin = g.top_window;
  const topLabel = topWin
    ? `${topWin.short_code ? `#${topWin.short_code} ` : ""}${topWin.display_name}`
    : "暂无";
  const topSub = topWin
    ? `${fmtTokens(topWin.effective_tokens)} · 占 ${topWin.share_pct}% · ${hostName(topWin.host, false)}`
    : "等待窗口上报数据";

  const quietHint = d.range !== "all" && (g.effective_tokens || 0) === 0 && d.has_all_time_data
    ? `
      <div class="an-hint-bar">
        <span>💡 当前「${esc(d.range_label)}」内暂无新增增量，但已采集到各窗口历史累计用量。</span>
        <button class="sm-btn accent" id="btnJumpAllTime">切换到「会话累计」查看对比</button>
      </div>
    `
    : "";

  const groupRows = state.analyticsGroupTab === "tool"
    ? (d.by_tool || [])
    : state.analyticsGroupTab === "project"
      ? (d.by_project || [])
      : (d.by_host || []);

  const groupHtml = groupRows.length
    ? groupRows.map((gr) => {
        const label = state.analyticsGroupTab === "host" ? hostName(gr.key, true) : gr.label;
        const barColor = state.analyticsGroupTab === "host" ? hostInfo(gr.key).color : hashColor(gr.key);
        return `
          <div class="an-group-row">
            <div class="an-group-top">
              <div class="an-group-name">
                <span>${esc(label)}</span>
                <span class="tok-muted">${gr.window_count} 窗口 · 缓存 ${gr.cache_hit_pct}%</span>
              </div>
              <div class="an-group-nums">
                <strong>${fmtTokens(gr.effective_tokens)}</strong>
                <span>(${gr.share_pct}%) · ${fmtMoney(gr.est_usd, gr.est_cny)}</span>
              </div>
            </div>
            <div class="an-bar-track">
              <div class="an-bar-fill" style="width:${Math.max(gr.share_pct > 0 ? 3 : 0, gr.share_pct)}%;background:${barColor}"></div>
            </div>
          </div>
        `;
      }).join("")
    : `<div style="color:var(--text-muted);font-size:13px;padding:18px 0">暂无分组数据</div>`;

  const thSort = (key, label, isNum = true) => {
    const active = state.analyticsSortKey === key;
    const arrow = active ? (state.analyticsSortDir === "asc" ? " ▲" : " ▼") : "";
    return `<th class="${isNum ? "num " : ""}sortable${active ? " sorted" : ""}" data-sort="${key}">${label}${arrow}</th>`;
  };

  const pkSet = new Set(state.analyticsPkIds);
  const tableRows = sorted.length
    ? sorted.map((w) => {
        const checked = pkSet.has(w.agent_id);
        const hInfo = hostInfo(w.host);
        const q = w.rate_limit_used_pct;
        const qCls = typeof q === "number" ? (q >= 90 ? "danger" : q >= 80 ? "warn" : "") : "";
        return `
          <tr class="${checked ? "pk-selected" : ""}">
            <td>
              <input type="checkbox" class="an-pk-check" data-pk-id="${esc(w.agent_id)}" ${checked ? "checked" : ""} title="勾选加入并排 PK（最多 4 个）" />
            </td>
            <td>
              <div class="an-win-cell">
                <span class="an-win-title" style="cursor:pointer" data-jump-agent="${esc(w.agent_id)}" title="点击切回协作墙定位此窗口">
                  ${w.short_code ? `<span class="tag tag-code" style="margin-right:5px">#${esc(w.short_code)}</span>` : ""}${esc(w.display_name)}
                </span>
                <span class="an-win-sub">${esc(w.project_name)}${w.model ? ` · ${esc(w.model)}` : ""}</span>
              </div>
            </td>
            <td>
              <span class="tag" style="background:${hInfo.color}22;color:${hInfo.color}">${esc(hostName(w.host, true))}</span>
              <span class="tag tag-tool" style="margin-left:4px">${esc(w.tool)}</span>
            </td>
            <td class="num"><strong>${fmtTokens(w.effective_tokens)}</strong></td>
            <td class="num">${fmtTokens(w.output_tokens)} <span class="tok-muted">(${w.output_ratio_pct}%)</span></td>
            <td class="num">${fmtTokens(w.cached_tokens)} <span class="an-cache-pill">${w.cache_hit_pct}%</span></td>
            <td class="num">${fmtTokens(w.total_tokens)}</td>
            <td class="num">
              <div class="an-share-cell">
                <span><strong>${w.share_pct}%</strong></span>
                <div class="an-share-bar"><div class="an-share-fill" style="width:${Math.min(100, w.share_pct)}%"></div></div>
              </div>
            </td>
            <td class="num">${fmtRate(w.rate_per_min)}</td>
            <td class="num"><strong>${fmtMoney(w.est_usd, w.est_cny)}</strong></td>
            <td class="num">${typeof q === "number" ? `<span class="an-quota-pill ${qCls}">${q.toFixed(0)}%</span>` : `<span class="tok-muted">-</span>`}</td>
          </tr>
        `;
      }).join("")
    : `<tr><td colspan="11" style="text-align:center;color:var(--text-muted);padding:24px">暂无匹配的窗口用量数据（待各机守护进程上报心跳）</td></tr>`;

  const alertsHtml = (d.recent_alerts || []).slice(0, 10).map((al) => `
    <div class="tok-alert-row">
      <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <strong>${esc(al.title)}</strong>
        <span class="tok-muted">${fmtTime(al.created_at)}</span>
      </div>
      <div class="tok-sub">${esc(al.body)}</div>
      <div class="tok-muted">通道：${esc(al.channel || "none")} · ${al.delivery_ok ? "✅ 已推送" : "⚠️ " + esc(al.delivery_detail)}</div>
    </div>
  `).join("") || `<div style="color:var(--text-muted);font-size:13px">最近无异常告警或日报记录 👍</div>`;

  el.innerHTML = `
    <div class="an-wrap">
      <div class="an-toolbar">
        <div class="an-toolbar-group">
          <div class="an-range-pills">
            ${ranges.map(([k, lbl]) => `<button class="an-pill${state.analyticsRange === k ? " active" : ""}" data-an-range="${k}">${esc(lbl)}</button>`).join("")}
          </div>
          <div class="an-range-pills">
            <button class="an-pill${state.analyticsCurrency === "cny" ? " active" : ""}" data-an-cur="cny">¥ 人民币</button>
            <button class="an-pill${state.analyticsCurrency === "usd" ? " active" : ""}" data-an-cur="usd">$ 美元</button>
          </div>
          <select class="an-select" id="anFilterHost" title="按设备筛选">
            <option value="">全部设备</option>
            ${hostSet.map((h) => `<option value="${esc(h)}" ${state.analyticsHostFilter === h ? "selected" : ""}>${esc(hostName(h, false))}</option>`).join("")}
          </select>
          <select class="an-select" id="anFilterTool" title="按 AI 工具筛选">
            <option value="">全部 AI 工具</option>
            ${toolSet.map((t) => `<option value="${esc(t)}" ${state.analyticsToolFilter === t ? "selected" : ""}>${esc(t)}</option>`).join("")}
          </select>
        </div>
        <div class="an-toolbar-group">
          <button class="sm-btn" id="btnAnRefresh">↻ 刷新</button>
          <button class="sm-btn" id="btnAnExportCsv">⬇ 导出 CSV</button>
          <button class="sm-btn" id="btnAnSendDigest" title="立即将近 24 小时用量日报推送到 Bark / Webhook">📨 发今日日报</button>
          <button class="sm-btn" id="btnAnTestBark">🔔 测试推送</button>
          <button class="sm-btn accent" id="btnAnSettings">⚙ 单价 / 日报 / 阈值</button>
        </div>
      </div>

      ${quietHint}

      <div class="an-kpi-grid">
        <div class="an-kpi" style="--kpi-accent:#38bdf8">
          <div class="an-kpi-label"><span>有效新增 Token</span><span>${esc(d.range_label)}</span></div>
          <div class="an-kpi-val">${fmtTokens(g.effective_tokens || 0)}</div>
          <div class="an-kpi-sub">非缓存输入 ${fmtTokens(g.uncached_input_tokens || 0)} · 速率 ${fmtRate(g.rate_per_min)}</div>
        </div>
        <div class="an-kpi" style="--kpi-accent:#34d399">
          <div class="an-kpi-label"><span>模型输出 Token</span><span>Output</span></div>
          <div class="an-kpi-val">${fmtTokens(g.output_tokens || 0)}</div>
          <div class="an-kpi-sub">占有效新增 ${g.effective_tokens ? ((g.output_tokens / g.effective_tokens) * 100).toFixed(1) : "0.0"}%</div>
        </div>
        <div class="an-kpi" style="--kpi-accent:#c084fc">
          <div class="an-kpi-label"><span>平均缓存命中率</span><span>省 Token 利器</span></div>
          <div class="an-kpi-val">${g.cache_hit_pct ?? 0}%</div>
          <div class="an-kpi-sub">缓存读 ${fmtTokens(g.cached_tokens || 0)} / 总吞吐 ${fmtTokens(g.total_tokens || 0)}</div>
        </div>
        <div class="an-kpi" style="--kpi-accent:#f59e0b">
          <div class="an-kpi-label"><span>等效 API 参考费用</span><span>汇率 ${d.fx_cny || 7.2}</span></div>
          <div class="an-kpi-val">${fmtMoney(g.est_usd, g.est_cny)}</div>
          <div class="an-kpi-sub">约 $${Number(g.est_usd || 0).toFixed(2)} / ¥${Number(g.est_cny || 0).toFixed(2)}（单价可自定义）</div>
        </div>
        <div class="an-kpi" style="--kpi-accent:#fb7185">
          <div class="an-kpi-label"><span>消耗 Top 1 窗口</span><span>共 ${g.window_count || 0} 窗口</span></div>
          <div class="an-kpi-val" style="font-size:17px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(topLabel)}">${esc(topLabel)}</div>
          <div class="an-kpi-sub">${esc(topSub)}</div>
        </div>
      </div>

      ${renderPkSection(allWindows)}

      <div class="an-charts-grid">
        <div class="an-card">
          <div class="an-card-head">
            <div class="an-card-title">
              📈 分时段消耗趋势
              <span class="an-card-sub">${d.range === "all" ? "展示近 24 小时每小时增量（悬停柱子看明细）" : `${esc(d.range_label)}（悬停柱子看明细）`}</span>
            </div>
            <div class="an-range-pills">
              <button class="an-pill${state.analyticsChartMode === "effective" ? " active" : ""}" data-chart-mode="effective">有效新增</button>
              <button class="an-pill${state.analyticsChartMode === "total" ? " active" : ""}" data-chart-mode="total">含缓存总吞吐</button>
            </div>
          </div>
          <div class="an-svg-wrap">${renderTrendSvg(d.timeseries || [], state.analyticsChartMode)}</div>
          <div class="an-legend">
            ${state.analyticsChartMode === "total"
              ? `<span><i class="an-legend-dot" style="background:#38bdf8"></i>有效新增</span><span><i class="an-legend-dot" style="background:rgba(192,132,252,0.55)"></i>缓存读取</span>`
              : `<span><i class="an-legend-dot" style="background:#38bdf8"></i>非缓存输入</span><span><i class="an-legend-dot" style="background:#34d399"></i>模型输出</span>`}
            <span class="tok-muted" style="margin-left:auto">采样数据保留 ${d.retention_days || 7} 天</span>
          </div>
        </div>

        <div class="an-card">
          <div class="an-card-head">
            <div class="an-card-title">🧩 分组横向对比</div>
            <div class="an-range-pills">
              <button class="an-pill${state.analyticsGroupTab === "host" ? " active" : ""}" data-group-tab="host">按电脑</button>
              <button class="an-pill${state.analyticsGroupTab === "tool" ? " active" : ""}" data-group-tab="tool">按工具</button>
              <button class="an-pill${state.analyticsGroupTab === "project" ? " active" : ""}" data-group-tab="project">按项目</button>
            </div>
          </div>
          <div class="an-group-list">${groupHtml}</div>
        </div>
      </div>

      <div class="an-card">
        <div class="an-card-head">
          <div class="an-card-title">
            📋 各窗口用量明细对比表
            <span class="an-card-sub">点击表头排序 · 勾选左侧复选框选 2–4 个窗口并排 PK · 点击窗口名跳回协作墙</span>
          </div>
          <div class="tok-muted">共 ${sorted.length} 个窗口 · 每日日报：${d.daily_digest_enabled ? `✅ 已开启（每日 ${String(d.daily_digest_hour ?? 22).padStart(2, "0")}:00）` : "已关闭（设置页可开）"}</div>
        </div>
        <div class="an-table-scroll">
          <table class="an-table">
            <thead>
              <tr>
                <th style="width:34px">PK</th>
                ${thSort("display_name", "窗口", false)}
                ${thSort("host", "设备 / 工具", false)}
                ${thSort("effective_tokens", "有效新增")}
                ${thSort("output_tokens", "输出")}
                ${thSort("cache_hit_pct", "缓存读 & 命中率")}
                ${thSort("total_tokens", "含缓存总吞吐")}
                ${thSort("share_pct", "占全局比例")}
                ${thSort("rate_per_min", "消耗速率")}
                ${thSort("est_usd", "等效参考费用")}
                ${thSort("rate_limit_used_pct", "周期配额")}
              </tr>
            </thead>
            <tbody>${tableRows}</tbody>
          </table>
        </div>
      </div>

      <div class="an-card">
        <div class="an-card-head">
          <div class="an-card-title">🚨 最近异常告警与日报推送记录</div>
        </div>
        ${alertsHtml}
      </div>
    </div>
  `;

  // Bind interactive controls
  el.querySelectorAll("[data-an-range]").forEach((btn) => {
    btn.onclick = () => {
      state.analyticsRange = btn.dataset.anRange;
      refreshAnalytics();
    };
  });
  el.querySelectorAll("[data-an-cur]").forEach((btn) => {
    btn.onclick = () => {
      state.analyticsCurrency = btn.dataset.anCur;
      renderAnalyticsView();
    };
  });
  el.querySelectorAll("[data-chart-mode]").forEach((btn) => {
    btn.onclick = () => {
      state.analyticsChartMode = btn.dataset.chartMode;
      renderAnalyticsView();
    };
  });
  el.querySelectorAll("[data-group-tab]").forEach((btn) => {
    btn.onclick = () => {
      state.analyticsGroupTab = btn.dataset.groupTab;
      renderAnalyticsView();
    };
  });
  el.querySelectorAll("[data-sort]").forEach((th) => {
    th.onclick = () => {
      const k = th.dataset.sort;
      if (state.analyticsSortKey === k) {
        state.analyticsSortDir = state.analyticsSortDir === "desc" ? "asc" : "desc";
      } else {
        state.analyticsSortKey = k;
        state.analyticsSortDir = "desc";
      }
      renderAnalyticsView();
    };
  });
  el.querySelectorAll(".an-pk-check").forEach((chk) => {
    chk.onchange = () => {
      const id = chk.dataset.pkId;
      if (chk.checked) {
        if (state.analyticsPkIds.length >= 4) {
          chk.checked = false;
          toast("最多同时勾选 4 个窗口并排 PK", "warn");
          return;
        }
        if (!state.analyticsPkIds.includes(id)) state.analyticsPkIds.push(id);
      } else {
        state.analyticsPkIds = state.analyticsPkIds.filter((x) => x !== id);
      }
      renderAnalyticsView();
    };
  });
  el.querySelectorAll("[data-pk-remove]").forEach((btn) => {
    btn.onclick = () => {
      state.analyticsPkIds = state.analyticsPkIds.filter((x) => x !== btn.dataset.pkRemove);
      renderAnalyticsView();
    };
  });
  el.querySelectorAll("[data-jump-agent]").forEach((node) => {
    node.onclick = () => {
      state.selectedAgentId = node.dataset.jumpAgent;
      switchMainView("board");
      renderAgentList();
      renderFilterChips();
      renderSelectedBanner();
      renderMessages(true);
    };
  });
  if ($("btnPkClear")) {
    $("btnPkClear").onclick = () => {
      state.analyticsPkIds = [];
      renderAnalyticsView();
    };
  }
  if ($("btnJumpAllTime")) {
    $("btnJumpAllTime").onclick = () => {
      state.analyticsRange = "all";
      refreshAnalytics();
    };
  }
  if ($("anFilterHost")) {
    $("anFilterHost").onchange = (e) => {
      state.analyticsHostFilter = e.target.value;
      renderAnalyticsView();
    };
  }
  if ($("anFilterTool")) {
    $("anFilterTool").onchange = (e) => {
      state.analyticsToolFilter = e.target.value;
      renderAnalyticsView();
    };
  }
  if ($("btnAnRefresh")) $("btnAnRefresh").onclick = refreshAnalytics;
  if ($("btnAnExportCsv")) {
    $("btnAnExportCsv").onclick = () => {
      const url = `/api/tokens/export.csv?range=${encodeURIComponent(state.analyticsRange)}`;
      const a = document.createElement("a");
      a.href = url;
      a.download = `aihub-token-analytics-${state.analyticsRange}.csv`;
      document.body.appendChild(a);
      a.click();
      if (typeof a.remove === "function") a.remove();
    };
  }
  if ($("btnAnSendDigest")) {
    $("btnAnSendDigest").onclick = async () => {
      try {
        const r = await api("/api/tokens/send-digest", { method: "POST", body: JSON.stringify({}) });
        toast(`✅ 今日日报已发送（${r.detail}）`, "ok");
        refreshAnalytics();
      } catch (err) {
        toast(`发送日报失败：${err.message}`, "err");
      }
    };
  }
  if ($("btnAnTestBark")) {
    $("btnAnTestBark").onclick = async () => {
      try {
        const r = await api("/api/tokens/test-alert", { method: "POST", body: JSON.stringify({}) });
        toast(`✅ 测试推送已发送（${r.detail}）`, "ok");
        refreshAnalytics();
      } catch (err) {
        toast(`推送失败：${err.message}`, "err");
      }
    };
  }
  if ($("btnAnSettings")) $("btnAnSettings").onclick = showSettingsModal;
}

async function loadMessages() {
  try {
    const res = await api("/api/messages?limit=150");
    state.messages = res.messages || [];
    renderMessages(true);
  } catch (err) {
    toast(`加载对话记录失败: ${err.message}`, "err");
  }
}

// ---------- Renderers ----------

function renderAll() {
  renderTopbar();
  renderAgentList();
  renderFilterChips();
  renderApprovalStrip();
  renderSelectedBanner();
  renderMessages(false);
}

function renderTopbar() {
  const brandTitle = $("brandTitle");
  if (brandTitle) brandTitle.textContent = state.appTitle || "AIHUB";

  const homeBtn = $("homeLinkBtn");
  if (homeBtn) {
    if (state.homeLink && state.homeLink.url) {
      homeBtn.href = state.homeLink.url;
      homeBtn.textContent = state.homeLink.label || "← 首页";
      homeBtn.title = state.homeLink.title || "返回首页";
      homeBtn.classList.remove("hidden");
    } else {
      homeBtn.classList.add("hidden");
    }
  }

  const hostMap = new Map(state.hosts.map((h) => [h.host_id, h]));
  const orderedHosts = getOrderedHostIds();
  const pills = orderedHosts.map((hid) => {
    const h = hostMap.get(hid) || { host_id: hid, online: false, ue_projects: [], repos: [] };
    const on = h.online || state.connectedDaemons.includes(hid);
    const label = hostName(hid);
    return `
      <div class="host-pill ${on ? "online" : ""}" data-host="${esc(hid)}" title="点击查看电脑与 Git 状态">
        <span class="dot"></span>
        <strong>${esc(label)}</strong>
        <span>${on ? "在线" : "离线"}</span>
      </div>
    `;
  }).join("");
  $("hostPills").innerHTML = pills;
  $("hostPills").querySelectorAll(".host-pill").forEach((el) => {
    el.onclick = () => showHostModal(el.dataset.host);
  });

  $("lockPills").innerHTML = state.locks.map((l) => `
    <div class="lock-pill" title="占用者：${esc(l.owner_label)} · 点击管理">
      🔒 ${esc(l.resource)}
    </div>
  `).join("");
  $("lockPills").querySelectorAll(".lock-pill").forEach((el) => {
    el.onclick = () => showLocksModal();
  });

  // Token summary pill
  const tokBtn = $("tokenPillBtn");
  const tokText = $("tokenPillText");
  if (tokBtn && tokText) {
    const ts = state.tokenSummary;
    if (!ts) {
      tokText.textContent = "Token 监控中";
      tokBtn.classList.remove("token-warn");
    } else if (!ts.enabled) {
      tokText.textContent = "Token 监控已暂停";
      tokBtn.classList.remove("token-warn");
    } else {
      const g = ts.global || {};
      const win = ts.window_minutes || 10;
      tokText.textContent = `${win}m +${fmtTokens(g.delta_effective_10m || 0)} · 1h +${fmtTokens(g.delta_effective_1h || 0)}`;
      tokBtn.classList.toggle("token-warn", (ts.recent_alert_count || 0) > 0);
    }
  }

  const cnt = state.pendingApprovals.length;
  $("approvalCount").textContent = String(cnt);
  $("approvalBannerBtn").classList.toggle("hidden", cnt === 0);
}

function getVisibleAgents() {
  return state.agents.filter((a) => a.status !== "offline");
}

function getHeroTaskTitle(a, taskMap) {
  const boundTask = a.current_task_id ? taskMap.get(a.current_task_id) : null;
  if (boundTask) return boundTask.title;
  if (a.alias && a.alias.trim()) return a.alias.trim();
  if (a.window_label && a.window_label.trim()) return a.window_label.trim();
  return "待命中（暂无进行中的任务）";
}

function renderAgentList() {
  const visible = getVisibleAgents();
  const projMap = new Map(state.projects.map((p) => [p.id, p]));
  const taskMap = new Map(state.tasks.map((t) => [t.id, t]));

  let groups = [];
  if (state.groupBy === "host") {
    const ordered = getOrderedHostIds();
    groups = ordered.map((key) => {
      const info = hostInfo(key);
      return {
        key,
        title: hostName(key),
        color: info.color,
        items: visible.filter((a) => a.host === key),
      };
    });
  } else {
    groups = state.projects
      .map((p) => ({
        key: p.id,
        title: p.name,
        color: p.color || "#38bdf8",
        items: visible.filter((a) => a.project_id === p.id),
      }))
      .filter((g) => g.items.length > 0);
  }

  if (!groups.some((g) => g.items.length > 0)) {
    $("agentList").innerHTML = `<div style="padding:24px;text-align:center;color:var(--text-muted)">当前没有活跃的 AI 任务。</div>`;
    return;
  }

  $("agentList").innerHTML = groups.map((g) => {
    const runningCnt = g.items.filter((x) => x.status === "running").length;
    const cardsHtml = g.items.length
      ? g.items.map((a) => renderTaskCard(a, projMap, taskMap)).join("")
      : `<div style="padding:8px 4px;font-size:12.5px;color:var(--text-muted)">暂无活跃任务</div>`;
    return `
      <div class="group-block">
        <div class="group-heading">
          <div class="group-heading-left">
            <span class="group-dot" style="background:${esc(g.color)}"></span>
            <span>${esc(g.title)}</span>
          </div>
          <span class="group-meta">${runningCnt ? `${runningCnt} 个进行中 · ` : ""}共 ${g.items.length} 个</span>
        </div>
        ${cardsHtml}
      </div>
    `;
  }).join("");

  $("agentList").querySelectorAll(".task-card").forEach((el) => {
    el.onclick = () => {
      const aid = el.dataset.aid;
      state.selectedAgentId = state.selectedAgentId === aid ? "" : aid;
      renderAgentList();
      renderSelectedBanner();
      renderMessages(false);
    };
  });
}

function renderAgentTokenBadge(a) {
  const tu = a.meta?.token_usage;
  const stats = state.tokenSummary?.agents?.[a.id];
  if (!tu && !stats) return "";
  const d10 = stats?.delta_effective_10m || 0;
  const tot = tu?.total_tokens || stats?.latest_total || 0;
  const pct = tu?.rate_limit_used_pct;
  const parts = [];
  if (d10 > 0) parts.push(`+${fmtTokens(d10)}/10m`);
  else if (tot > 0) parts.push(`总 ${fmtTokens(tot)}`);
  if (typeof pct === "number") parts.push(`配额 ${Math.round(pct)}%`);
  if (!parts.length) return "";
  return `<span class="tag tag-tok" title="有效新增 Token / 累计吞吐">${esc(parts.join(" · "))}</span>`;
}

function renderTaskCard(a, projMap, taskMap) {
  const isSel = a.id === state.selectedAgentId;
  const proj = projMap.get(a.project_id);
  const projName = proj && proj.id !== "general" ? proj.name : "";
  const heroTitle = getHeroTaskTitle(a, taskMap);
  const isIdlePlaceholder = heroTitle.includes("待命中") || heroTitle.includes("桌面窗口");
  const st = a.status === "needs_human" ? "needs_human" : (a.status === "running" ? "running" : "idle");
  const stText = st === "needs_human" ? "等你拍板" : (st === "running" ? "进行中" : "待命");
  let sub = (a.summary || "").trim();
  if (!sub || sub === heroTitle || sub.includes(heroTitle.slice(0, 14))) {
    sub = a.workdir ? a.workdir.replace(/^C:\\Users\\[^\\]+/i, "~").replace(/^\/Users\/[^/]+/, "~") : "";
  }
  const timeText = fmtRelative(a.meta?.updated_iso || a.last_activity_at || a.last_seen);
  const hColor = hostInfo(a.host).color;

  return `
    <article class="task-card ${isSel ? "selected" : ""} ${st === "running" ? "is-running" : ""} ${st === "needs_human" ? "needs-human" : ""}" data-aid="${esc(a.id)}">
      <div class="card-top">
        <div class="card-tags">
          <span class="tag tag-host" style="background:${esc(hColor)}22;color:${esc(hColor)}">${esc(hostName(a.host, false))}</span>
          <span class="tag tag-tool">${esc(a.tool)}</span>
          ${projName ? `<span class="tag tag-proj">${esc(projName)}</span>` : ""}
          ${renderAgentTokenBadge(a)}
        </div>
        <div class="card-status ${st}">
          <span class="sdot ${st}"></span>
          <span>${stText}</span>
        </div>
      </div>

      <div class="card-task-title ${isIdlePlaceholder ? "muted-idle" : ""}">${esc(heroTitle)}</div>

      <div class="card-bottom">
        <span class="card-summary" title="${esc(sub)}">${esc(sub || "在 AI 软件里直接对话即可")}</span>
        <span class="card-meta-right">
          ${a.unread_count ? `<span class="unread-badge">${a.unread_count}条新消息</span>` : ""}
          <span>#${esc(a.short_code)}</span>
          ${timeText ? `<span>· ${esc(timeText)}</span>` : ""}
        </span>
      </div>
    </article>
  `;
}

function renderFilterChips() {
  const chips = [
    { id: "", name: "全部传话" },
    ...state.projects.filter((p) => p.id !== "general").map((p) => ({ id: p.id, name: p.name })),
  ];
  $("filterChips").innerHTML = chips.map((c) => `
    <button class="chip ${state.filterProjectId === c.id && !state.selectedAgentId ? "active" : ""}" data-pid="${esc(c.id)}">
      ${esc(c.name)}
    </button>
  `).join("");
  $("filterChips").querySelectorAll(".chip").forEach((b) => {
    b.onclick = () => {
      state.selectedAgentId = "";
      state.filterProjectId = b.dataset.pid;
      renderAgentList();
      renderFilterChips();
      renderSelectedBanner();
      renderMessages(false);
    };
  });
}

function renderApprovalStrip() {
  const items = state.pendingApprovals;
  const strip = $("approvalStrip");
  if (!items.length) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  strip.classList.remove("hidden");
  strip.innerHTML = items.map((m) => `
    <div class="approval-row">
      <div><strong>⚠️ 待你拍板</strong>：${esc(m.from_label)} → ${esc(m.to_label)} · ${esc(m.approval_reason)}</div>
      <div style="display:flex;gap:8px;flex-shrink:0">
        <button class="sm-btn success" data-approve="${esc(m.id)}">✅ 批准放行</button>
        <button class="sm-btn danger" data-reject="${esc(m.id)}">❌ 驳回</button>
      </div>
    </div>
  `).join("");
  strip.querySelectorAll("[data-approve]").forEach((b) => (b.onclick = () => handleApprove(b.dataset.approve)));
  strip.querySelectorAll("[data-reject]").forEach((b) => (b.onclick = () => handleReject(b.dataset.reject)));
}

function renderSelectedBanner() {
  const banner = $("selectedBanner");
  const clearBtn = $("btnClearSelect");
  const exportBtn = $("btnExportMd");
  const ag = state.agents.find((a) => a.id === state.selectedAgentId);
  if (!ag) {
    banner.classList.add("hidden");
    clearBtn.classList.add("hidden");
    exportBtn.classList.add("hidden");
    return;
  }
  const taskMap = new Map(state.tasks.map((t) => [t.id, t]));
  const hero = getHeroTaskTitle(ag, taskMap);
  const boundTask = ag.current_task_id ? taskMap.get(ag.current_task_id) : null;

  clearBtn.classList.remove("hidden");
  exportBtn.classList.toggle("hidden", !boundTask);
  if (boundTask) {
    exportBtn.onclick = () => window.open(`/api/tasks/${encodeURIComponent(boundTask.id)}/export`, "_blank");
  }

  const tu = ag.meta?.token_usage;
  const st = state.tokenSummary?.agents?.[ag.id];
  const tokLine = tu
    ? ` · Token：有效新增 ${fmtTokens(tu.effective_tokens)}（输出 ${fmtTokens(tu.output_tokens)} / 含缓存 ${fmtTokens(tu.total_tokens)}）` +
      (st?.delta_effective_10m ? ` · 近10m +${fmtTokens(st.delta_effective_10m)}` : "")
    : "";

  banner.classList.remove("hidden");
  banner.innerHTML = `
    <div>
      <div class="sel-title">${esc(hero)}</div>
      <div class="sel-sub">
        ${esc(hostName(ag.host))} · ${esc(ag.tool)} · 短号 <strong>#${esc(ag.short_code)}</strong>
        ${ag.workdir ? ` · 目录 ${esc(ag.workdir)}` : ""}${esc(tokLine)}
      </div>
    </div>
    <div style="display:flex;gap:8px">
      <button class="sm-btn" id="btnRenameAgent">✏️ 改任务显示名</button>
    </div>
  `;
  $("btnRenameAgent").onclick = async () => {
    const next = prompt("给这张卡片起个更醒目的中文任务名（留空恢复自动识别）：", ag.alias || hero);
    if (next === null) return;
    await api(`/api/agents/${encodeURIComponent(ag.id)}`, {
      method: "PATCH",
      body: JSON.stringify({ alias: next.trim() }),
    });
    toast("任务名称已更新", "ok");
  };
}

function renderMessages(scrollBottom) {
  const feed = $("messageFeed");
  const taskMap = new Map(state.tasks.map((t) => [t.id, t]));

  let list = state.messages;
  if (state.selectedAgentId) {
    list = list.filter(
      (m) => m.from_agent_id === state.selectedAgentId || m.to_agent_id === state.selectedAgentId
    );
  } else if (state.filterProjectId) {
    list = list.filter((m) => m.project_id === state.filterProjectId);
  }

  if (!list.length) {
    feed.innerHTML = `
      <div class="empty-wall">
        <h3>AI 之间还没有传话记录</h3>
        <p>已接入设备的 <strong>Antigravity</strong> 与 <strong>Codex</strong> 已通过 <strong>AIHUB MCP</strong> 互联，跨机交接、审核和传图会自动在这里实时展示。</p>
        <div class="empty-tip-box">
          日常 AI 互聊默认直接放行、不限轮数；如出现异常 Token 消耗会自动推送提醒；涉及 <code>git push</code>、花钱或改路由等敏感操作时会弹出拍板按钮。
        </div>
      </div>
    `;
    return;
  }

  feed.innerHTML = list.map((m) => {
    const isPending = m.approval_status === "pending";
    const typeLabel = MSG_TYPE_LABEL[m.msg_type] || MSG_TYPE_LABEL.CHAT;
    const task = m.task_id ? taskMap.get(m.task_id) : null;
    const attHtml = (m.attachments || []).length
      ? `<div class="msg-attachments">${m.attachments.map((att) =>
          att.is_image
            ? `<img class="att-thumb" src="${esc(att.url)}" alt="${esc(att.name)}" data-full="${esc(att.url)}" data-cap="${esc(att.name)}" />`
            : `<a class="att-file" href="${esc(att.url)}" target="_blank">📎 ${esc(att.name)}</a>`
        ).join("")}</div>`
      : "";

    const dlvText = (m.deliveries || [])
      .map((d) => (["opening_chat", "failed"].includes(d.state) && d.detail)
        ? d.detail : d.state === "delivered" && m.thread_id.startsWith("chat_")
          ? "新聊天已登记，首信已入箱" : DELIVERY_LABEL[d.state] || d.state)
      .join(" · ");

    const approvalBar = isPending
      ? `
        <div class="msg-approval-bar">
          <span>🛡️ ${esc(m.approval_reason)}</span>
          <div style="display:flex;gap:8px">
            <button class="sm-btn success" data-approve="${esc(m.id)}">✅ 批准放行</button>
            <button class="sm-btn danger" data-reject="${esc(m.id)}">❌ 驳回</button>
          </div>
        </div>
      `
      : "";

    return `
      <article class="msg-card ${isPending ? "pending-approval" : ""}">
        <div class="msg-head">
          <div class="msg-route">
            <span class="msg-sender">${esc(m.from_label)}</span>
            <span class="msg-arrow">→</span>
            <span class="msg-target">${esc(m.to_label)}</span>
            <span class="msg-type type-${esc(m.msg_type)}">${typeLabel}</span>
          </div>
          <span class="msg-time">${fmtTime(m.created_at)}</span>
        </div>
        ${task ? `<div class="msg-task-pill">📋 任务：${esc(task.title)}</div>` : ""}
        <div class="msg-body">${renderMarkdown(m.body_md)}</div>
        ${attHtml}
        ${approvalBar}
        ${dlvText ? `<div class="msg-foot"><span>${esc(dlvText)}</span></div>` : ""}
      </article>
    `;
  }).join("");

  feed.querySelectorAll(".att-thumb").forEach((img) => {
    img.onclick = () => {
      $("lightboxImg").src = img.dataset.full;
      $("lightboxCaption").textContent = img.dataset.cap || "";
      $("lightbox").classList.remove("hidden");
    };
  });
  feed.querySelectorAll("[data-approve]").forEach((b) => (b.onclick = () => handleApprove(b.dataset.approve)));
  feed.querySelectorAll("[data-reject]").forEach((b) => (b.onclick = () => handleReject(b.dataset.reject)));

  if (scrollBottom) feed.scrollTop = feed.scrollHeight;
}

// ---------- Actions & Modals ----------

async function handleApprove(messageId) {
  await api(`/api/messages/${encodeURIComponent(messageId)}/approve`, { method: "POST", body: JSON.stringify({}) });
  toast("✅ 已批准放行", "ok");
}

async function handleReject(messageId) {
  const reason = prompt("驳回原因（可选）：", "");
  if (reason === null) return;
  await api(`/api/messages/${encodeURIComponent(messageId)}/reject`, { method: "POST", body: JSON.stringify({ reason }) });
  toast("已驳回", "warn");
}

function openModal(title, html) {
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = html;
  $("modalBackdrop").classList.remove("hidden");
}
function closeModal() { $("modalBackdrop").classList.add("hidden"); }

function showNewChat() {
  const host = state.hosts.find(h => h.host_id === "WIN");
  const ready = host?.online && host.metrics?.new_chat && state.connectedDaemons.includes("WIN");
  const projects = state.projects.filter(p => p.win_path);
  const current = state.filterProjectId || state.agents.find(a => a.id === state.selectedAgentId)?.project_id;
  const choices = projects.map(p =>
    '<option value="' + esc(p.id) + '"' + (current === p.id ? ' selected' : '') + '>' +
    esc(p.name) + ' · ' + esc(p.win_path) + '</option>').join("");
  const hint = !ready ? "Windows 离线或当前版本无法新建 Anti 聊天。" :
    !choices ? "没有配置 Windows 项目目录。" :
    "新会话登记后才投递。若 Anti 停在草稿页，请核对项目后发送预填的收信提示。";
  openModal("新聊天 · Windows 上的 Anti",
    '<form id="chatForm">' +
    '<div class="form-group"><label for="chatProject">项目</label><select class="form-input" id="chatProject" required>' + choices + '</select></div>' +
    '<div class="form-group"><label for="chatTitle">任务名</label><input class="form-input" id="chatTitle" maxlength="60" required placeholder="例如，评审页面布局"></div>' +
    '<div class="form-group"><label for="chatBody">第一条消息</label><textarea class="form-input" id="chatBody" rows="5" required></textarea></div>' +
    '<div class="form-group"><label for="chatFiles">附图或文件（可选）</label><input id="chatFiles" type="file" multiple></div>' +
    '<p class="chat-hint" id="chatHint" role="status">' + hint + '</p>' +
    '<button class="sm-btn accent" id="chatSend" type="submit">新建并发送</button></form>');
  const form = $("chatForm"), button = $("chatSend"), feedback = $("chatHint");
  button.disabled = !ready || !choices;
  form.onsubmit = async e => {
    e.preventDefault();
    if (button.disabled) return;
    const title = $("chatTitle").value.trim(), body_md = $("chatBody").value.trim();
    const project_id = $("chatProject").value;
    if (!title || !body_md) { feedback.textContent = "请填写任务名和首条消息。"; return; }
    button.disabled = true;
    try {
      const attachments = [];
      for (const file of Array.from($("chatFiles").files)) {
        feedback.textContent = "正在上传 " + file.name;
        const attachment = await api("/api/uploads", {
          method: "POST", body: file,
          headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) },
        });
        attachments.push(attachment);
      }
      if (!form.isConnected || $("modalBackdrop").classList.contains("hidden")) return;
      feedback.textContent = "正在请求新会话…";
      const msg = await api("/api/new-chat", {
        method: "POST", body: JSON.stringify({ title, project_id, body_md, attachments }),
      });
      const delivery = msg.deliveries[0];
      if (delivery.state === "failed") throw new Error(delivery.detail);
      if (form.isConnected && !$("modalBackdrop").classList.contains("hidden")) {
        closeModal();
        state.selectedAgentId = "";
        state.filterProjectId = project_id;
        renderAll();
        document.querySelector('.mob-tab[data-pane="right"]').click();
      }
      toast(delivery.detail || "已登记请求，正在等待新聊天。");
    } catch (err) {
      feedback.textContent = err.message;
      button.disabled = false;
    }
  };
}

function showHostModal(hostId) {
  const h = state.hosts.find((x) => x.host_id === hostId) || { host_id: hostId, online: false, repos: [], ue_projects: [] };
  const repos = (h.repos || []).map((r) => `
    <div style="padding:5px 0;border-bottom:1px solid var(--border);font-size:13px">
      <strong>${esc(r.name)}</strong> · 分支 <code>${esc(r.branch)}</code> · 未提交 ${r.dirty ?? 0} · 未push ${r.ahead ?? 0}
    </div>
  `).join("") || `<div style="color:var(--text-muted);font-size:13px">无</div>`;
  const ues = (h.ue_projects || []).map((u) => `
    <div style="font-size:13px">🎮 ${esc(u.project_dir || u.uproject)}</div>
  `).join("") || `<div style="color:var(--text-muted);font-size:13px">当前未打开占用工程</div>`;
  openModal(hostName(hostId) + " 状态", `
    <div class="info-box"><h4>连接</h4><div style="font-size:13px">${h.online ? "🟢 在线" : "⚫ 离线"} · ${esc(h.ip || "--")} · 更新于 ${fmtRelative(h.last_seen)}</div></div>
    <div class="info-box"><h4>互斥占用进程</h4>${ues}</div>
    <div class="info-box"><h4>项目仓库</h4>${repos}</div>
  `);
}

function showLocksModal() {
  const html = state.locks.length
    ? state.locks.map((l) => `
      <div class="info-box" style="display:flex;justify-content:space-between;align-items:center;gap:10px">
        <div>
          <strong>🔒 ${esc(l.resource)}</strong>
          <div style="font-size:12.5px;color:var(--text-sub)">${esc(l.owner_label)}</div>
        </div>
        <button class="sm-btn danger" data-unlock="${esc(l.resource)}">强制解锁</button>
      </div>
    `).join("")
    : `<div style="color:var(--text-muted)">当前无资源锁</div>`;
  openModal("🔒 全局互斥锁", html);
  $("modalBody").querySelectorAll("[data-unlock]").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/locks?resource=${encodeURIComponent(b.dataset.unlock)}`, { method: "DELETE" });
      closeModal();
      toast("已解锁", "ok");
    };
  });
}

async function showTokenModal() {
  switchMainView("analytics");
}

function showSettingsModal() {
  const s = state.settings;
  const tm = s.token_monitor || {};
  const pricing = tm.pricing || {
    antigravity: { uncached_input: 2.0, cached_input: 0.2, output: 12.0 },
    codex: { uncached_input: 2.5, cached_input: 0.25, output: 10.0 },
    claude: { uncached_input: 3.0, cached_input: 0.3, output: 15.0 },
    gemini: { uncached_input: 1.25, cached_input: 0.125, output: 10.0 },
    default: { uncached_input: 2.5, cached_input: 0.25, output: 10.0 },
  };
  const priceKeys = ["antigravity", "codex", "claude", "gemini", "default"];
  const pricingRowsHtml = priceKeys.map((k) => {
    const p = pricing[k] || { uncached_input: 2.5, cached_input: 0.25, output: 10.0 };
    return `
      <div style="font-weight:600;color:var(--text-main)">${esc(k)}</div>
      <input class="form-input" type="number" step="0.01" min="0" id="pr_${k}_in" value="${p.uncached_input ?? 2.5}" />
      <input class="form-input" type="number" step="0.01" min="0" id="pr_${k}_cache" value="${p.cached_input ?? 0.25}" />
      <input class="form-input" type="number" step="0.01" min="0" id="pr_${k}_out" value="${p.output ?? 10.0}" />
    `;
  }).join("");
  const hourOpts = Array.from({ length: 24 }, (_, h) => {
    const sel = Number(tm.daily_digest_hour ?? 22) === h ? "selected" : "";
    return `<option value="${h}" ${sel}>每日 ${String(h).padStart(2, "0")}:00</option>`;
  }).join("");

  openModal("⚙ 护栏、Token 监控、单价与日报设置", `
    <div class="info-box">
      <h4>通信护栏</h4>
      <div class="form-group">
        <label>AI 间消息放行模式</label>
        <select class="form-input" id="setRoute">
          <option value="auto" ${s.routing_mode === "auto" ? "selected" : ""}>自动直通（默认不限轮数，仅命中敏感词拦截）</option>
          <option value="review" ${s.routing_mode === "review" ? "selected" : ""}>每条都等我点确认再放行</option>
          <option value="paused" ${s.routing_mode === "paused" ? "selected" : ""}>暂停自动唤醒</option>
        </select>
      </div>
      <div class="form-group">
        <label>同线程自动互聊轮数上限（0 = 不限制，直接放行）</label>
        <input class="form-input" type="number" id="setHops" min="0" max="99" value="${s.max_auto_hops ?? 0}" />
      </div>
      <div class="form-group">
        <label>敏感操作拦截词（每行一个）</label>
        <textarea class="form-input" id="setKws" rows="4">${esc((s.sensitive_keywords || []).join("\n"))}</textarea>
      </div>
    </div>

    <div class="info-box">
      <h4>📊 Token 异常监控与每日日报（只 Bark / Webhook 告警，不拦截）</h4>
      <div class="form-row-2">
        <div class="form-group">
          <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
            <input type="checkbox" id="tmEnabled" ${tm.enabled !== false ? "checked" : ""} />
            <span>启用实时 Token 异常监控</span>
          </label>
        </div>
        <div class="form-group">
          <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
            <input type="checkbox" id="tmDigestEnabled" ${tm.daily_digest_enabled ? "checked" : ""} />
            <span>启用每日自动 Bark 用量日报</span>
          </label>
        </div>
      </div>
      <div class="form-group">
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
          <input type="checkbox" id="tmRateLimitEnabled" ${tm.rate_limit_enabled !== false ? "checked" : ""} />
          <span>启用周期配额百分比提醒（如 Codex 80%/90%/95%）</span>
        </label>
      </div>
      <div class="form-row-2">
        <div class="form-group">
          <label>每日日报发送时间（服务端本地时间）</label>
          <select class="form-input" id="tmDigestHour">${hourOpts}</select>
        </div>
        <div class="form-group">
          <label>采样数据保留天数（1–30 天）</label>
          <input class="form-input" type="number" id="tmRetention" min="1" max="30" value="${tm.retention_days ?? 7}" />
        </div>
      </div>
      <div class="form-group">
        <label>Bark 推送基址（例如 https://api.day.app/你的Key）</label>
        <input class="form-input" id="tmBarkUrl" placeholder="https://api.day.app/YOUR_KEY" value="${esc(tm.bark_url || "")}" />
      </div>
      <div class="form-row-2">
        <div class="form-group">
          <label>Bark 分组</label>
          <input class="form-input" id="tmBarkGroup" value="${esc(tm.bark_group || "AIHUB")}" />
        </div>
        <div class="form-group">
          <label>告警冷却（分钟）</label>
          <input class="form-input" type="number" id="tmCooldown" min="1" max="1440" value="${tm.cooldown_minutes ?? 20}" />
        </div>
      </div>
      <div class="form-group">
        <label>通用 Webhook URL（可选，JSON POST，适配飞书/Discord/Slack/ntfy）</label>
        <input class="form-input" id="tmWebhookUrl" placeholder="https://..." value="${esc(tm.webhook_url || "")}" />
      </div>
      <div class="form-row-2">
        <div class="form-group">
          <label>单窗口 10m 有效新增阈值</label>
          <input class="form-input" type="number" id="tmAgentEff" value="${tm.agent_effective_10m ?? 300000}" />
        </div>
        <div class="form-group">
          <label>单窗口 10m 含缓存总吞吐阈值</label>
          <input class="form-input" type="number" id="tmAgentTot" value="${tm.agent_total_10m ?? 15000000}" />
        </div>
      </div>
      <div class="form-row-2">
        <div class="form-group">
          <label>无人值守 10m 有效新增阈值</label>
          <input class="form-input" type="number" id="tmUnattEff" value="${tm.unattended_effective_10m ?? 150000}" />
        </div>
        <div class="form-group">
          <label>全设备 1h 有效新增阈值</label>
          <input class="form-input" type="number" id="tmGlobEff" value="${tm.global_effective_1h ?? 1500000}" />
        </div>
      </div>
    </div>

    <div class="info-box">
      <h4>💰 等效 API 参考单价（美元 / 百万 Token，仅用于估算价值）</h4>
      <div class="form-group" style="max-width:220px">
        <label>美元兑人民币汇率（USD → CNY）</label>
        <input class="form-input" type="number" step="0.01" min="0.1" id="tmFxCny" value="${tm.fx_cny ?? 7.2}" />
      </div>
      <div class="pricing-grid">
        <div class="pricing-grid-head">工具 / 模型</div>
        <div class="pricing-grid-head">非缓存输入 ($)</div>
        <div class="pricing-grid-head">缓存读取 ($)</div>
        <div class="pricing-grid-head">模型输出 ($)</div>
        ${pricingRowsHtml}
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
        <button class="sm-btn accent" id="btnSaveSet">保存全部设置</button>
        <button class="sm-btn" id="btnTestAlertSet">🔔 保存并测试推送</button>
        <button class="sm-btn" id="btnDigestNowSet">📨 保存并立即发日报</button>
      </div>
    </div>

    <div class="info-box">
      <h4>📁 新增项目（跨机自动归类）</h4>
      <div class="form-row-2">
        <div class="form-group">
          <label>项目名称</label>
          <input class="form-input" id="newProjName" placeholder="例如 MyApp" />
        </div>
        <div class="form-group">
          <label>项目 ID（英文短号）</label>
          <input class="form-input" id="newProjId" placeholder="例如 my-app" />
        </div>
      </div>
      <div class="form-row-2">
        <div class="form-group">
          <label>Windows 目录（可选）</label>
          <input class="form-input" id="newProjWin" placeholder="C:\\Projects\\my-app" />
        </div>
        <div class="form-group">
          <label>Mac/Linux 目录（可选）</label>
          <input class="form-input" id="newProjMac" placeholder="~/projects/my-app" />
        </div>
      </div>
      <button class="sm-btn" id="btnAddProj">＋ 添加项目</button>
    </div>

    <div class="info-box">
      <h4>统一 MCP 地址</h4>
      <code style="color:var(--win)">${esc(location.origin)}/ai/mcp</code>
    </div>
  `);

  async function saveAllSettings() {
    const newPricing = {};
    for (const k of priceKeys) {
      newPricing[k] = {
        uncached_input: Number($(`pr_${k}_in`).value) || 0,
        cached_input: Number($(`pr_${k}_cache`).value) || 0,
        output: Number($(`pr_${k}_out`).value) || 0,
      };
    }
    await api("/api/settings", {
      method: "PATCH",
      body: JSON.stringify({
        routing_mode: $("setRoute").value,
        max_auto_hops: Number($("setHops").value),
        sensitive_keywords: $("setKws").value.split("\n").map((x) => x.trim()).filter(Boolean),
        token_monitor: {
          enabled: $("tmEnabled").checked,
          rate_limit_enabled: $("tmRateLimitEnabled").checked,
          daily_digest_enabled: $("tmDigestEnabled").checked,
          daily_digest_hour: Number($("tmDigestHour").value) || 0,
          retention_days: Number($("tmRetention").value) || 7,
          bark_url: $("tmBarkUrl").value.trim(),
          bark_group: $("tmBarkGroup").value.trim() || "AIHUB",
          webhook_url: $("tmWebhookUrl").value.trim(),
          cooldown_minutes: Number($("tmCooldown").value) || 20,
          agent_effective_10m: Number($("tmAgentEff").value) || 300000,
          agent_total_10m: Number($("tmAgentTot").value) || 15000000,
          unattended_effective_10m: Number($("tmUnattEff").value) || 150000,
          global_effective_1h: Number($("tmGlobEff").value) || 1500000,
          fx_cny: Number($("tmFxCny").value) || 7.2,
          pricing: newPricing,
        },
      }),
    });
  }

  $("btnSaveSet").onclick = async () => {
    await saveAllSettings();
    closeModal();
    toast("设置已保存", "ok");
    if (state.activeView === "analytics") refreshAnalytics();
  };
  $("btnTestAlertSet").onclick = async () => {
    try {
      await saveAllSettings();
      const r = await api("/api/tokens/test-alert", { method: "POST", body: JSON.stringify({}) });
      toast(`✅ 测试推送已发送（${r.detail}）`, "ok");
    } catch (err) {
      toast(`推送失败：${err.message}`, "err");
    }
  };
  $("btnDigestNowSet").onclick = async () => {
    try {
      await saveAllSettings();
      const r = await api("/api/tokens/send-digest", { method: "POST", body: JSON.stringify({}) });
      toast(`✅ 今日日报已发送（${r.detail}）`, "ok");
      if (state.activeView === "analytics") refreshAnalytics();
    } catch (err) {
      toast(`发送日报失败：${err.message}`, "err");
    }
  };
  $("btnAddProj").onclick = async () => {
    const name = $("newProjName").value.trim();
    const id = $("newProjId").value.trim();
    if (!name) { toast("请填写项目名称", "warn"); return; }
    try {
      await api("/api/projects", {
        method: "POST",
        body: JSON.stringify({
          id: id || undefined,
          name,
          win_path: $("newProjWin").value.trim(),
          mac_path: $("newProjMac").value.trim(),
        }),
      });
      toast(`✅ 已添加项目：${name}`, "ok");
      $("newProjName").value = "";
      $("newProjId").value = "";
      $("newProjWin").value = "";
      $("newProjMac").value = "";
    } catch (err) {
      toast(`添加失败：${err.message}`, "err");
    }
  };
}

// ---------- Events ----------

$("modalClose").onclick = closeModal;
$("modalBackdrop").onclick = (e) => { if (e.target === $("modalBackdrop")) closeModal(); };
$("lightbox").onclick = () => $("lightbox").classList.add("hidden");
$("btnSettings").onclick = showSettingsModal;
if ($("tokenPillBtn")) $("tokenPillBtn").onclick = showTokenModal;
$("btnNewChat").onclick = showNewChat;
$("btnClearSelect").onclick = () => {
  state.selectedAgentId = "";
  renderAgentList();
  renderFilterChips();
  renderSelectedBanner();
  renderMessages(false);
};
$("approvalBannerBtn").onclick = () => {
  state.selectedAgentId = "";
  state.filterProjectId = "";
  renderAgentList();
  renderFilterChips();
  renderSelectedBanner();
  renderMessages(false);
};

document.querySelectorAll(".seg-btn[data-group]").forEach((btn) => {
  btn.onclick = () => {
    state.groupBy = btn.dataset.group;
    document.querySelectorAll(".seg-btn[data-group]").forEach((x) => x.classList.toggle("active", x === btn));
    renderAgentList();
  };
});

document.querySelectorAll(".view-tab[data-view]").forEach((btn) => {
  btn.onclick = () => switchMainView(btn.dataset.view);
});

document.querySelectorAll(".mob-tab").forEach((btn) => {
  btn.onclick = () => {
    if (btn.dataset.pane === "analytics") {
      switchMainView("analytics");
      return;
    }
    switchMainView("board");
    document.querySelectorAll(".mob-tab").forEach((x) => x.classList.toggle("active", x === btn));
    $("paneLeft").classList.toggle("active", btn.dataset.pane === "left");
    $("paneRight").classList.toggle("active", btn.dataset.pane === "right");
  };
});

function scheduleAnalyticsRefresh() {
  setTimeout(() => {
    if (state.activeView === "analytics") refreshAnalytics();
    scheduleAnalyticsRefresh();
  }, 30000);
}

connectWS();
scheduleAnalyticsRefresh();
