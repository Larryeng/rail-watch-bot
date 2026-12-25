/* SharkYY Rail Watch — Liquid Glass Frontend Controller */

const STATUS_ZH = {
  AVAILABLE: "尚有座位",
  LIMITED: "座位有限",
  FULL: "已售完",
  UNKNOWN: "官網確認",
  active: "監控中",
  paused: "已暫停",
  expired: "已過期",
};

const newForm = () => ({
  rail: "THSR",
  cabin: 1,
  mix: { adult: 1, child: 0, elder: 0, disabled: 0 },
  // 高鐵與台鐵各記一組起訖站，切換時不會洗掉已選的站
  stations: { THSR: { origin: "", dest: "" }, TRA: { origin: "", dest: "" } },
});

const state = {
  activeTab: "overview",
  catalog: null,
  data: null,
  dataAt: 0,
  authRequired: false,
  watchFilter: { rail: "", status: "", discord_id: "" },
  fare: newForm(),
  mw: newForm(),
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function showToast(msg, isError = false) {
  const el = $("toast");
  el.textContent = msg;
  el.style.borderColor = isError ? "rgba(251,113,133,0.45)" : "rgba(255,255,255,0.28)";
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(url, options = {}) {
  const opts = {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  const resp = await fetch(url, opts);
  if (resp.status === 401 && !url.includes("/api/auth/")) {
    showLogin();
    throw new Error("需要重新登入");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `請求失敗 (HTTP ${resp.status})`);
  }
  return data;
}

/* ── 游標液態高光跟隨（每個畫格最多更新一次；觸控裝置不啟用） ── */
function initLiquidPointer() {
  if (!window.matchMedia("(hover: hover)").matches) return;
  let last = null;
  document.addEventListener(
    "pointermove",
    (e) => {
      const idle = last === null;
      last = e;
      if (!idle) return;
      requestAnimationFrame(() => {
        const card = last.target.closest?.(".glass");
        if (card) {
          const rect = card.getBoundingClientRect();
          card.style.setProperty("--mx", `${last.clientX - rect.left}px`);
          card.style.setProperty("--my", `${last.clientY - rect.top}px`);
        }
        last = null;
      });
    },
    { passive: true }
  );
}

/* ── 時鐘 ── */
const clockFormat = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei",
  hourCycle: "h23",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

function startClock() {
  const tick = () => {
    if (document.hidden || state.activeTab !== "overview") return;
    $("clockText").textContent = `台北 ${clockFormat.format(new Date())}`;
  };
  tick();
  setInterval(tick, 1000);
}

/** 台北時區的日期（YYYY-MM-DD），offsetDays=1 為明天。 */
function taipeiDate(offsetDays = 0) {
  const t = new Date(Date.now() + offsetDays * 86400000);
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Taipei" }).format(t);
}

/* ── Tab 切換與膠囊滑動動畫 ── */
function updateNavIndicator() {
  const nav = document.querySelector(".desktop-nav");
  if (!nav) return;
  const active = nav.querySelector(".nav-btn.active");
  const indicator = $("navIndicator");
  if (!active || !indicator) return;
  const nRect = nav.getBoundingClientRect();
  const bRect = active.getBoundingClientRect();
  indicator.style.width = `${bRect.width}px`;
  indicator.style.transform = `translateX(${bRect.left - nRect.left - 4}px)`;
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tab}`);
  });
  document.querySelectorAll(".nav-btn, .dock-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  requestAnimationFrame(updateNavIndicator);
  // 資料還新就直接顯示，不重複請求
  if (Date.now() - state.dataAt > 15000) refreshDashboard();
}

/* ── 認證 ── */
function showLogin() {
  $("appShell").classList.add("hidden");
  $("loginOverlay").classList.remove("hidden");
  $("loginTokenInput").focus();
}

function showApp() {
  $("loginOverlay").classList.add("hidden");
  $("appShell").classList.remove("hidden");
  $("logoutBtn").classList.toggle("hidden", !state.authRequired);
  requestAnimationFrame(updateNavIndicator);
}

async function boot() {
  initLiquidPointer();
  bindEvents();
  StationPicker.init();
  startClock();
  $("mwDate").value = taipeiDate(1); // 預設日期設為明天
  DateTimePicker.init();

  try {
    const resp = await window.__boot;
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const first = await resp.json();
    state.authRequired = first.auth_required;
    $("domainBadge").textContent = first.domain || location.host;
    if (!first.authenticated) {
      showLogin();
      return;
    }
    showApp();
    applyDashboard(first.data);
    loadStationsWhenIdle();
  } catch (err) {
    showApp();
    showToast(`載入失敗：${err.message}，請按右上角重新整理`, true);
  }
}

/* ── 資料載入 ── */
let refreshSeq = 0;

/** 一次取回整個面板的資料；連續觸發時只採用最後一次的結果。 */
async function refreshDashboard() {
  const seq = ++refreshSeq;
  try {
    const data = await api("/api/dashboard");
    if (seq === refreshSeq) applyDashboard(data);
    return true;
  } catch (e) {
    if (seq === refreshSeq) showToast(e.message, true);
    return false;
  }
}

const renderedJson = {};

/** 內容沒變就不重畫，保留捲動位置也省下重排。 */
function renderIfChanged(key, value, render) {
  const json = JSON.stringify(value);
  if (renderedJson[key] === json) return;
  renderedJson[key] = json;
  render(value);
}

function applyDashboard(data) {
  state.data = data;
  state.dataAt = Date.now();
  renderOverview(data.overview);
  renderIfChanged("board", data.board, renderBoard);
  renderIfChanged("notifications", data.notifications, renderNotifications);
  renderIfChanged("users", data.users, renderUsers);
  renderWatches();
}

/* ── 車站欄位 ── */
async function loadStations(options) {
  try {
    state.catalog = await StationPicker.load(options);
    applyDefaultStations();
    renderStationFields();
  } catch (e) {
    showToast(`車站清單載入失敗：${e.message}`, true);
  }
}

function loadStationsWhenIdle() {
  const run = () => loadStations();
  if ("requestIdleCallback" in window) requestIdleCallback(run, { timeout: 1500 });
  else setTimeout(run, 200);
}

function applyDefaultStations() {
  const defaults = { THSR: ["台北", "左營"], TRA: ["臺北", "花蓮"] };
  for (const [rail, [from, to]] of Object.entries(defaults)) {
    const { stations, byId } = state.catalog[rail];
    if (stations.length < 2) continue;
    const idOf = (name) => stations.find((s) => s.name === name)?.id;
    for (const form of [state.fare, state.mw]) {
      const picked = form.stations[rail];
      if (!byId.has(picked.origin)) picked.origin = idOf(from) || stations[0].id;
      if (!byId.has(picked.dest)) picked.dest = idOf(to) || stations.at(-1).id;
    }
  }
}

function renderStationFields() {
  document.querySelectorAll(".station-field").forEach((btn) => {
    const { prefix, end } = btn.dataset;
    const rail = state[prefix].rail;
    const info = state.catalog?.[rail];
    const station = info?.byId.get(state[prefix].stations[rail][end]);
    btn.querySelector(".sf-name").textContent = station?.name || "—";
    btn.querySelector(".sf-meta").textContent = station
      ? [station.county, station.id].filter(Boolean).join(" · ")
      : info
      ? "尚未同步車站"
      : "載入中";
  });
}

async function openStationPicker(prefix, end) {
  if (!state.catalog) await loadStations();
  if (!state.catalog) return;
  const form = state[prefix];
  const rail = form.rail;
  if (!state.catalog[rail].stations.length) {
    showToast("尚未同步車站，請到「系統設定」按「同步車站清單」", true);
    return;
  }
  const picked = form.stations[rail];
  const otherEnd = end === "origin" ? "dest" : "origin";
  StationPicker.open({
    catalog: state.catalog,
    rail,
    end,
    current: picked[end],
    other: picked[otherEnd],
    onPick: (id) => {
      // 選到另一端的車站時直接對調，起訖站不會相同
      if (id === picked[otherEnd]) picked[otherEnd] = picked[end];
      picked[end] = id;
      renderStationFields();
    },
  });
}

function swapStations(prefix) {
  const picked = state[prefix].stations[state[prefix].rail];
  [picked.origin, picked.dest] = [picked.dest, picked.origin];
  renderStationFields();
}

/* ── 畫面渲染 ── */
function renderUsers(users) {
  const sel = $("watchUserFilter");
  const prev = sel.value;
  sel.innerHTML =
    `<option value="">全部成員</option>` +
    users
      .map(
        (u) =>
          `<option value="${escapeHtml(u.discord_id)}">${escapeHtml(u.display_name)} (${u.active_count}/${u.max_watches})</option>`
      )
      .join("");
  sel.value = prev;

  $("userList").innerHTML = users.length
    ? users
        .map(
          (u) => `
        <div class="data-item">
          <div>
            <div class="data-title">${escapeHtml(u.display_name)} <span class="badge-soft">${escapeHtml(u.role)}</span></div>
            <div class="data-sub">ID: ${escapeHtml(u.discord_id)} · 通知：${u.notify_mode === "channel" ? "頻道" : "DM"}</div>
          </div>
          <span class="pill-status st-active">${u.active_count} / ${u.max_watches}</span>
        </div>`
        )
        .join("")
    : `<div class="empty-state">尚無成員資料</div>`;
}

function renderOverview(ov) {
  $("kpiActiveWatches").textContent = ov.stats.active_watches;
  $("kpiDedupGroups").textContent = ov.stats.dedup_groups;
  $("kpiTdxCalls").textContent = ov.stats.tdx_calls_this_month;
  $("kpiTdxMeta").textContent = ov.config.tdx_configured
    ? ov.stats.tdx_calls_this_month >= ov.config.tdx_monthly_calls
      ? "已達每月上限，台鐵暫停自動查詢"
      : `每月上限 ${ov.config.tdx_monthly_calls.toLocaleString()} 次`
    : "尚未設定 TDX 金鑰";
  $("kpiUsers").textContent = ov.stats.users;
  $("kpiBotMeta").textContent = ov.bot.online
    ? `Bot 在線 · ${ov.bot.latency_ms ?? "?"}ms`
    : ov.bot.enabled
    ? "Bot 連線中"
    : "僅 Web UI 模式";

  const pill = $("liveStatusPill");
  const online = ov.bot.online || ov.config.tdx_configured;
  pill.classList.toggle("offline", !online);
  $("liveStatusText").textContent = ov.bot.online
    ? `在線 · ${ov.bot.latency_ms ?? "?"}ms`
    : ov.config.tdx_configured
    ? "TDX 就緒"
    : "待設定金鑰";

  $("domainBadge").textContent = ov.config.domain || location.host;
  $("thsrOfficialLink").href = ov.urls.thsr;
  $("traOfficialLink").href = ov.urls.tra;
  if (ov.urls.donate) $("donateLink").href = ov.urls.donate;
  $("donatePanel").classList.toggle("hidden", !ov.urls.donate);

  renderIfChanged("system", { config: ov.config, bot: ov.bot.online, user: ov.bot.user }, () => renderSystemInfo(ov));
}

/** 分鐘數轉成「每 15 分鐘」「每 3 小時」。 */
function every(minutes) {
  return minutes % 60 === 0 ? `每 ${minutes / 60} 小時` : `每 ${minutes} 分鐘`;
}

function traSchedule(base) {
  return `兩天內${every(base)}／一週內${every(base * 4)}／更早${every(base * 12)}`;
}

/* ── 首頁餘位看板：台鐵、高鐵各一塊，依監控的路線分組 ── */
function renderBoard(board) {
  for (const [rail, name] of [["TRA", "台鐵"], ["THSR", "高鐵"]]) {
    const watches = board.filter((w) => w.rail === rail);
    const open = watches.reduce((sum, w) => sum + openTrains(w).length, 0);
    $(`boardMeta${rail}`).textContent = watches.length ? `${watches.length} 條路線 · ${open} 班有位` : "";
    $(`board${rail}`).innerHTML = watches.length
      ? watches.map(boardGroup).join("")
      : `<div class="empty-state">還沒有監控${name}，按右上角「＋ 新增監控」開始</div>`;
  }
}

function openTrains(w) {
  return w.trains.filter((t) => t.status === "AVAILABLE" || t.status === "LIMITED");
}

function boardGroup(w) {
  const open = openTrains(w).length;
  const summary = !w.checked_at
    ? "正在查詢第一次餘位"
    : !w.trains.length
    ? "這個時段沒有符合的對號車"
    : open
    ? `${open} 班有位，共 ${w.trains.length} 班`
    : `${w.trains.length} 班全部售完`;
  const trains = w.trains
    .map(
      (t) => `
        <li class="train-row">
          <div>
            <div class="train-time">${escapeHtml(t.dep || "--:--")}<i>→</i>${escapeHtml(t.arr || "--:--")}</div>
            <div class="train-name">${escapeHtml(t.type)} ${escapeHtml(t.no)}</div>
          </div>
          ${priceBlock(t)}
          <span class="pill-status st-${escapeHtml(t.status)}">${STATUS_ZH[t.status] || escapeHtml(t.status)}</span>
        </li>`
    )
    .join("");
  return `
    <section class="board-group">
      <div class="board-head">
        <div>
          <div class="board-route">${escapeHtml(w.origin_name)} → ${escapeHtml(w.dest_name)}</div>
          <div class="data-sub">${escapeHtml(DateTimePicker.formatDate(w.travel_date))} ${escapeHtml(w.time_start)}–${escapeHtml(w.time_end)}</div>
        </div>
        <a class="btn-liquid sm" href="${escapeHtml(w.booking_url)}" target="_blank" rel="noopener">去訂票 ↗</a>
      </div>
      <div class="board-summary${open ? " has-open" : ""}">
        <span>${summary}</span>
        ${w.checked_at ? `<span class="muted">${escapeHtml(w.checked_at.slice(11, 16))} 更新${w.interval_min ? `，${every(w.interval_min)}查一次` : ""}</span>` : ""}
      </div>
      ${studentTiers(w)}
      ${trains ? `<ul class="train-list">${trains}</ul>` : ""}
      ${w.trains.some((t) => t.student_label) ? `<p class="board-note">大學生票名額有限，售完恢復原價。折扣依臺鐵公司「大學生優惠車次表」，實際票價以訂票頁為準。</p>` : ""}
    </section>`;
}

const money = (n) => `$${Number(n).toLocaleString()}`;

/** 票價：有大學生優惠的車次標出折扣與折扣後價錢，原價列在下方。 */
function priceBlock(t) {
  if (!t.price) return "<div></div>";
  if (!t.student_label) return `<div class="train-price"><span>${money(t.price)}</span></div>`;
  return `
    <div class="train-price">
      <div><span class="student-tag">大學生 ${escapeHtml(t.student_label)}</span><strong>${money(t.student_price)}</strong></div>
      <div class="full-price"><span>原價 </span>${money(t.price)}</div>
    </div>`;
}

/** 高鐵適用車次只在官網公布，這裡列出三種折扣的價錢。 */
function studentTiers(w) {
  if (!w.student_tiers.length) return "";
  const prices = w.student_tiers.map((s) => `${escapeHtml(s.label)} <strong>${money(s.price)}</strong>`).join("、");
  return `
    <div class="student-tiers">
      <span class="student-tag">大學生</span>
      <span>${prices}</span>
      <a href="${escapeHtml(w.student_url)}" target="_blank" rel="noopener">查適用車次 ↗</a>
    </div>`;
}

function renderNotifications(notifs) {
  $("notificationList").innerHTML = notifs.length
    ? notifs
        .map(
          (n) => `
      <div class="data-item">
        <div>
          <div class="data-title">
            ${escapeHtml(n.origin_name)} → ${escapeHtml(n.dest_name)} · ${escapeHtml(n.train_no)} 次
          </div>
          <div class="data-sub">${escapeHtml(n.display_name)} · ${escapeHtml(n.travel_date)} · ${escapeHtml((n.sent_at || "").replace("T", " ").slice(5, 16))}</div>
        </div>
        <span class="pill-status st-${escapeHtml(n.new_status)}">${STATUS_ZH[n.new_status] || escapeHtml(n.new_status)}</span>
      </div>`
        )
        .join("")
    : `<div class="empty-state">目前尚未有狀態改善通知</div>`;
}

function renderSystemInfo(ov) {
  $("systemInfoList").innerHTML = [
    ["對外網域", ov.config.domain || "未設定"],
    ["存取密碼保護", ov.config.auth_required ? "已啟用" : "未設定（僅建議內網）"],
    ["TDX API 狀態", ov.config.tdx_configured ? "已設定" : "未設定"],
    ["高鐵當日檢查週期", `每 ${ov.config.thsr_today_interval_min} 分鐘`],
    ["高鐵未來檢查時間", "每日 10:05 / 16:05 / 22:05"],
    ["台鐵檢查週期", traSchedule(ov.config.tra_interval_min)],
    ["預設通知頻道 ID", ov.config.default_notify_channel_id || "未設定（走 DM）"],
    ["Discord Bot", ov.bot.online ? `在線 (${ov.bot.user})` : ov.bot.enabled ? "連線中" : "未啟用"],
  ]
    .map(([k, v]) => `<div class="kv-row"><span>${escapeHtml(k)}</span><strong>${escapeHtml(v)}</strong></div>`)
    .join("");
}

function formatMix(mix = {}) {
  const parts = [];
  if (mix.adult) parts.push(`全票×${mix.adult}`);
  if (mix.child) parts.push(`孩童×${mix.child}`);
  if (mix.elder) parts.push(`敬老×${mix.elder}`);
  if (mix.disabled) parts.push(`愛心×${mix.disabled}`);
  return parts.join("、") || "全票×1";
}

/** 篩選在本地進行，切換條件立即生效。 */
function renderWatches() {
  const f = state.watchFilter;
  const rows = (state.data?.watches || []).filter(
    (w) =>
      (!f.rail || w.rail === f.rail) &&
      (!f.status || w.status === f.status) &&
      (!f.discord_id || w.discord_id === f.discord_id)
  );
  renderIfChanged("watches", rows, renderWatchCards);
}

function renderWatchCards(rows) {
  if (!rows.length) {
    $("watchGrid").innerHTML = `<div class="panel glass empty-state" style="grid-column: 1 / -1">尚無符合條件的監控任務，點擊右上角「＋ 新增監控」建立第一筆吧。</div>`;
    return;
  }
  $("watchGrid").innerHTML = rows
    .map(
      (w) => `
    <article class="watch-card glass glass-hover">
      <div class="panel-header" style="margin-bottom:0">
        <div>
          <span class="rail-tag rail-${escapeHtml(w.rail)}">${w.rail === "THSR" ? "高鐵" : "台鐵"}</span>
          <span class="muted small">#${w.id} · ${escapeHtml(w.display_name)}</span>
        </div>
        <span class="pill-status st-${escapeHtml(w.status)}">${STATUS_ZH[w.status] || escapeHtml(w.status)}</span>
      </div>
      <div class="watch-route">${escapeHtml(w.origin_name)} <span class="muted">→</span> ${escapeHtml(w.dest_name)}</div>
      <div class="watch-meta">
        <span>📅 ${escapeHtml(w.travel_date)}</span>
        <span>🕒 ${escapeHtml(w.time_start)}–${escapeHtml(w.time_end)}</span>
        <span>🎫 ${escapeHtml(formatMix(w.ticket_mix))}</span>
        ${w.rail === "THSR" ? `<span>💺 ${w.cabin_class === 2 ? "商務" : "標準"}</span>` : ""}
        ${w.train_nos?.length ? `<span>🚄 車次 ${escapeHtml(w.train_nos.join(","))}</span>` : ""}
        ${w.train_types?.length ? `<span>🏷️ ${escapeHtml(w.train_types.join(","))}</span>` : ""}
      </div>
      <div class="watch-actions">
        <button class="btn-liquid sm btn-primary" data-action="check" data-id="${w.id}">即時檢查</button>
        ${
          w.status !== "expired"
            ? `<button class="btn-liquid sm" data-action="toggle" data-id="${w.id}">${w.status === "active" ? "暫停" : "恢復"}</button>`
            : ""
        }
        <a class="btn-liquid sm" href="${escapeHtml(w.booking_url)}" target="_blank" rel="noopener">官網 ↗</a>
        <button class="btn-liquid sm btn-danger" data-action="delete" data-id="${w.id}">刪除</button>
      </div>
    </article>`
    )
    .join("");
}

/** 新監控建立後後端會立刻查一次，這裡等結果出來再更新畫面（最多約 30 秒）。 */
async function waitForFirstCheck(watchId) {
  for (let i = 0; i < 6; i++) {
    const entry = state.data?.board.find((w) => w.watch_id === watchId);
    if (!entry || entry.checked_at) return;
    await new Promise((done) => setTimeout(done, 5000));
    await refreshDashboard();
  }
}

/** 視窗開啟時鎖住背景捲動並暫停背景動畫。 */
function toggleModal(id, open) {
  $(id).classList.toggle("hidden", !open);
  document.body.classList.toggle("modal-open", open);
}

/* ── 互動綁定 ── */
function bindEvents() {
  window.addEventListener("resize", updateNavIndicator);

  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("loginError").classList.add("hidden");
    try {
      await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ token: $("loginTokenInput").value }),
      });
      $("loginTokenInput").value = "";
      state.authRequired = true;
      showApp();
      await refreshDashboard();
      loadStationsWhenIdle();
    } catch (err) {
      $("loginError").textContent = err.message;
      $("loginError").classList.remove("hidden");
    }
  });

  $("logoutBtn").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" });
    showLogin();
  });

  document.querySelectorAll(".nav-btn, .dock-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("refreshAllBtn").addEventListener("click", async () => {
    if (await refreshDashboard()) showToast("已重新整理最新狀態");
  });

  // 篩選列
  $("watchRailFilter").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("watchRailFilter").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.watchFilter.rail = b.dataset.rail;
      renderWatches();
    });
  });
  $("watchStatusFilter").addEventListener("change", (e) => {
    state.watchFilter.status = e.target.value;
    renderWatches();
  });
  $("watchUserFilter").addEventListener("change", (e) => {
    state.watchFilter.discord_id = e.target.value;
    renderWatches();
  });

  // 監控卡片按鈕
  $("watchGrid").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const id = btn.dataset.id;
    const act = btn.dataset.action;
    try {
      if (act === "toggle") {
        await api(`/api/watches/${id}/toggle`, { method: "POST" });
        showToast(`已切換監控 #${id} 狀態`);
        refreshDashboard();
      } else if (act === "delete") {
        await api(`/api/watches/${id}`, { method: "DELETE" });
        showToast(`已刪除監控 #${id}`);
        refreshDashboard();
      } else if (act === "check") {
        btn.disabled = true;
        btn.textContent = "查詢中…";
        try {
          const res = await api(`/api/watches/${id}/check`, { method: "POST" });
          $("checkModalTitle").textContent = `即時檢查 #${id}（${res.rail === "THSR" ? "高鐵" : "台鐵"} ${res.travel_date}）`;
          $("checkBookingLink").href = res.booking_url;
          $("checkModalBody").innerHTML = res.offers.length
            ? res.offers
                .map(
                  (o) => `
              <div class="data-item">
                <div>
                  <div class="data-title">${escapeHtml(o.train_no)} 次 · ${escapeHtml(o.train_type_name)}</div>
                  <div class="data-sub">${escapeHtml(o.dep_time || "--:--")} → ${escapeHtml(o.arr_time || "--:--")}</div>
                </div>
                ${priceBlock(o)}
                <span class="pill-status st-${escapeHtml(o.status)}">${escapeHtml(o.status_label)}</span>
              </div>`
                )
                .join("")
            : `<div class="empty-state">查無符合條件的車次</div>`;
          toggleModal("checkModal", true);
        } finally {
          btn.disabled = false;
          btn.textContent = "即時檢查";
        }
      }
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // 起訖站欄位
  document.querySelectorAll(".station-field").forEach((btn) => {
    btn.addEventListener("click", () => openStationPicker(btn.dataset.prefix, btn.dataset.end));
  });

  // Stepper
  document.querySelectorAll(".stepper").forEach((st) => {
    const prefix = st.dataset.prefix;
    const key = st.dataset.key;
    const valEl = st.querySelector("[data-val]");
    st.querySelectorAll("button[data-delta]").forEach((b) => {
      b.addEventListener("click", () => {
        const delta = Number(b.dataset.delta);
        const cur = state[prefix].mix[key];
        const next = Math.max(0, Math.min(20, cur + delta));
        state[prefix].mix[key] = next;
        valEl.textContent = next;
      });
    });
  });

  // Fare Rail / Cabin Switch
  $("fareRailSwitch").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("fareRailSwitch").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.fare.rail = b.dataset.rail;
      $("fareCabinField").classList.toggle("hidden", state.fare.rail !== "THSR");
      renderStationFields();
    });
  });
  $("fareCabinSwitch").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("fareCabinSwitch").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.fare.cabin = Number(b.dataset.cabin);
    });
  });
  $("fareSwapBtn").addEventListener("click", () => swapStations("fare"));

  $("fareForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/fare", {
        method: "POST",
        body: JSON.stringify({
          rail: state.fare.rail,
          origin_id: state.fare.stations[state.fare.rail].origin,
          dest_id: state.fare.stations[state.fare.rail].dest,
          cabin_class: state.fare.cabin,
          ticket_mix: state.fare.mix,
        }),
      });
      $("fareResultBadge").textContent = `${res.origin} → ${res.dest}`;
      $("fareResults").innerHTML = res.summaries.length
        ? res.summaries
            .map((s) => {
              const units = Object.entries(s.unit_prices)
                .map(([k, v]) => `${k} $${v}`)
                .join(" · ");
              return `
              <div class="data-item">
                <div>
                  <div class="data-title">${escapeHtml(s.train_type_label)}</div>
                  <div class="data-sub">${escapeHtml(units)}</div>
                  ${s.notes?.length ? `<div class="data-sub">${escapeHtml(s.notes.join("；"))}</div>` : ""}
                </div>
                <div class="price-amount">NT$ ${Number(s.total_price).toLocaleString()}</div>
              </div>`;
            })
            .join("")
        : `<div class="empty-state">查無此區間票價資料（短程高鐵可能無商務車廂）</div>`;
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Add Watch Modal
  const openAdd = () => toggleModal("addWatchModal", true);
  $("openAddModalBtn").addEventListener("click", openAdd);
  $("openAddModalHero").addEventListener("click", openAdd);
  $("closeAddModal").addEventListener("click", () => toggleModal("addWatchModal", false));
  $("closeCheckModal").addEventListener("click", () => toggleModal("checkModal", false));

  $("watchModalRailSwitch").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("watchModalRailSwitch").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.mw.rail = b.dataset.rail;
      $("mwCabinField").classList.toggle("hidden", state.mw.rail !== "THSR");
      $("mwHint").textContent =
        state.mw.rail === "THSR"
          ? "高鐵將配合 TDX 官方週期自動檢查，狀態變好立即通知。"
          : "台鐵對號車會自動檢查餘位，越接近乘車日查得越密，有位立即通知。";
      renderStationFields();
    });
  });
  $("mwCabinSwitch").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("mwCabinSwitch").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.mw.cabin = Number(b.dataset.cabin);
    });
  });
  $("mwSwapBtn").addEventListener("click", () => swapStations("mw"));

  $("addWatchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/watches", {
        method: "POST",
        body: JSON.stringify({
          rail: state.mw.rail,
          origin_id: state.mw.stations[state.mw.rail].origin,
          dest_id: state.mw.stations[state.mw.rail].dest,
          travel_date: $("mwDate").value,
          time_start: $("mwStart").value,
          time_end: $("mwEnd").value,
          cabin_class: state.mw.cabin,
          ticket_mix: state.mw.mix,
          train_nos: $("mwTrainNos").value,
          train_types: $("mwTrainTypes").value,
        }),
      });
      toggleModal("addWatchModal", false);
      showToast(`已建立監控 #${res.id}`);
      await refreshDashboard();
      waitForFirstCheck(res.id);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // 系統維護按鈕
  document.querySelectorAll("[data-refresh]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        btn.disabled = true;
        await api("/api/admin/refresh", {
          method: "POST",
          body: JSON.stringify({ target: btn.dataset.refresh }),
        });
        showToast("快取維護完成！");
        await Promise.all([refreshDashboard(), loadStations({ refresh: true })]);
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });
  });

  // 每 60 秒背景更新；分頁在背景時暫停，切回來時資料太舊才補抓
  const appVisible = () => !document.hidden && !$("appShell").classList.contains("hidden");
  setInterval(() => {
    if (appVisible() && state.activeTab === "overview") refreshDashboard();
  }, 60000);
  document.addEventListener("visibilitychange", () => {
    if (appVisible() && Date.now() - state.dataAt > 60000) refreshDashboard();
  });
}

boot();
