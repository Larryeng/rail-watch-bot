/* 日期與時間選單：中文月曆 + 24 小時制圓形時鐘，取代瀏覽器原生選單 */

const DateTimePicker = (() => {
  const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];
  const DAY_MS = 86400000;
  const el = (id) => document.getElementById(id);
  const pad = (n) => String(n).padStart(2, "0");

  // 日期一律用 UTC 運算，只當作「年月日」使用，避免時區造成差一天
  const parse = (iso) => new Date(`${iso}T00:00:00Z`);
  const toIso = (date) => date.toISOString().slice(0, 10);
  const addDays = (iso, n) => toIso(new Date(parse(iso).getTime() + n * DAY_MS));
  const monthOf = (iso) => iso.slice(0, 7);
  const addMonths = (month, n) => {
    const [y, m] = month.split("-").map(Number);
    return toIso(new Date(Date.UTC(y, m - 1 + n, 1))).slice(0, 7);
  };

  let field = null; // 目前開啟的欄位按鈕
  let month = ""; // 月曆顯示中的月份 YYYY-MM
  let dialMode = "hour"; // 時鐘目前在選 hour 或 minute
  let handAngle = 0; // 指針累計角度，讓指針走最短路徑

  const inputOf = (btn) => el(btn.dataset.for);

  /* ── 欄位 ── */
  function formatDate(iso) {
    const d = parse(iso);
    const sameYear = iso.slice(0, 4) === taipeiDate().slice(0, 4);
    const year = sameYear ? "" : `${d.getUTCFullYear()}/`;
    return `${year}${d.getUTCMonth() + 1}/${d.getUTCDate()}（${WEEKDAYS[d.getUTCDay()]}）`;
  }

  function renderFields() {
    document.querySelectorAll(".pick-field").forEach((btn) => {
      const { value } = inputOf(btn);
      btn.querySelector(".pf-value").textContent =
        btn.dataset.kind === "date" ? formatDate(value) : value;
    });
  }

  function setValue(btn, value) {
    inputOf(btn).value = value;
    renderFields();
  }

  /* ── 月曆 ── */
  function renderCalendar() {
    const today = taipeiDate();
    const selected = inputOf(field).value;
    const [y, m] = month.split("-").map(Number);
    el("calTitle").textContent = `${y} 年 ${m} 月`;
    el("calPrev").disabled = month <= monthOf(today);

    const first = `${month}-01`;
    const total = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const cells = Array.from({ length: total }, (_, i) => {
      const iso = addDays(first, i);
      const weekday = parse(iso).getUTCDay();
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cal-day";
      btn.dataset.date = iso;
      btn.textContent = i + 1;
      btn.setAttribute("aria-label", `${m} 月 ${i + 1} 日 星期${WEEKDAYS[weekday]}`);
      btn.disabled = iso < today;
      btn.classList.toggle("today", iso === today);
      btn.classList.toggle("selected", iso === selected);
      btn.setAttribute("aria-pressed", String(iso === selected));
      return btn;
    });
    cells[0].style.gridColumnStart = parse(first).getUTCDay() + 1;
    el("calDays").replaceChildren(...cells);
    el("calQuick").querySelectorAll("[data-offset]").forEach((b) => {
      b.classList.toggle("active", addDays(today, Number(b.dataset.offset)) === selected);
    });
  }

  function focusDay(iso) {
    if (iso < taipeiDate()) return;
    if (monthOf(iso) !== month) {
      month = monthOf(iso);
      renderCalendar();
    }
    el("calDays").querySelector(`[data-date="${iso}"]`)?.focus();
  }

  function pickDate(iso) {
    setValue(field, iso);
    el("datePopover").hidePopover();
  }

  /* ── 時間 ── */
  const isEnd = () => field.dataset.role === "end";
  const openEnded = () => (isEnd() ? "23:59" : "00:00");
  const floor = () => (isEnd() ? el(field.dataset.after).value : "00:00");

  // 錶面幾何，皆為錶面直徑的比例：外圈 00–11 點、內圈 12–23 點
  const OUTER = 0.41;
  const INNER = 0.265;
  const RING_SPLIT = (OUTER + INNER) / 2;

  /** 錶面上的值換成完整時間；用來判斷是否早於下限。 */
  const latestAt = (v) => (dialMode === "hour" ? `${v}:59` : `${inputOf(field).value.slice(0, 2)}:${v}`);
  const isBlocked = (v) => latestAt(v) < floor();

  function buildDial() {
    const count = dialMode === "hour" ? 24 : 12;
    el("dialNumbers").replaceChildren(
      ...Array.from({ length: count }, (_, i) => {
        const value = pad(dialMode === "hour" ? i : i * 5);
        const inner = i >= 12;
        const radius = (inner ? INNER : OUTER) * 100;
        const angle = (i % 12) * (Math.PI / 6);
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = inner ? "dial-num inner" : "dial-num";
        btn.dataset.value = value;
        btn.textContent = value;
        btn.style.left = `${50 + radius * Math.sin(angle)}%`;
        btn.style.top = `${50 - radius * Math.cos(angle)}%`;
        return btn;
      })
    );
  }

  function renderTime() {
    const [h, m] = inputOf(field).value.split(":");
    const current = dialMode === "hour" ? h : m;
    el("timeTitle").textContent = isEnd() ? "最晚出發" : "最早出發";
    el("timeHint").textContent = dialMode === "hour" ? "外圈上午，內圈下午" : "選擇分鐘";
    for (const [id, mode, text] of [["segHour", "hour", h], ["segMinute", "minute", m]]) {
      el(id).textContent = text;
      el(id).classList.toggle("active", dialMode === mode);
      el(id).setAttribute("aria-pressed", String(dialMode === mode));
    }

    for (const btn of el("dialNumbers").children) {
      const on = btn.dataset.value === current;
      btn.disabled = isBlocked(btn.dataset.value);
      btn.classList.toggle("selected", on);
      btn.setAttribute("aria-pressed", String(on));
    }

    const target = dialMode === "hour" ? (Number(h) % 12) * 30 : Number(m) * 6;
    handAngle += ((((target - handAngle) % 360) + 540) % 360) - 180;
    const reach = dialMode === "hour" && Number(h) >= 12 ? INNER : OUTER;
    el("dialHand").style.transform = `rotate(${handAngle}deg)`;
    el("dialHand").style.height = `${reach * 100}%`;

    const any = el("timeAny");
    any.textContent = isEnd() ? "不限，到末班車" : "不限，從首班車";
    any.classList.toggle("active", inputOf(field).value === openEnded());
  }

  function setMode(mode) {
    dialMode = mode;
    buildDial();
    renderTime();
  }

  /** 套用錶面上選到的值；早於下限的不接受，回傳是否有效。 */
  function setFromDial(value) {
    if (isBlocked(value)) return false;
    const [h, m] = inputOf(field).value.split(":");
    // 從「不限」的 23:59 改選小時時，分鐘回到整點
    setTime(dialMode === "hour" ? `${value}:${m === "59" ? "00" : m}` : `${h}:${value}`);
    return true;
  }

  /** 選完小時接著選分鐘，選完分鐘就關閉。 */
  function advance() {
    if (dialMode === "minute") {
      el("timePopover").hidePopover();
      return;
    }
    setMode("minute");
    el("dialNumbers").querySelector(".selected")?.focus({ preventScroll: true });
  }

  /** 由指標位置換算成錶面上的值：角度決定數字，離圓心遠近決定內外圈。 */
  function valueAt(e) {
    const box = el("dial").getBoundingClientRect();
    const dx = e.clientX - (box.left + box.width / 2);
    const dy = e.clientY - (box.top + box.height / 2);
    const slot = Math.round((Math.atan2(dx, -dy) * 180) / Math.PI / 30 + 12) % 12;
    if (dialMode === "minute") return pad(slot * 5);
    return pad(slot + (Math.hypot(dx, dy) < box.width * RING_SPLIT ? 12 : 0));
  }

  function setTime(value) {
    const min = floor();
    setValue(field, value < min ? min : value);
    // 最早時間改到比最晚還晚時，把最晚放寬到末班車，區間才會成立
    if (!isEnd()) {
      const end = document.querySelector(`.pick-field[data-after="${field.dataset.for}"]`);
      if (end && inputOf(end).value < value) setValue(end, "23:59");
    }
    renderTime();
  }

  /* ── 開啟與定位 ── */
  function place(pop) {
    if (window.matchMedia("(max-width: 720px)").matches) {
      pop.style.left = pop.style.top = "";
      return;
    }
    const gap = 8;
    const box = field.getBoundingClientRect();
    const { offsetWidth: w, offsetHeight: h } = pop;
    const below = box.bottom + gap;
    const top = below + h <= innerHeight - gap ? below : box.top - gap - h;
    pop.style.left = `${Math.max(gap, Math.min(box.left, innerWidth - w - gap))}px`;
    pop.style.top = `${Math.max(gap, Math.min(top, innerHeight - h - gap))}px`;
  }

  function open(btn) {
    field = btn;
    const isDate = btn.dataset.kind === "date";
    const pop = el(isDate ? "datePopover" : "timePopover");
    if (isDate) {
      month = monthOf(inputOf(btn).value);
      renderCalendar();
    } else {
      setMode("hour");
    }
    pop.showPopover();
    place(pop);
    pop.querySelector(".selected:not(:disabled)")?.focus({ preventScroll: true });
  }

  /** 方向鍵撥動指針，自動跳過不能選的值。 */
  function turnHand(e) {
    const step = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const nums = [...el("dialNumbers").children];
    let i = nums.findIndex((b) => b.classList.contains("selected"));
    if (i < 0) i = step > 0 ? -1 : 0;
    for (let n = 0; n < nums.length; n++) {
      i = (i + step + nums.length) % nums.length;
      if (setFromDial(nums[i].dataset.value)) break;
    }
    el("dialNumbers").querySelector(".selected")?.focus({ preventScroll: true });
  }

  function initDial() {
    const dial = el("dial");
    let dragging = false;
    let valid = false;

    dial.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      dragging = true;
      dial.setPointerCapture(e.pointerId);
      valid = setFromDial(valueAt(e));
      dial.classList.add("dragging");
    });
    dial.addEventListener("pointermove", (e) => {
      if (dragging) valid = setFromDial(valueAt(e)) || valid;
    });
    dial.addEventListener("pointerup", () => {
      if (!dragging) return;
      dragging = false;
      dial.classList.remove("dragging");
      if (valid) advance();
    });
    dial.addEventListener("pointercancel", () => {
      dragging = false;
      dial.classList.remove("dragging");
    });
    // 數字本身不接收滑鼠（交給錶面換算），這裡只會收到鍵盤的 Enter／空白鍵
    dial.addEventListener("click", (e) => {
      const num = e.target.closest("[data-value]");
      if (num && setFromDial(num.dataset.value)) advance();
    });
    dial.addEventListener("keydown", turnHand);
    el("segHour").addEventListener("click", () => setMode("hour"));
    el("segMinute").addEventListener("click", () => setMode("minute"));
  }

  function init() {
    document.querySelectorAll(".pick-field").forEach((btn) => {
      // 再按一次同一個欄位是關閉；瀏覽器會先自動關掉，這裡避免又打開
      let wasOpen = false;
      btn.addEventListener("pointerdown", () => {
        wasOpen = field === btn && btn.getAttribute("aria-expanded") === "true";
      });
      btn.addEventListener("click", () => {
        if (!wasOpen) open(btn);
        wasOpen = false;
      });
    });

    for (const id of ["datePopover", "timePopover"]) {
      const pop = el(id);
      pop.addEventListener("toggle", (e) => {
        field?.setAttribute("aria-expanded", String(e.newState === "open"));
      });
      // 視窗縮放或表單捲動時欄位會移動，直接關閉選單
      const close = () => pop.matches(":popover-open") && pop.hidePopover();
      window.addEventListener("resize", close);
      el("addWatchModal").querySelector(".modal-card").addEventListener("scroll", close, { passive: true });
    }

    el("calPrev").addEventListener("click", () => {
      month = addMonths(month, -1);
      renderCalendar();
    });
    el("calNext").addEventListener("click", () => {
      month = addMonths(month, 1);
      renderCalendar();
    });
    el("calDays").addEventListener("click", (e) => {
      const day = e.target.closest("[data-date]");
      if (day) pickDate(day.dataset.date);
    });
    el("calDays").addEventListener("keydown", (e) => {
      const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
      const current = document.activeElement.dataset.date;
      if (!step || !current) return;
      e.preventDefault();
      focusDay(addDays(current, step));
    });
    el("calQuick").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-offset]");
      if (btn) pickDate(taipeiDate(Number(btn.dataset.offset)));
    });

    initDial();
    el("timeAny").addEventListener("click", () => {
      setTime(openEnded());
      el("timePopover").hidePopover();
    });
    el("timeDone").addEventListener("click", () => el("timePopover").hidePopover());

    renderFields();
  }

  return { init, formatDate };
})();
