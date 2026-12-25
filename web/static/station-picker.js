/* 車站選擇器：縣市／支線分組 + 即時搜尋，操作方式仿台鐵官網「文字站點查詢」 */

const StationPicker = (() => {
  const POPULAR = "常用";
  const el = (id) => document.getElementById(id);

  let catalogPromise = null;
  let ctx = null; // 目前開啟中的選站情境 { rail, end, current, other, onPick, info }
  let view = { mode: "counties", group: POPULAR };

  // 台鐵寫「臺」、高鐵寫「台」，搜尋時視為同一個字
  const fold = (text) => text.replaceAll("臺", "台").toLowerCase();

  function prepare(raw) {
    const out = {};
    for (const [rail, info] of Object.entries(raw)) {
      const countyOf = {};
      info.counties.forEach((c) => c.ids.forEach((id) => (countyOf[id] = c.name)));
      const stations = info.stations.map(([id, name]) => ({
        id,
        name,
        key: fold(name),
        county: countyOf[id] || "",
      }));
      out[rail] = { ...info, stations, byId: new Map(stations.map((s) => [s.id, s])) };
    }
    return out;
  }

  /** 載入車站目錄；重複呼叫共用同一份，失敗後可再試。 */
  function load({ refresh = false } = {}) {
    if (refresh) catalogPromise = null;
    catalogPromise ??= api("/api/stations/catalog")
      .then(prepare)
      .catch((err) => {
        catalogPromise = null;
        throw err;
      });
    return catalogPromise;
  }

  /* ── 畫面 ── */
  function groupsFor(mode) {
    if (mode === "lines") return ctx.info.lines;
    return [{ name: POPULAR, ids: ctx.info.popular }, ...ctx.info.counties];
  }

  function stationButton(station) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "station-btn";
    btn.dataset.id = station.id;

    const name = document.createElement("span");
    name.className = "st-name";
    name.textContent = station.name;
    const code = document.createElement("span");
    code.className = "st-code";
    code.textContent = station.id;
    btn.append(name, code);

    if (station.id === ctx.current) {
      btn.classList.add("selected");
      btn.setAttribute("aria-pressed", "true");
    } else if (station.id === ctx.other) {
      btn.classList.add("other-end");
      code.textContent = ctx.end === "origin" ? "目前到達站" : "目前出發站";
    }
    return btn;
  }

  function renderStations(stations) {
    el("pickerStations").replaceChildren(...stations.map(stationButton));
    el("pickerStations").scrollTop = 0;
  }

  function renderBrowse() {
    const hasGroups = ctx.info.counties.length > 0;
    el("pickerBrowse").hidden = !hasGroups;
    el("pickerStatus").textContent = "";
    if (!hasGroups) {
      renderStations(ctx.info.stations);
      return;
    }

    el("pickerTabs").querySelectorAll(".seg-btn").forEach((b) => {
      const on = b.dataset.mode === view.mode;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
    });

    const groups = groupsFor(view.mode);
    const active = groups.find((g) => g.name === view.group) || groups[0];
    view.group = active.name;
    el("pickerGroups").replaceChildren(
      ...groups.map((g) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "group-chip";
        chip.dataset.group = g.name;
        chip.textContent = g.name;
        const on = g === active;
        chip.classList.toggle("active", on);
        chip.setAttribute("aria-pressed", String(on));
        return chip;
      })
    );
    renderStations(active.ids.map((id) => ctx.info.byId.get(id)));
  }

  function search(query) {
    const q = fold(query.trim());
    const rank = (s) => {
      if (s.key === q || s.id === q) return 0;
      if (s.key.startsWith(q)) return 1;
      if (s.key.includes(q)) return 2;
      if (s.id.startsWith(q)) return 3;
      return -1;
    };
    return ctx.info.stations
      .map((s) => [rank(s), s])
      .filter(([r]) => r >= 0)
      .sort((a, b) => a[0] - b[0])
      .map(([, s]) => s);
  }

  function render() {
    const query = el("pickerSearch").value;
    if (!query.trim()) {
      renderBrowse();
      return;
    }
    const hits = search(query);
    el("pickerBrowse").hidden = true;
    el("pickerStatus").textContent = hits.length
      ? `找到 ${hits.length} 站`
      : `找不到「${query.trim()}」，請確認站名，或清空後從清單選擇。`;
    renderStations(hits);
  }

  /* ── 操作 ── */
  function pick(id) {
    const done = ctx.onPick;
    el("stationPicker").close();
    done(id);
  }

  function open({ catalog, rail, end, current, other, onPick }) {
    const info = catalog[rail];
    ctx = { rail, end, current, other, onPick, info };
    // 停在目前車站所在的分組，打開就看得到已選的站
    const inPopular = !current || info.popular.includes(current);
    view = {
      mode: "counties",
      group: inPopular ? POPULAR : info.byId.get(current)?.county || POPULAR,
    };

    const dialog = el("stationPicker");
    dialog.dataset.rail = rail;
    el("pickerTitle").textContent = `選擇${rail === "THSR" ? "高鐵" : "台鐵"}${
      end === "origin" ? "出發站" : "到達站"
    }`;
    el("pickerSearch").value = "";
    el("pickerSearch").placeholder = `輸入站名或代碼，例如 ${rail === "THSR" ? "左營、1070" : "花蓮、7000"}`;
    render();
    dialog.showModal();
    // 觸控裝置不自動聚焦輸入框，避免鍵盤一打開就蓋住車站
    if (window.matchMedia("(hover: hover)").matches) el("pickerSearch").focus();
    else el("pickerClose").focus();
  }

  /** 方向鍵在車站格子間移動；上下鍵依實際欄數計算。 */
  function moveFocus(event) {
    const buttons = [...el("pickerStations").children];
    const from = buttons.indexOf(document.activeElement);
    if (from < 0) return;
    const firstRowTop = buttons[0].offsetTop;
    const cols = buttons.filter((b) => b.offsetTop === firstRowTop).length;
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -cols, ArrowDown: cols }[event.key];
    if (!step) return;
    event.preventDefault();
    if (from + step < 0 && event.key === "ArrowUp") el("pickerSearch").focus();
    else buttons[from + step]?.focus();
  }

  function init() {
    const dialog = el("stationPicker");
    const input = el("pickerSearch");

    el("pickerClose").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) dialog.close(); // 點到外圍背景
    });
    el("pickerTabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-mode]");
      if (!btn) return;
      view = { mode: btn.dataset.mode, group: "" };
      renderBrowse();
    });
    el("pickerGroups").addEventListener("click", (e) => {
      const chip = e.target.closest("[data-group]");
      if (!chip) return;
      view.group = chip.dataset.group;
      renderBrowse();
      el("pickerGroups").querySelector(".active").focus();
    });
    el("pickerStations").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-id]");
      if (btn) pick(btn.dataset.id);
    });
    el("pickerStations").addEventListener("keydown", moveFocus);

    // 注音等輸入法組字期間不搜尋，等選字完成
    input.addEventListener("input", (e) => {
      if (!e.isComposing) render();
    });
    input.addEventListener("compositionend", render);
    input.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      const first = el("pickerStations").firstElementChild;
      if (e.key === "Enter") {
        e.preventDefault();
        if (input.value.trim() && first) pick(first.dataset.id);
      } else if (e.key === "ArrowDown" && first) {
        e.preventDefault();
        first.focus();
      }
    });
  }

  return { init, load, open };
})();
