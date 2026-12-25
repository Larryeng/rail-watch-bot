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

const state = {
  activeTab: "overview",
  stations: { THSR: [], TRA: [] },
  users: [],
  authRequired: false,
  watchFilter: { rail: "", status: "", discord_id: "" },
  fare: { rail: "THSR", cabin: 1, mix: { adult: 1, child: 0, elder: 0, disabled: 0 } },
  mw: { rail: "THSR", cabin: 1, mix: { adult: 1, child: 0, elder: 0, disabled: 0 } },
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

/* ── 游標液態高光跟隨 ── */
function initLiquidPointer() {
  document.addEventListener("pointermove", (e) => {
    const card = e.target.closest(".glass");
    if (!card) return;
    const rect = card.getBoundingClientRect();
    card.style.setProperty("--mx", `${e.clientX - rect.left}px`);
    card.style.setProperty("--my", `${e.clientY - rect.top}px`);
  });
}

/* ── 時鐘 ── */
function startClock() {
  const tick = () => {
    const fmt = new Intl.DateTimeFormat("zh-TW", {
      timeZone: "Asia/Taipei",
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    $("clockText").textContent = `台北 ${fmt.format(new Date())}`;
  };
  tick();
  setInterval(tick, 1000);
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
  if (tab === "overview") loadOverview();
  if (tab === "watches") loadWatches();
  if (tab === "system") loadSystem();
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
  startClock();
  bindEvents();

  // 預設日期設為明天
  const d = new Date();
  d.setDate(d.getDate() + 1);
  $("mwDate").value = d.toISOString().slice(0, 10);

  const auth = await api("/api/auth/status");
  state.authRequired = auth.auth_required;
  $("domainBadge").textContent = auth.domain || "sharkyy.org";

  if (auth.auth_required && !auth.authenticated) {
    showLogin();
    return;
  }
  showApp();
  await initData();
}

async function initData() {
  await Promise.all([loadStations("THSR"), loadStations("TRA"), loadUsers()]);
  fillStationSelects("fare", state.fare.rail);
  fillStationSelects("mw", state.mw.rail);
  await Promise.all([loadOverview(), loadWatches()]);
}

/* ── 資料載入 ── */
async function loadStations(rail) {
  try {
    const rows = await api(`/api/stations?rail=${rail}&limit=250`);
    state.stations[rail] = rows;
  } catch {
    state.stations[rail] = [];
  }
}

function fillStationSelects(prefix, rail) {
  const originEl = $(prefix === "fare" ? "fareOrigin" : "mwOrigin");
  const destEl = $(prefix === "fare" ? "fareDest" : "mwDest");
  const list = state.stations[rail] || [];
  if (!list.length) {
    const opt = `<option value="">尚未同步車站（請至系統設定同步）</option>`;
    originEl.innerHTML = opt;
    destEl.innerHTML = opt;
    return;
  }
  const html = list
    .map((s) => `<option value="${escapeHtml(s.station_id)}">${escapeHtml(s.station_name)} (${escapeHtml(s.station_id)})</option>`)
    .join("");
  originEl.innerHTML = html;
  destEl.innerHTML = html;

  // 預設台北 -> 左營 / 花蓮
  const findId = (name) => (list.find((s) => s.station_name === name) || {}).station_id;
  const defO = findId("台北") || findId("臺北") || list[0].station_id;
  const defD =
    rail === "THSR"
      ? findId("左營") || list[list.length - 1].station_id
      : findId("花蓮") || list[Math.min(5, list.length - 1)].station_id;
  originEl.value = defO;
  destEl.value = defD;
}

async function loadUsers() {
  try {
    const users = await api("/api/users");
    state.users = users;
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
  } catch (e) {
    console.warn(e);
  }
}

async function loadOverview() {
  try {
    const [ov, snaps, notifs] = await Promise.all([
      api("/api/overview"),
      api("/api/snapshots?limit=24"),
      api("/api/notifications?limit=20"),
    ]);

    $("kpiActiveWatches").textContent = ov.stats.active_watches;
    $("kpiDedupGroups").textContent = ov.stats.dedup_groups;
    $("kpiTdxCalls").textContent = ov.stats.tdx_calls_this_month;
    $("kpiTdxMeta").textContent = ov.config.tdx_configured
      ? `限流 ${ov.config.tdx_max_req_per_min} 次／分 · 快取 ${ov.stats.cached_fares} 筆`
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

    $("domainBadge").textContent = ov.config.domain;
    $("thsrOfficialLink").href = ov.urls.thsr;
    $("traOfficialLink").href = ov.urls.tra;

    // Snapshots
    $("snapshotList").innerHTML = snaps.length
      ? snaps
          .map(
            (s) => `
        <div class="data-item">
          <div>
            <div class="data-title">
              <span class="rail-tag rail-${escapeHtml(s.rail)}">${s.rail === "THSR" ? "高鐵" : "台鐵"}</span>
              ${escapeHtml(s.train_no)} 次 · ${escapeHtml(s.origin_name)} → ${escapeHtml(s.dest_name)}
            </div>
            <div class="data-sub">${escapeHtml(s.travel_date)} · 檢查於 ${escapeHtml(s.checked_at.replace("T", " ").slice(5, 16))}</div>
          </div>
          <span class="pill-status st-${escapeHtml(s.std_status)}">${STATUS_ZH[s.std_status] || escapeHtml(s.std_status)}</span>
        </div>`
          )
          .join("")
      : `<div class="empty-state">尚未有餘位快照，新增高鐵監控後會自動產生</div>`;

    // Notifications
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

    // System KV
    $("systemInfoList").innerHTML = [
      ["對外網域", ov.config.domain],
      ["存取密碼保護", ov.config.auth_required ? "已啟用" : "未設定（僅建議內網）"],
      ["TDX API 狀態", ov.config.tdx_configured ? "已設定" : "未設定"],
      ["高鐵當日檢查週期", `每 ${ov.config.thsr_today_interval_min} 分鐘`],
      ["高鐵未來檢查時間", "每日 10:05 / 16:05 / 22:05"],
      ["台鐵餘位模式", ov.config.tra_mode],
      ["預設通知頻道 ID", ov.config.default_notify_channel_id || "未設定（走 DM）"],
      ["Discord Bot", ov.bot.online ? `在線 (${ov.bot.user})` : ov.bot.enabled ? "連線中" : "未啟用"],
    ]
      .map(([k, v]) => `<div class="kv-row"><span>${escapeHtml(k)}</span><strong>${escapeHtml(v)}</strong></div>`)
      .join("");
  } catch (e) {
    showToast(e.message, true);
  }
}

function formatMix(mix = {}) {
  const parts = [];
  if (mix.adult) parts.push(`全票×${mix.adult}`);
  if (mix.child) parts.push(`孩童×${mix.child}`);
  if (mix.elder) parts.push(`敬老×${mix.elder}`);
  if (mix.disabled) parts.push(`愛心×${mix.disabled}`);
  return parts.join("、") || "全票×1";
}

async function loadWatches() {
  const qs = new URLSearchParams();
  if (state.watchFilter.rail) qs.set("rail", state.watchFilter.rail);
  if (state.watchFilter.status) qs.set("status", state.watchFilter.status);
  if (state.watchFilter.discord_id) qs.set("discord_id", state.watchFilter.discord_id);

  try {
    const rows = await api(`/api/watches?${qs.toString()}`);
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
  } catch (e) {
    showToast(e.message, true);
  }
}

async function loadSystem() {
  await Promise.all([loadOverview(), loadUsers()]);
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
      showApp();
      await initData();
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

  $("refreshAllBtn").addEventListener("click", () => {
    loadOverview();
    loadWatches();
    loadUsers();
    showToast("已重新整理最新狀態");
  });

  // 篩選列
  $("watchRailFilter").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("watchRailFilter").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.watchFilter.rail = b.dataset.rail;
      loadWatches();
    });
  });
  $("watchStatusFilter").addEventListener("change", (e) => {
    state.watchFilter.status = e.target.value;
    loadWatches();
  });
  $("watchUserFilter").addEventListener("change", (e) => {
    state.watchFilter.discord_id = e.target.value;
    loadWatches();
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
        loadWatches();
        loadOverview();
      } else if (act === "delete") {
        await api(`/api/watches/${id}`, { method: "DELETE" });
        showToast(`已刪除監控 #${id}`);
        loadWatches();
        loadOverview();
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
                <span class="pill-status st-${escapeHtml(o.status)}">${escapeHtml(o.status_label)}</span>
              </div>`
                )
                .join("")
            : `<div class="empty-state">查無符合條件的車次</div>`;
          $("checkModal").classList.remove("hidden");
        } finally {
          btn.disabled = false;
          btn.textContent = "即時檢查";
        }
      }
    } catch (err) {
      showToast(err.message, true);
    }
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
      fillStationSelects("fare", state.fare.rail);
    });
  });
  $("fareCabinSwitch").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("fareCabinSwitch").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.fare.cabin = Number(b.dataset.cabin);
    });
  });
  $("fareSwapBtn").addEventListener("click", () => {
    const o = $("fareOrigin").value;
    $("fareOrigin").value = $("fareDest").value;
    $("fareDest").value = o;
  });

  $("fareForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/fare", {
        method: "POST",
        body: JSON.stringify({
          rail: state.fare.rail,
          origin_id: $("fareOrigin").value,
          dest_id: $("fareDest").value,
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
  const openAdd = () => $("addWatchModal").classList.remove("hidden");
  $("openAddModalBtn").addEventListener("click", openAdd);
  $("openAddModalHero").addEventListener("click", openAdd);
  $("closeAddModal").addEventListener("click", () => $("addWatchModal").classList.add("hidden"));
  $("closeCheckModal").addEventListener("click", () => $("checkModal").classList.add("hidden"));

  $("watchModalRailSwitch").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("watchModalRailSwitch").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.mw.rail = b.dataset.rail;
      $("mwCabinField").classList.toggle("hidden", state.mw.rail !== "THSR");
      $("mwHint").textContent =
        state.mw.rail === "THSR"
          ? "高鐵將配合 TDX 官方週期自動檢查，狀態變好立即通知。"
          : "台鐵目前為合規 link_only 模式，提供時刻、票價與官方查詢連結。";
      fillStationSelects("mw", state.mw.rail);
    });
  });
  $("mwCabinSwitch").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("mwCabinSwitch").querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.mw.cabin = Number(b.dataset.cabin);
    });
  });
  $("mwSwapBtn").addEventListener("click", () => {
    const o = $("mwOrigin").value;
    $("mwOrigin").value = $("mwDest").value;
    $("mwDest").value = o;
  });

  $("addWatchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/watches", {
        method: "POST",
        body: JSON.stringify({
          rail: state.mw.rail,
          origin_id: $("mwOrigin").value,
          dest_id: $("mwDest").value,
          travel_date: $("mwDate").value,
          time_start: $("mwStart").value,
          time_end: $("mwEnd").value,
          cabin_class: state.mw.cabin,
          ticket_mix: state.mw.mix,
          train_nos: $("mwTrainNos").value,
          train_types: $("mwTrainTypes").value,
        }),
      });
      $("addWatchModal").classList.add("hidden");
      showToast(`已建立監控 #${res.id}`);
      await Promise.all([loadWatches(), loadOverview(), loadUsers()]);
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
        await initData();
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });
  });

  // 每 60 秒自動背景更新總覽
  setInterval(() => {
    if (state.activeTab === "overview" && !$("appShell").classList.contains("hidden")) {
      loadOverview();
    }
  }, 60000);
}

boot();
