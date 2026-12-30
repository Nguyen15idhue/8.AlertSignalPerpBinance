/* Pump-Short Radar UI — vanilla JS, chỉ gọi backend /api/* và /ws/live */
(function () {
  "use strict";

  const RADAR = window.RADAR_CONFIG || {};
  const PAGE = RADAR.page || window.RADAR_PAGE || "dashboard";
  const state = {
    items: [],
    filter: "all",
    todaySymbols: new Set(),
    wsToken: "",
    ws: null,
    wsRetry: 1000,
    modalSymbol: null,
    modalInterval: "1m",
    modalSeq: 0,
    chartTimer: null,
    chartTick: 0,
    chart: null,
    chartKey: null,
    chartDataSig: null,
    chartMarkerSig: null,
    chartLastBarTime: null,
    candleSeries: null,
  };

  const $ = (id) => document.getElementById(id);
  const esc = (v) =>
    String(v === null || v === undefined ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  function num(v, digits = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
    return Number(v).toFixed(digits);
  }
  function pct(v, signed = true) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
    const n = Number(v);
    return (signed && n > 0 ? "+" : "") + n.toFixed(2) + "%";
  }
  function usd(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
    const n = Number(v);
    if (Math.abs(n) >= 1e9) return "$" + (n / 1e9).toFixed(2) + "B";
    if (Math.abs(n) >= 1e6) return "$" + (n / 1e6).toFixed(2) + "M";
    if (Math.abs(n) >= 1e3) return "$" + (n / 1e3).toFixed(1) + "k";
    return "$" + n.toFixed(2);
  }
  function price(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
    const n = Number(v);
    if (Math.abs(n) >= 1000) return n.toFixed(2);
    if (Math.abs(n) >= 1) return n.toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
    if (Math.abs(n) >= 0.01) return n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
    return n.toFixed(8).replace(/0+$/, "").replace(/\.$/, "");
  }
  function pctCell(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '<td class="muted">-</td>';
    const n = Number(v);
    const cls = n > 0 ? "up" : n < 0 ? "down" : "";
    return '<td class="' + cls + '">' + esc(pct(n)) + "</td>";
  }
  function vnTime(ms) {
    if (!ms) return "-";
    return new Date(Number(ms)).toLocaleString("vi-VN", {
      timeZone: "Asia/Ho_Chi_Minh",
      hour12: false,
    });
  }
  function vnClock() {
    return new Date().toLocaleTimeString("vi-VN", {
      timeZone: "Asia/Ho_Chi_Minh",
      hour12: false,
    });
  }
  function startOfVnDayMs() {
    const now = Date.now();
    const vn = now + 7 * 3600 * 1000;
    const midnightVn = Math.floor(vn / 86400000) * 86400000;
    return midnightVn - 7 * 3600 * 1000;
  }
  function toast(msg) {
    const el = $("toast");
    if (!el) return;
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(el._timer);
    el._timer = setTimeout(() => (el.hidden = true), 5000);
  }
  function stateClass(s) {
    const t = String(s || "");
    if (t.indexOf("PUMP") >= 0) return "state pump";
    if (t.indexOf("DÀI") >= 0) return "state long";
    if (t.indexOf("ARMED") >= 0 || t.indexOf("OPEN") >= 0) return "state armed";
    if (t.indexOf("HOT") >= 0) return "state HOT";
    if (t.indexOf("WARM") >= 0) return "state WARM";
    return "state COLD";
  }

  async function apiJson(url, opts) {
    const options = Object.assign({ credentials: "same-origin" }, opts || {});
    const method = String(options.method || "GET").toUpperCase();
    if (method !== "GET") {
      options.headers = Object.assign({ "X-Radar-Request": "web" }, options.headers || {});
    }
    const res = await fetch(url, options);
    if (!res.ok) {
      let msg = "HTTP " + res.status;
      try {
        const body = await res.json();
        if (body && body.detail) msg += ": " + body.detail;
        if (body && Array.isArray(body.errors) && body.errors.length) {
          msg += " (" + body.errors.map((e) => (e.key || "?") + ": " + (e.msg || "")).join("; ") + ")";
        }
      } catch (e) { /* body không phải JSON */ }
      throw new Error(msg);
    }
    return res.json();
  }

  /* ---------------- Status bar ---------------- */
  state.statusFailCount = 0;

  async function refreshStatus() {
    const el = $("glob-status");
    if (!el) return;
    if (state.statusBusy) { state.statusQueued = true; return; }
    state.statusBusy = true;
    try {
      // /api/healthz trả 503 khi degraded (blocked/WS stale) — vẫn đọc body để hiển thị.
      const res = await fetch("/api/healthz", { credentials: "same-origin" });
      const h = await res.json();
      const lim = (h.rate_limit && h.rate_limit.limiter) || null;
      const weight = lim ? lim.used.total + "/" + lim.budgets.total : "-";
      const blocked = h.rate_limit && h.rate_limit.remaining_s > 0;
      const parts = [
        "🕒 <b>" + esc(vnClock()) + "</b> VN",
        "Coins: <b>" + esc((state.items || []).length) + "</b>",
        '<span class="' + (h.ws_ok ? "status-ok" : "status-bad") + '">WS ' +
          (h.ws_ok ? "OK" : "STALE") + "</span>",
        "Weight: <b>" + esc(weight) + "</b>",
        "Signals hôm nay: <b>" + esc(state.todaySymbols.size) + "</b>",
        "Tin chờ: <b>" + esc(h.notify_pending) + "</b>",
      ];
      if (h.status && h.status !== "ok") {
        parts.push('<span class="status-bad">DEGRADED</span>');
      }
      if (blocked) {
        parts.push(
          '<span class="status-bad">REST BLOCKED còn ' +
            esc(num(h.rate_limit.remaining_s, 0)) + "s</span>"
        );
      } else if (h.rate_limit && h.rate_limit.error) {
        parts.push('<span class="status-bad">RATE STATE LỖI: ' + esc(h.rate_limit.error) + "</span>");
      }
      el.innerHTML = parts.join("");
      state.statusFailCount = 0;
    } catch (err) {
      // Tránh nháy "Failed to fetch" khi container/app restart 1–2 nhịp; chỉ báo lỗi khi lỗi liên tiếp.
      state.statusFailCount = (state.statusFailCount || 0) + 1;
      if (state.statusFailCount >= 3) {
        el.innerHTML = '<span class="status-bad">Health lỗi: ' + esc(err.message) + "</span>";
      }
    } finally {
      state.statusBusy = false;
      if (state.statusQueued) {
        state.statusQueued = false;
        setTimeout(refreshStatus, 150);
      }
    }
  }

  /* ---------------- WebSocket ---------------- */
  async function refreshWsToken() {
    try {
      const res = await fetch("/api/ws-token", { credentials: "same-origin" });
      if (res.ok) {
        const data = await res.json();
        if (data && data.token) state.wsToken = data.token;
      }
    } catch (e) { /* giữ token cũ; lần sau thử lại */ }
  }

  function connectWs() {
    if (!("WebSocket" in window)) return;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    let url = proto + "//" + location.host + "/ws/live";
    const qs = [];
    if (state.wsToken) qs.push("token=" + encodeURIComponent(state.wsToken));
    if (PAGE !== "dashboard") qs.push("snapshots=0");
    if (qs.length) url += "?" + qs.join("&");
    try {
      const ws = new WebSocket(url);
      state.ws = ws;
      ws.onopen = () => {
        state.wsRetry = 1000;
      };
      ws.onmessage = (ev) => {
        let msg;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        if (msg.type === "snapshot" && msg.data) {
          if (PAGE !== "dashboard") return;
          state.items = msg.data.items || [];
          scheduleLiveRender();
          updateModalLive();
        } else if (msg.type === "signal" && msg.data) {
          const sym = String(msg.data.symbol || "").toUpperCase();
          if (sym) state.todaySymbols.add(sym);
          toast("🚨 PUMP " + sym + (msg.data.alert_status ? " · " + msg.data.alert_status : ""));
          refreshStatus();
          if (PAGE === "dashboard") scheduleLiveRender();
          if (PAGE === "signals") loadSignals();
        }
      };
      ws.onclose = () => {
        state.ws = null;
        const delay = state.wsRetry;
        state.wsRetry = Math.min(30000, state.wsRetry * 2);
        setTimeout(async () => {
          await refreshWsToken();
          connectWs();
        }, delay);
      };
      ws.onerror = () => { try { ws.close(); } catch (e) {} };
    } catch (e) {
      setTimeout(connectWs, state.wsRetry);
    }
  }

  /* ---------------- Dashboard ---------------- */
  function filteredItems() {
    const items = state.items.slice();
    const f = state.filter;
    return items.filter((it) => {
      if (f === "today") return state.todaySymbols.has(it.symbol);
      if (f === "pump") return String(it.state || "").indexOf("PUMP") >= 0 || String(it.state || "").indexOf("HOT") >= 0 || String(it.state || "").indexOf("DÀI") >= 0;
      if (f === "paper") return String(it.state || "").match(/ARMED|OPEN/) !== null;
      if (f === "unknown") return it.mcap === null || it.mcap === undefined || it.mcap_source === "unknown";
      return true;
    }).sort((a, b) => Number(b.score || 0) - Number(a.score || 0));
  }

  function livePctObj(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return { text: "-", cls: "muted" };
    const n = Number(v);
    const cls = n > 0 ? "up" : n < 0 ? "down" : "";
    return { text: pct(n), cls };
  }

  function liveRowModel(it) {
    const sym = String(it.symbol || "");
    const stateText = String(it.state || "COLD");
    const isHot = stateText.indexOf("PUMP") >= 0 || stateClass(stateText).indexOf("HOT") >= 0;
    const taker = it.takerBuy5m === null || it.takerBuy5m === undefined ? "-" : (Number(it.takerBuy5m) * 100).toFixed(0) + "%";
    const m = {
      sym: sym,
      stateText: stateText,
      stateCls: stateClass(stateText),
      isHot: isHot,
      warn: !!(it.warnings && it.warnings.length),
      price: price(it.price),
      chg1m: livePctObj(it.chg1m),
      chg5m: livePctObj(it.chg5m),
      chg15m: livePctObj(it.chg15m),
      chg1h: livePctObj(it.chg1h),
      leg: it.legDurationMin === null || it.legDurationMin === undefined ? "-" : num(it.legDurationMin, 0),
      vol: it.volRatio5m === null || it.volRatio5m === undefined ? "-" : num(it.volRatio5m, 1) + "×",
      taker: taker,
      score: num(it.score, 0),
      mcap: usd(it.mcap),
      qv24: usd(it.qv24_usd),
      funding: it.funding === null || it.funding === undefined ? "-" : (Number(it.funding) * 100).toFixed(3) + "%",
      basis: it.basis === null || it.basis === undefined ? "-" : pct(it.basis),
    };
    m.sig = [
      m.sym, m.price, m.chg1m.text, m.chg1m.cls, m.chg5m.text, m.chg5m.cls,
      m.chg15m.text, m.chg15m.cls, m.chg1h.text, m.chg1h.cls, m.leg, m.vol,
      m.taker, m.score, m.stateText, m.warn ? 1 : 0, m.mcap, m.qv24, m.funding, m.basis,
    ].join("|");
    return m;
  }

  function livePctTd(p) {
    return '<td class="' + p.cls + '">' + esc(p.text) + "</td>";
  }

  function liveStateHtml(m) {
    return '<span class="' + m.stateCls + '">' + esc(m.stateText) + "</span>" + (m.warn ? ' <span class="warn">⚠</span>' : "");
  }

  function liveRowHtml(m) {
    return (
      '<tr data-symbol="' + esc(m.sym) + '" class="' + (m.isHot ? "signal-hot" : "") + '">' +
      "<td><b>" + esc(m.sym) + "</b></td>" +
      "<td>" + esc(m.price) + "</td>" +
      livePctTd(m.chg1m) + livePctTd(m.chg5m) + livePctTd(m.chg15m) + livePctTd(m.chg1h) +
      "<td>" + esc(m.leg) + "</td>" +
      "<td>" + esc(m.vol) + "</td>" +
      "<td>" + esc(m.taker) + "</td>" +
      "<td><b>" + esc(m.score) + "</b></td>" +
      "<td>" + liveStateHtml(m) + "</td>" +
      "<td>" + esc(m.mcap) + "</td>" +
      "<td>" + esc(m.qv24) + "</td>" +
      "<td>" + esc(m.funding) + "</td>" +
      "<td>" + esc(m.basis) + "</td>" +
      "</tr>"
    );
  }

  function setTdText(td, text) {
    if (td && td.textContent !== text) td.textContent = text;
  }

  function setTdPct(td, p) {
    if (!td) return;
    if (td.className !== p.cls) td.className = p.cls;
    if (td.textContent !== p.text) td.textContent = p.text;
  }

  function updateLiveRow(tr, m) {
    if (tr._sig === m.sig) return;
    tr._sig = m.sig;
    const td = tr.children;
    if (td.length < 15) return;
    if (tr.className !== (m.isHot ? "signal-hot" : "")) tr.className = m.isHot ? "signal-hot" : "";
    if (td[0].firstChild && td[0].firstChild.textContent !== m.sym) td[0].firstChild.textContent = m.sym;
    setTdText(td[1], m.price);
    setTdPct(td[2], m.chg1m);
    setTdPct(td[3], m.chg5m);
    setTdPct(td[4], m.chg15m);
    setTdPct(td[5], m.chg1h);
    setTdText(td[6], m.leg);
    setTdText(td[7], m.vol);
    setTdText(td[8], m.taker);
    if (td[9].firstChild && td[9].firstChild.textContent !== m.score) td[9].firstChild.textContent = m.score;
    if (tr._stateSig !== m.stateText + "|" + (m.warn ? 1 : 0)) {
      tr._stateSig = m.stateText + "|" + (m.warn ? 1 : 0);
      td[10].innerHTML = liveStateHtml(m);
    }
    setTdText(td[11], m.mcap);
    setTdText(td[12], m.qv24);
    setTdText(td[13], m.funding);
    setTdText(td[14], m.basis);
  }

  function rebuildLiveRows(body, models) {
    body.innerHTML = models.map((m) => liveRowHtml(m)).join("");
    const map = new Map();
    for (let i = 0; i < models.length; i += 1) {
      const tr = body.children[i];
      if (!tr) continue;
      tr._sig = models[i].sig;
      tr._stateSig = models[i].stateText + "|" + (models[i].warn ? 1 : 0);
      map.set(models[i].sym, tr);
    }
    state.liveRowMap = map;
  }

  function renderLive(forceRebuild) {
    const body = $("live-body");
    if (!body) return;
    const rows = filteredItems();
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="15" class="empty">Chưa có dữ liệu universe (đang chờ poller/WS).</td></tr>';
      state.liveOrder = "";
      state.liveRowMap = null;
      return;
    }
    const models = rows.map(liveRowModel);
    const order = models.map((m) => m.sym).join("|");
    const map = state.liveRowMap;
    if (forceRebuild || !map) {
      rebuildLiveRows(body, models);
      state.liveOrder = order;
      return;
    }
    if (state.liveOrder !== order) {
      // Danh sách/điểm đổi: giữ thứ tự DOM hiện tại, chỉ thêm/bớt/xếp lại định kỳ để không rebuild 339 dòng mỗi giây.
      const desired = new Map(models.map((m) => [m.sym, m]));
      map.forEach((tr, sym) => {
        if (!desired.has(sym)) { tr.remove(); map.delete(sym); }
      });
      for (const m of models) {
        if (!map.has(m.sym)) {
          const tmp = document.createElement("tbody");
          tmp.innerHTML = liveRowHtml(m);
          const tr = tmp.firstElementChild;
          if (tr) {
            tr._sig = m.sig;
            tr._stateSig = m.stateText + "|" + (m.warn ? 1 : 0);
            body.appendChild(tr);
            map.set(m.sym, tr);
          }
        }
      }
      state.liveOrder = order;
    }
    // Cập nhật in-place theo từng lô nhỏ (không tạo long task/layout giật cả bảng).
    const token = (state.liveRenderToken || 0) + 1;
    state.liveRenderToken = token;
    const targets = models
      .map((m) => ({ tr: map.get(m.sym), m }))
      .filter((x) => x.tr);
    let i = 0;
    const step = () => {
      if (token !== state.liveRenderToken) return;
      const end = Math.min(targets.length, i + 80);
      for (; i < end; i += 1) updateLiveRow(targets[i].tr, targets[i].m);
      if (i < targets.length) {
        if (window.requestAnimationFrame) window.requestAnimationFrame(step);
        else setTimeout(step, 16);
      }
    };
    step();
  }

  function reorderLiveRows() {
    const body = $("live-body");
    if (!body || !state.liveRowMap) return;
    const rows = filteredItems();
    const models = rows.map(liveRowModel);
    rebuildLiveRows(body, models);
    state.liveOrder = models.map((m) => m.sym).join("|");
  }

  function scheduleLiveRender(forceRebuild) {
    if (forceRebuild) state.liveForceRebuild = true;
    if (state.liveRenderPending) return;
    state.liveRenderPending = true;
    const run = () => {
      state.liveRenderPending = false;
      const force = !!state.liveForceRebuild;
      state.liveForceRebuild = false;
      renderLive(force);
    };
    if (window.requestAnimationFrame) window.requestAnimationFrame(run);
    else setTimeout(run, 50);
  }

  async function loadTodaySymbols() {
    try {
      let page = 1;
      const syms = new Set();
      while (page <= 10) {
        const data = await apiJson(
          "/api/signals?from=" + startOfVnDayMs() + "&page=" + page + "&page_size=200"
        );
        (data.items || []).forEach((s) => syms.add(s.symbol));
        if ((data.items || []).length < 200 || page * 200 >= (data.total || 0)) break;
        page += 1;
      }
      state.todaySymbols = syms;
      refreshStatus();
      if (PAGE === "dashboard" && state.filter === "today") scheduleLiveRender(true);
    } catch (e) { /* ignore */ }
  }

  function updateModalLive() {
    const el = $("modal-live");
    if (!el || !state.modalSymbol) return;
    const it = (state.items || []).find((x) => x.symbol === state.modalSymbol);
    if (!it) {
      el.textContent = "";
      return;
    }
    el.textContent = "Giá live: " + price(it.price) + " (" + pct(it.chg5m) + " 5m) · " +
      (it.state || "") + (it.live_ts ? " · " + vnTime(it.live_ts) : "");
  }

  function openModal(symbol) {
    const modal = $("chart-modal");
    if (!modal) return;
    if (state.chartTimer) { clearInterval(state.chartTimer); state.chartTimer = null; }
    state.modalSymbol = symbol;
    state.modalInterval = "1m";
    $("modal-title").textContent = symbol;
    $("modal-binance").href = "https://www.binance.com/vi/futures/" + encodeURIComponent(symbol);
    modal.hidden = false;
    modal.querySelectorAll("[data-interval]").forEach((b) =>
      b.classList.toggle("active", b.dataset.interval === "1m")
    );
    updateModalLive();
    loadChart();
    loadSignalSummary(symbol);
    state.chartTick = 0;
    state.chartTimer = setInterval(() => {
      if (modal.hidden) return;
      state.chartTick += 1;
      loadChart();
      if (state.chartTick % 2 === 0) loadSignalSummary(symbol);
    }, 5000);
  }

  function closeModal() {
    const modal = $("chart-modal");
    if (modal) modal.hidden = true;
    if (state.chartTimer) { clearInterval(state.chartTimer); state.chartTimer = null; }
    if (state.chart) { try { state.chart.remove(); } catch (e) {} }
    state.chart = null;
    state.candleSeries = null;
    state.chartKey = null;
    state.chartDataSig = null;
    state.chartMarkerSig = null;
    state.chartLastBarTime = null;
  }

  let chartLibPromise = null;

  function ensureChartLib() {
    if (window.LightweightCharts) return Promise.resolve(true);
    if (!chartLibPromise) {
      chartLibPromise = new Promise((resolve) => {
        const s = document.createElement("script");
        s.src = "/static/lightweight-charts.standalone.production.js";
        s.onload = () => resolve(!!window.LightweightCharts);
        s.onerror = () => { chartLibPromise = null; resolve(false); };
        document.head.appendChild(s);
      });
    }
    return chartLibPromise;
  }

  async function loadChart() {
    const box = $("chart");
    const errBox = $("chart-error");
    if (!box) return;
    const seq = ++state.modalSeq;
    const symbol = state.modalSymbol;
    const interval = state.modalInterval;
    const chartKey = symbol + "|" + interval;
    const libOk = await ensureChartLib();
    if (seq !== state.modalSeq) return;
    if (!libOk || !window.LightweightCharts) {
      errBox.hidden = false;
      errBox.textContent = "Không tải được thư viện biểu đồ (vendor static).";
      return;
    }
    try {
      const data = await apiJson("/api/klines?symbol=" + encodeURIComponent(symbol) + "&interval=" + interval + "&limit=240");
      if (
        seq !== state.modalSeq ||
        symbol !== state.modalSymbol ||
        interval !== state.modalInterval
      ) return;
      // Lightweight Charts hiển thị timestamp theo UTC → cộng +7h để trục hiển thị giờ VN.
      const VN_OFFSET_SEC = 7 * 3600;
      const bars = (data.items || []).map((b) => ({
        time: Math.floor(Number(b.open_time) / 1000) + VN_OFFSET_SEC,
        open: Number(b.open), high: Number(b.high), low: Number(b.low), close: Number(b.close),
      }));
      if (!bars.length) {
        if (!state.chart) {
          errBox.hidden = false;
          errBox.textContent = "Chưa có nến 1m trong DB cho symbol này.";
        }
        return;
      }
      errBox.hidden = true;
      const isNewChart = !state.chart || state.chartKey !== chartKey;
      if (isNewChart) {
        // Chỉ tạo lại chart khi đổi symbol/khung thời gian; refresh cùng chart thì setData in-place.
        box.innerHTML = "";
        if (state.chart) { try { state.chart.remove(); } catch (e) {} }
        state.chart = LightweightCharts.createChart(box, {
          layout: { background: { color: "#0e1620" }, textColor: "#8ea1b7" },
          grid: { vertLines: { color: "#1b2939" }, horzLines: { color: "#1b2939" } },
          rightPriceScale: { borderColor: "#243347" },
          timeScale: { borderColor: "#243347", timeVisible: true, secondsVisible: false },
          crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
          autoSize: true,
        });
        state.candleSeries = state.chart.addCandlestickSeries({
          upColor: "#22c55e", downColor: "#ef4444",
          borderUpColor: "#22c55e", borderDownColor: "#ef4444",
          wickUpColor: "#22c55e", wickDownColor: "#ef4444",
        });
        state.chartKey = chartKey;
        state.chartDataSig = null;
        state.chartMarkerSig = null;
      }
      const last = bars[bars.length - 1];
      const dataSig = bars.length + ":" + bars[0].time + ":" + last.time + ":" + last.close + ":" + last.high + ":" + last.low;
      const dataChanged = dataSig !== state.chartDataSig;
      if (isNewChart || dataChanged) {
        if (isNewChart) {
          state.candleSeries.setData(bars);
          state.chart.timeScale().fitContent();
        } else if (
          state.chartLastBarTime !== null &&
          last.time >= state.chartLastBarTime
        ) {
          // Nến đóng mới / nến khung lớn đang cập nhật: chỉ update nến cuối in-place,
          // tuyệt đối không setData lại toàn bộ để không reset vùng zoom/scroll.
          state.candleSeries.update(last);
        } else {
          state.candleSeries.setData(bars);
        }
        state.chartDataSig = dataSig;
        state.chartLastBarTime = last.time;
        try {
          const sigs = await apiJson("/api/signals?symbol=" + encodeURIComponent(symbol) + "&page_size=50");
          if (
            seq !== state.modalSeq ||
            symbol !== state.modalSymbol ||
            interval !== state.modalInterval ||
            state.chartKey !== chartKey ||
            !state.candleSeries
          ) return;
          const first = bars[0].time;
          const lastTime = bars[bars.length - 1].time;
          const bucketMs = interval === "15m" ? 900000 : interval === "5m" ? 300000 : 60000;
          const markers = (sigs.items || [])
            .map((s) => {
              const openRaw = Number(s.trigger_time) - 60000;
              const base = Math.floor(openRaw / bucketMs) * bucketMs;
              return { time: Math.floor(base / 1000) + VN_OFFSET_SEC, position: "aboveBar", color: "#f59e0b", shape: "arrowDown", text: "PUMP" };
            })
            .filter((m) => m.time >= first && m.time <= lastTime)
            .sort((a, b) => a.time - b.time);
          const markerSig = JSON.stringify(markers.map((m) => m.time));
          if (markerSig !== state.chartMarkerSig) {
            state.candleSeries.setMarkers(markers);
            state.chartMarkerSig = markerSig;
          }
        } catch (e) { /* marker optional */ }
      }
    } catch (e) {
      if (seq !== state.modalSeq) return;
      errBox.hidden = false;
      errBox.textContent = "Lỗi tải biểu đồ: " + e.message;
    }
  }

  async function loadSignalSummary(symbol) {
    const el = $("modal-signal");
    const paperEl = $("modal-paper");
    if (!el) return;
    const seq = state.modalSeq;
    try {
      const data = await apiJson("/api/signals?symbol=" + encodeURIComponent(symbol) + "&page_size=1");
      if (seq !== state.modalSeq || symbol !== state.modalSymbol) return;
      const s = (data.items || [])[0];
      if (!s) {
        el.textContent = "Chưa có tín hiệu trong DB.";
        paperEl.textContent = "Chưa có dữ liệu paper.";
        const extEmpty = $("modal-ext");
        if (extEmpty) extEmpty.textContent = "Chưa có tín hiệu để phân tích đa sàn.";
        return;
      }
      el.innerHTML =
        '<div class="kv">' +
        "<span>Thời gian</span><span>" + esc(vnTime(s.trigger_time)) + "</span>" +
        "<span>Giá trigger</span><span>" + esc(price(s.trigger_price)) + "</span>" +
        "<span>5m / 15m / 1h</span><span>" + esc(pct(s.chg_5m_pct)) + " / " + esc(pct(s.chg_15m_pct)) + " / " + esc(pct(s.chg_1h_pct)) + "</span>" +
        "<span>Vol × nền</span><span>" + esc(num(s.vol_ratio_5m, 1)) + "× · KL " + esc(usd(s.qv_5m)) + "</span>" +
        "<span>Taker-buy 5m</span><span>" + esc(s.taker_buy_5m === null || s.taker_buy_5m === undefined ? "-" : (Number(s.taker_buy_5m) * 100).toFixed(0) + "%") + "</span>" +
        "<span>Score</span><span>" + esc(num(s.score, 0)) + "/100</span>" +
        "<span>Leg</span><span>" + esc(s.leg_duration_min === null ? "-" : s.leg_duration_min + "'") + " · từ nền " + esc(pct(s.leg_gain_pct)) + "</span>" +
        "<span>Alert</span><span>" + esc(s.alert_status) + "</span>" +
        "<span>Outcome</span><span>" + esc(s.outcome_status) + (s.label ? " · " + esc(s.label) : "") + "</span>" +
        "</div>";
      const detail = await apiJson("/api/signals/" + s.id);
      const trades = detail.paper_trades || [];
      if (!trades.length) {
        paperEl.textContent = "Chưa có dữ liệu paper (P3).";
      } else {
        paperEl.innerHTML = trades.map((t) =>
          '<div>#' + esc(t.id) + " " + esc(t.strategy) + " · " + esc(t.status) + " · net " + esc(pct(t.pnl_pct_net)) + "</div>"
        ).join("");
      }
      if ($("modal-ext")) loadSignalContext(s.id, "modal-ext");
    } catch (e) {
      el.textContent = "Lỗi tải tín hiệu: " + e.message;
    }
  }

  function initDashboard() {
    document.querySelectorAll("#filters .chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#filters .chip").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.filter = btn.dataset.filter || "all";
        if (state.filter === "today") loadTodaySymbols();
        renderLive(true);
      });
    });
    const closeBtn = $("modal-close");
    if (closeBtn) closeBtn.addEventListener("click", closeModal);
    const modal = $("chart-modal");
    if (modal) {
      modal.addEventListener("click", (ev) => { if (ev.target === modal) closeModal(); });
      modal.querySelectorAll("[data-interval]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.modalInterval = btn.dataset.interval || "1m";
          modal.querySelectorAll("[data-interval]").forEach((b) => b.classList.toggle("active", b === btn));
          loadChart();
        });
      });
    }
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeModal(); });
    const liveBody = $("live-body");
    if (liveBody) {
      // Event delegation: 1 listener thay vì gắn lại 339 listener mỗi lần cập nhật.
      liveBody.addEventListener("click", (ev) => {
        const tr = ev.target && ev.target.closest ? ev.target.closest("tr[data-symbol]") : null;
        if (tr && tr.dataset.symbol) openModal(tr.dataset.symbol);
      });
    }
    apiJson("/api/live").then((data) => {
      state.items = data.items || [];
      renderLive(true);
      refreshStatus();
      const qs = new URLSearchParams(location.search).get("symbol");
      if (qs) openModal(String(qs).toUpperCase());
    }).catch((e) => {
      const body = $("live-body");
      if (body) body.innerHTML = '<tr><td colspan="15" class="empty">Lỗi tải /api/live: ' + esc(e.message) + "</td></tr>";
    });
    loadTodaySymbols();
    setInterval(loadTodaySymbols, 5 * 60 * 1000);
    setInterval(() => { if (!$("chart-modal") || $("chart-modal").hidden) reorderLiveRows(); }, 15000);
  }

  /* ---------------- Signals page ---------------- */
  const sigState = { page: 1, pageSize: 50, total: 0, from: "", to: "", label: "", symbol: "" };

  function vnDateToMs(dateStr, endOfDay) {
    if (!dateStr) return "";
    const parts = dateStr.split("-").map(Number);
    if (parts.length !== 3) return "";
    const ms = Date.UTC(parts[0], parts[1] - 1, parts[2], 0, 0, 0) - 7 * 3600 * 1000;
    return String(endOfDay ? ms + 86400000 - 1 : ms);
  }

  async function loadSignals() {
    const body = $("signals-body");
    if (!body) return;
    const params = new URLSearchParams();
    params.set("page", String(sigState.page));
    params.set("page_size", String(sigState.pageSize));
    if (sigState.from) params.set("from", sigState.from);
    if (sigState.to) params.set("to", sigState.to);
    if (sigState.label) params.set("label", sigState.label);
    if (sigState.symbol) params.set("symbol", sigState.symbol);
    try {
      const data = await apiJson("/api/signals?" + params.toString());
      const items = data.items || [];
      sigState.total = data.total || 0;
      const pageInfo = $("page-info");
      const maxPage = Math.max(1, Math.ceil(sigState.total / sigState.pageSize));
      if (pageInfo) pageInfo.textContent = "Trang " + sigState.page + " / " + maxPage + " · " + sigState.total + " tín hiệu";
      if (!items.length) {
        body.innerHTML = '<tr><td colspan="15" class="empty">Chưa có tín hiệu.</td></tr>';
        return;
      }
      body.innerHTML = items.map((s) => {
        const flags = s.flags || {};
        const warnings = [];
        if (flags.funding_neg) warnings.push("funding âm");
        if (flags.extended) warnings.push("extended");
        if (flags.mcap_unknown) warnings.push("mcap?");
        return (
          '<tr data-signal-id="' + esc(s.id) + '">' +
          "<td>" + esc(vnTime(s.trigger_time)) + "</td>" +
          "<td><b>" + esc(s.symbol) + "</b></td>" +
          "<td>" + esc(price(s.trigger_price)) + "</td>" +
          pctCell(s.chg_5m_pct) +
          "<td>" + esc(num(s.vol_ratio_5m, 1)) + "×</td>" +
          "<td>" + esc(s.taker_buy_5m === null || s.taker_buy_5m === undefined ? "-" : (Number(s.taker_buy_5m) * 100).toFixed(0) + "%") + "</td>" +
          "<td>" + esc(num(s.score, 0)) + "</td>" +
          "<td>" + esc(usd(s.market_cap_usd)) + "</td>" +
          "<td>" + esc(s.leg_duration_min === null ? "-" : s.leg_duration_min + "'") + "</td>" +
          "<td>" + esc(s.alert_status) + "</td>" +
          '<td class="warn">' + esc(warnings.length ? "⚠ " + warnings.join(", ") : "-") + "</td>" +
          "<td>" + esc(s.outcome_status) + "</td>" +
          "<td>" + esc(s.label || "-") + "</td>" +
          pctCell(s.peak_pct) +
          pctCell(s.max_dd_from_peak_pct) +
          "</tr>"
        );
      }).join("");
      body.querySelectorAll("tr[data-signal-id]").forEach((tr) =>
        tr.addEventListener("click", () => openSignalDetail(Number(tr.dataset.signalId)))
      );
    } catch (e) {
      body.innerHTML = '<tr><td colspan="15" class="empty">Lỗi tải tín hiệu: ' + esc(e.message) + "</td></tr>";
    }
  }

  async function openSignalDetail(id) {
    const modal = $("signal-modal");
    const box = $("signal-detail");
    if (!modal || !box) return;
    modal.hidden = false;
    box.innerHTML = '<div class="muted">Đang tải…</div>';
    try {
      const s = await apiJson("/api/signals/" + id);
      $("signal-modal-title").textContent = "#" + s.id + " · " + s.symbol + " · " + vnTime(s.trigger_time);
      const fields = [
        ["Giá trigger", price(s.trigger_price)],
        ["5m / 15m / 1h", pct(s.chg_5m_pct) + " / " + pct(s.chg_15m_pct) + " / " + pct(s.chg_1h_pct)],
        ["KL 5m", usd(s.qv_5m) + " (" + num(s.vol_ratio_5m, 1) + "× nền)"],
        ["Taker-buy 5m", s.taker_buy_5m === null || s.taker_buy_5m === undefined ? "-" : (Number(s.taker_buy_5m) * 100).toFixed(0) + "%"],
        ["Score", num(s.score, 0) + "/100"],
        ["Market cap", usd(s.market_cap_usd) + " (" + (s.flags && s.flags.mcap_unknown ? "unknown" : "known") + ")"],
        ["QV24", usd(s.qv24_usd)],
        ["Funding / Basis", (s.funding_rate === null ? "-" : (Number(s.funding_rate) * 100).toFixed(3) + "%") + " / " + pct(s.basis_pct)],
        ["Leg", (s.leg_duration_min === null ? "-" : s.leg_duration_min + "'") + " · từ nền " + pct(s.leg_gain_pct)],
        ["Alert status", s.alert_status],
        ["Outcome", s.outcome_status + (s.label ? " · " + s.label : "")],
        ["Peak / Trough", price(s.peak_price) + " @ " + (s.peak_at ? vnTime(s.peak_at) : "-") + " / " + price(s.trough_price) + " @ " + (s.trough_at ? vnTime(s.trough_at) : "-")],
        ["Max up / Max DD", pct(s.peak_pct) + " / " + pct(s.max_dd_from_peak_pct) + " · trough vs trigger " + pct(s.trough_vs_trigger_pct)],
        ["Returns 5/15/30/60/120m", [s.ret_5m_pct, s.ret_15m_pct, s.ret_30m_pct, s.ret_60m_pct, s.ret_120m_pct].map((v) => pct(v)).join(" / ")],
        ["Thời gian peak/trough (phút)", num(s.time_to_peak_min, 0) + " / " + num(s.time_to_trough_min, 0) + " · pump " + num(s.pump_duration_min, 0) + "' · dump " + num(s.dump_duration_min, 0) + "'"],
        ["Flags", s.flags && typeof s.flags === "object" ? Object.entries(s.flags).map(([k, v]) => k + "=" + (v && typeof v === "object" ? JSON.stringify(v) : String(v))).join(", ") : String(s.flags || "")],
      ];
      const info = '<div class="card"><h3>Thông tin tín hiệu</h3><div class="kv">' +
        fields.map((f) => "<span>" + esc(f[0]) + "</span><span>" + esc(f[1]) + "</span>").join("") +
        "</div></div>";
      const paper = '<div class="card"><h3>Paper trades</h3>' +
        ((s.paper_trades || []).length
          ? s.paper_trades.map((t) =>
              "<div>#" + esc(t.id) + " <b>" + esc(t.strategy) + "</b> · " + esc(t.status) +
              (t.exit_reason ? " · exit " + esc(t.exit_reason) : "") +
              " · entry " + esc(price(t.entry_ref_price)) + "→" + esc(price(t.entry_price)) +
              (t.exit_ref_price !== null && t.exit_ref_price !== undefined ? " · exit " + esc(price(t.exit_ref_price)) + "→" + esc(price(t.exit_price)) : "") +
              " · gross " + esc(pct(t.pnl_pct_gross)) + " · net " + esc(pct(t.pnl_pct_net)) +
              " · PnL " + esc(t.pnl_usd === null || t.pnl_usd === undefined ? "-" : "$" + Number(t.pnl_usd).toFixed(2)) +
              " · MFE/MAE " + esc(num(t.mfe_pct, 2)) + "%/" + esc(num(t.mae_pct, 2)) + "%" +
              " · fees " + esc(t.fees_usd === null || t.fees_usd === undefined ? "-" : "$" + Number(t.fees_usd).toFixed(3)) +
              " · funding " + esc(t.funding_usd === null || t.funding_usd === undefined ? "-" : "$" + Number(t.funding_usd).toFixed(3)) +
              "</div>"
            ).join("")
          : '<div class="muted">Chưa có paper trade nào cho signal này (hoặc engine chưa chạy).</div>') +
        "</div>";
      const ext = '<div class="card"><h3>Phân tích đa sàn</h3><div id="signal-detail-ext" class="muted">Đang tải phân tích đa sàn…</div></div>';
      box.innerHTML = info + paper + ext;
      loadSignalContext(id, "signal-detail-ext");
    } catch (e) {
      box.innerHTML = '<div class="empty">Lỗi tải chi tiết: ' + esc(e.message) + "</div>";
    }
  }

  /* ---------------- P6 Signal context tab ---------------- */
  function renderContextHtml(ctx, signalId, allowRefresh) {
    const provs = (ctx && ctx.providers) || [];
    const rm = (ctx && ctx.risk_metrics) || {};
    const det = (ctx && ctx.deterministic_risk) || {};
    const an = ctx && ctx.analysis;
    let html = "";
    if (allowRefresh) {
      html += '<div class="chips"><button class="btn" type="button" data-ctx-refresh="' + esc(signalId) + '">Làm mới phân tích (1 lần/5 phút)</button></div>';
    }
    if (!provs.length) {
      html += '<div class="muted">' + esc((ctx && ctx.note) || "Chưa đủ dữ liệu phân tích đa sàn.") + "</div>";
      const miss0 = (ctx && ctx.missing_data) || [];
      if (miss0.length) html += '<div class="chips">' + miss0.map((m) => '<span class="pill">missing: ' + esc(m) + "</span>").join("") + "</div>";
    } else {
      const badges = provs.map((p) =>
        '<span class="pill">' + esc(p.provider) + ": " + esc(p.match_status) +
        (p.stale ? " · stale" : "") + (p.cached ? " · cache" : "") + " · " + esc(vnTime(p.fetched_at)) + "</span>"
      ).join("");
      html += '<div class="chips">' + badges + "</div>";
      const venueRows = [];
      provs.forEach((p) => {
        (p.venues || []).forEach((v) => venueRows.push({
          venue: v.venue, type: v.venue_type, pair: v.pair,
          vol: v.volume_24h_usd, share: v.volume_share_pct, source: p.provider,
        }));
      });
      if (venueRows.length) {
        html += '<table class="mini-table"><thead><tr><th>Sàn</th><th>Loại</th><th>Volume 24h</th><th>Share</th><th>Nguồn</th></tr></thead><tbody>' +
          venueRows.map((r) =>
            "<tr><td><b>" + esc(r.venue) + "</b></td><td>" + esc(r.type || "-") + "</td><td>" + esc(usd(r.vol)) +
            "</td><td>" + esc(r.share === null || r.share === undefined ? "-" : Number(r.share).toFixed(1) + "%") +
            "</td><td>" + esc(r.source) + "</td></tr>"
          ).join("") + "</tbody></table>";
      }
      const poolRows = [];
      provs.forEach((p) => (p.dex_pools || []).forEach((x) => poolRows.push(x)));
      if (poolRows.length) {
        html += '<table class="mini-table"><thead><tr><th>DEX</th><th>Pair</th><th>Liquidity</th><th>Vol 24h</th><th>Giá</th></tr></thead><tbody>' +
          poolRows.slice(0, 6).map((x) =>
            "<tr><td>" + esc(x.dex) + "</td><td>" + esc(x.pair) + "</td><td>" + esc(usd(x.liquidity_usd)) +
            "</td><td>" + esc(usd(x.volume_24h_usd)) + "</td><td>" + esc(price(x.price_usd)) + "</td></tr>"
          ).join("") + "</tbody></table>";
      }
      const riskFields = [
        ["Risk tất định", (det.risk_level || "-") + " · " + (det.risk_score === null || det.risk_score === undefined ? "-" : Number(det.risk_score).toFixed(0)) + "/100"],
        ["Binance share", rm.binance_share_pct === null || rm.binance_share_pct === undefined ? "-" : Number(rm.binance_share_pct).toFixed(1) + "%"],
        ["HHI / top-1", (rm.hhi === null || rm.hhi === undefined ? "-" : Number(rm.hhi).toFixed(3)) + " / " +
          (rm.top1_venue_share_pct === null || rm.top1_venue_share_pct === undefined ? "-" : Number(rm.top1_venue_share_pct).toFixed(1) + "%")],
        ["Số sàn", rm.venues_count ?? "-"],
        ["DEX liquidity", rm.dex_liquidity_usd === null || rm.dex_liquidity_usd === undefined ? "-" : usd(rm.dex_liquidity_usd)],
        ["Turnover / lệch giá", (rm.turnover_ratio === null || rm.turnover_ratio === undefined ? "-" : Number(rm.turnover_ratio).toFixed(2)) + " / " +
          (rm.price_divergence_pct === null || rm.price_divergence_pct === undefined ? "-" : Number(rm.price_divergence_pct).toFixed(2) + "%")],
      ];
      html += '<div class="kv">' + riskFields.map((f) => "<span>" + esc(f[0]) + "</span><span>" + esc(f[1]) + "</span>").join("") + "</div>";
      const miss = (ctx && ctx.missing_data) || [];
      if (miss.length) html += '<div class="chips">' + miss.map((m) => '<span class="pill">missing: ' + esc(m) + "</span>").join("") + "</div>";
    }
    if (an) {
      const reasons = (an.reasons || []).map((r) => "<div>• " + esc((r.metric || "-") + " = " + (r.value === undefined ? "-" : r.value) + ": " + (r.interpretation || "")) + "</div>").join("");
      html += '<div class="card-mini"><b>AI brief: ' + esc(an.status) + "</b> · " + esc(an.risk_level || "-") + " · " +
        esc(an.risk_score === null || an.risk_score === undefined ? "-" : Number(an.risk_score).toFixed(0)) + "/100" +
        (an.model ? " · " + esc(an.model) : "") +
        (an.status === "FAILED" && an.raw && an.raw.ai_error ? '<div class="warn">Lỗi AI: ' + esc(an.raw.ai_error) + "</div>" : "") +
        '<div class="muted">' + esc(an.summary || "") + "</div>" + reasons +
        (an.missing_data && an.missing_data.length ? '<div class="muted">Thiếu: ' + esc(an.missing_data.join(", ")) + "</div>" : "") +
        "</div>";
    } else {
      html += '<div class="muted">Chưa có phân tích AI/rule (job signal_context chưa chạy).</div>';
    }
    return html;
  }

  function bindContextRefresh(el, signalId, allowRefresh) {
    if (!el || !allowRefresh) return;
    el.querySelectorAll("[data-ctx-refresh]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const res = await apiJson("/api/signals/" + signalId + "/context/refresh", { method: "POST" });
          el.innerHTML = renderContextHtml(res, signalId, allowRefresh);
          bindContextRefresh(el, signalId, allowRefresh);
          toast("Đã làm mới phân tích đa sàn.");
        } catch (e) {
          btn.disabled = false;
          toast("Lỗi làm mới phân tích: " + e.message);
        }
      });
    });
  }

  async function loadSignalContext(signalId, targetId) {
    const el = $(targetId);
    if (!el) return;
    try {
      const ctx = await apiJson("/api/signals/" + signalId + "/context");
      el.classList.remove("muted");
      el.innerHTML = renderContextHtml(ctx, signalId, true);
      bindContextRefresh(el, signalId, true);
    } catch (e) {
      el.innerHTML = '<div class="muted">Lỗi tải phân tích đa sàn: ' + esc(e.message) + "</div>";
    }
  }

  function initSignalsPage() {
    const form = $("signal-filters");
    if (form) {
      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        sigState.from = vnDateToMs($("filter-from").value, false);
        sigState.to = vnDateToMs($("filter-to").value, true);
        sigState.label = $("filter-label").value;
        sigState.symbol = $("filter-symbol").value.trim().toUpperCase();
        sigState.page = 1;
        loadSignals();
      });
    }
    const prev = $("prev-page"), next = $("next-page");
    if (prev) prev.addEventListener("click", () => { if (sigState.page > 1) { sigState.page--; loadSignals(); } });
    if (next) next.addEventListener("click", () => {
      const maxPage = Math.max(1, Math.ceil(sigState.total / sigState.pageSize));
      if (sigState.page < maxPage) { sigState.page++; loadSignals(); }
    });
    const modal = $("signal-modal");
    const closeBtn = $("signal-modal-close");
    if (closeBtn) closeBtn.addEventListener("click", () => { if (modal) modal.hidden = true; });
    if (modal) modal.addEventListener("click", (ev) => { if (ev.target === modal) modal.hidden = true; });
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && modal) modal.hidden = true; });
    loadSignals();
  }

  /* ---------------- Paper page ---------------- */
  const paperState = { page: 1, pageSize: 50, total: 0, strategy: "", status: "", symbol: "" };

  function cardHtml(label, value, sub) {
    return '<div class="stat-card"><div class="stat-label">' + esc(label) + '</div><div class="stat-value">' + esc(value) + '</div>' +
      (sub ? '<div class="stat-sub muted">' + esc(sub) + '</div>' : '') + '</div>';
  }

  function metricCards(summary) {
    const out = summary.outcomes || {};
    const counts = out.counts || {};
    const strats = summary.strategies || {};
    const a = strats.A_IMMEDIATE || {};
    const b = strats.B_CONFIRM || {};
    const am = a.metrics || {};
    const bm = b.metrics || {};
    const cards = [
      cardHtml("Tổng signal", summary.total_signals ?? 0, "DONE " + (out.done ?? 0) + " · INCOMPLETE " + (out.incomplete ?? 0) + " (loại khỏi tỷ lệ)"),
      cardHtml("Tỷ lệ xả (XA+VUA_LEN_VUA_XA)", out.dump_rate_pct === null || out.dump_rate_pct === undefined ? "-" : Number(out.dump_rate_pct).toFixed(1) + "%",
        "XA " + (counts.XA ?? 0) + " · BAY_TIEP " + (counts.BAY_TIEP ?? 0) + " · VUA_LEN_VUA_XA " + (counts.VUA_LEN_VUA_XA ?? 0) + " · DI_NGANG " + (counts.DI_NGANG ?? 0)),
      cardHtml("A_IMMEDIATE", am.closed_count ? Number(am.win_rate_pct).toFixed(0) + "% win" : "chưa có lệnh đóng",
        "closed " + (am.closed_count ?? 0) + " · net TB " + pct(am.avg_pnl_pct_net) + " · PnL " + (am.total_pnl_usd === undefined ? "-" : "$" + Number(am.total_pnl_usd).toFixed(2))),
      cardHtml("B_CONFIRM", b.fill_rate_pct === null || b.fill_rate_pct === undefined ? "fill -" : "fill " + Number(b.fill_rate_pct).toFixed(0) + "%",
        "vào " + (b.entered ?? 0) + " · closed " + (bm.closed_count ?? 0) + " · win " + (bm.closed_count ? Number(bm.win_rate_pct).toFixed(0) + "%" : "-") + " · net TB " + pct(bm.avg_pnl_pct_net) + " · PnL " + (bm.total_pnl_usd === undefined ? "-" : "$" + Number(bm.total_pnl_usd).toFixed(2))),
      cardHtml("Bỏ qua do cap", summary.skipped ? summary.skipped.total : 0,
        "A " + (summary.skipped ? summary.skipped.A_IMMEDIATE : 0) + " · B " + (summary.skipped ? summary.skipped.B_CONFIRM : 0)),
    ];
    return cards.join("");
  }

  async function loadPaperSummary() {
    const box = $("paper-cards");
    if (!box) return;
    const params = new URLSearchParams();
    if (paperState.strategy) params.set("strategy", paperState.strategy);
    if (paperState.symbol) params.set("symbol", paperState.symbol);
    try {
      const data = await apiJson("/api/paper/summary" + (params.toString() ? "?" + params.toString() : ""));
      box.innerHTML = metricCards(data);
    } catch (e) {
      box.innerHTML = '<div class="muted">Lỗi tải summary: ' + esc(e.message) + "</div>";
    }
  }

  async function loadPaperTrades() {
    const body = $("paper-body");
    if (!body) return;
    const params = new URLSearchParams();
    params.set("page", String(paperState.page));
    params.set("page_size", String(paperState.pageSize));
    if (paperState.strategy) params.set("strategy", paperState.strategy);
    if (paperState.status) params.set("status", paperState.status);
    if (paperState.symbol) params.set("symbol", paperState.symbol);
    try {
      const data = await apiJson("/api/paper?" + params.toString());
      const items = data.items || [];
      paperState.total = data.total || 0;
      const maxPage = Math.max(1, Math.ceil(paperState.total / paperState.pageSize));
      $("paper-page-info").textContent = "Trang " + paperState.page + " / " + maxPage + " · " + paperState.total + " trades";
      if (!items.length) {
        body.innerHTML = '<tr><td colspan="21" class="empty">Chưa có paper trade (engine chưa tạo hoặc chưa có signal).</td></tr>';
        return;
      }
      body.innerHTML = items.map((t) => {
        const trig = t.trigger_time ? vnTime(t.trigger_time) : "-";
        return (
          '<tr data-trade-id="' + esc(t.id) + '">' +
          "<td>#" + esc(t.id) + "</td>" +
          "<td>" + esc(trig) + "</td>" +
          "<td><b>" + esc(t.symbol) + "</b></td>" +
          "<td>" + esc(t.strategy) + "</td>" +
          '<td><span class="state ' + esc(String(t.status || "").toLowerCase()) + '">' + esc(t.status) + "</span></td>" +
          "<td>" + esc(t.exit_reason || "-") + "</td>" +
          "<td>" + esc(price(t.entry_ref_price)) + "</td>" +
          "<td>" + esc(price(t.entry_price)) + "</td>" +
          "<td>" + esc(price(t.stop_price)) + "</td>" +
          "<td>" + esc(price(t.tp_price)) + "</td>" +
          "<td>" + esc(price(t.exit_ref_price)) + "</td>" +
          "<td>" + esc(price(t.exit_price)) + "</td>" +
          pctCell(t.pnl_pct_gross) + pctCell(t.pnl_pct_net) +
          '<td class="' + (t.pnl_usd > 0 ? "up" : t.pnl_usd < 0 ? "down" : "") + '">' + esc(t.pnl_usd === null || t.pnl_usd === undefined ? "-" : "$" + Number(t.pnl_usd).toFixed(2)) + "</td>" +
          "<td>" + esc(t.fees_usd === null || t.fees_usd === undefined ? "-" : "$" + Number(t.fees_usd).toFixed(3)) + "</td>" +
          "<td>" + esc(t.funding_usd === null || t.funding_usd === undefined ? "-" : "$" + Number(t.funding_usd).toFixed(3)) + "</td>" +
          "<td>" + esc(num(t.mfe_pct, 2)) + "</td>" +
          "<td>" + esc(num(t.mae_pct, 2)) + "</td>" +
          "<td>" + esc(t.opened_at ? vnTime(t.opened_at) : "-") + "</td>" +
          "<td>" + esc(t.closed_at ? vnTime(t.closed_at) : "-") + "</td>" +
          "</tr>"
        );
      }).join("");
    } catch (e) {
      body.innerHTML = '<tr><td colspan="21" class="empty">Lỗi tải paper: ' + esc(e.message) + "</td></tr>";
    }
  }

  function initPaperPage() {
    const form = $("paper-filters");
    if (form) {
      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        paperState.strategy = $("paper-strategy").value;
        paperState.status = $("paper-status").value;
        paperState.symbol = $("paper-symbol").value.trim().toUpperCase();
        paperState.page = 1;
        loadPaperSummary();
        loadPaperTrades();
      });
    }
    const prev = $("paper-prev"), next = $("paper-next");
    if (prev) prev.addEventListener("click", () => { if (paperState.page > 1) { paperState.page--; loadPaperTrades(); } });
    if (next) next.addEventListener("click", () => {
      const maxPage = Math.max(1, Math.ceil(paperState.total / paperState.pageSize));
      if (paperState.page < maxPage) { paperState.page++; loadPaperTrades(); }
    });
    loadPaperSummary();
    loadPaperTrades();
  }

  /* ---------------- Stats page ---------------- */
  const statsState = { summary: null, dim: "hour" };

  function renderStatsCards(summary) {
    const box = $("stats-cards");
    if (!box) return;
    box.innerHTML = metricCards(summary);
  }

  function renderLabelBars(out) {
    const box = $("stats-labels");
    if (!box) return;
    const counts = out.counts || {};
    const rates = out.rates_pct || {};
    const labels = ["XA", "BAY_TIEP", "VUA_LEN_VUA_XA", "DI_NGANG"];
    const rows = labels.map((l) => {
      const r = rates[l];
      const width = r === null || r === undefined ? 0 : Math.max(0, Math.min(100, Number(r)));
      return '<div class="bar-row"><span class="bar-label">' + esc(l) + "</span>" +
        '<div class="bar-track"><div class="bar-fill" style="width:' + width.toFixed(1) + '%"></div></div>' +
        '<span class="bar-val">' + esc(counts[l] ?? 0) + " · " + (r === null || r === undefined ? "-" : Number(r).toFixed(1) + "%") + "</span></div>";
    }).join("");
    box.innerHTML = '<div class="muted">Tổng ' + esc(out.total_signals ?? 0) + " · DONE " + esc(out.done ?? 0) +
      " · INCOMPLETE " + esc(out.incomplete ?? 0) + " (loại khỏi mẫu số) · PENDING " + esc(out.pending ?? 0) + "</div>" + rows;
  }

  function renderCompare(summary) {
    const box = $("stats-compare");
    if (!box) return;
    const strats = summary.strategies || {};
    const rows = ["A_IMMEDIATE", "B_CONFIRM"].filter((k) => strats[k]).map((k) => {
      const s = strats[k];
      const m = s.metrics || {};
      const st = s.status_counts || {};
      return "<tr><td>" + esc(k) + "</td><td>" + esc(st.CLOSED ?? 0) + "</td><td>" + esc(st.OPEN ?? 0) + "</td><td>" + esc(st.ARMED ?? 0) +
        "</td><td>" + esc(st.EXPIRED ?? 0) + "</td><td>" + esc(st.CANCELLED ?? 0) + "</td><td>" + esc(s.entered ?? 0) +
        "</td><td>" + esc(s.fill_rate_pct === null || s.fill_rate_pct === undefined ? "-" : Number(s.fill_rate_pct).toFixed(1) + "%") +
        "</td><td>" + esc(m.closed_count ? Number(m.win_rate_pct).toFixed(1) + "%" : "-") +
        "</td><td>" + esc(pct(m.avg_pnl_pct_net)) + "</td><td>" + esc(pct(m.median_pnl_pct_net, false)) +
        "</td><td>" + esc(m.profit_factor === null || m.profit_factor === undefined ? "-" : Number(m.profit_factor).toFixed(2)) +
        "</td><td>" + esc(m.total_pnl_usd === undefined ? "-" : "$" + Number(m.total_pnl_usd).toFixed(2)) +
        "</td><td>" + esc(m.max_loss_streak ?? 0) +
        "</td><td>" + esc(m.max_drawdown_usd === undefined ? "-" : "$" + Number(m.max_drawdown_usd).toFixed(2)) +
        "</td><td>" + esc(pct(m.avg_mfe_pct, false)) + " / " + esc(pct(m.avg_mae_pct, false)) +
        "</td><td>" + esc((m.exit_reasons && m.exit_reasons.TP) ?? 0) + "/" + esc((m.exit_reasons && m.exit_reasons.SL) ?? 0) + "/" + esc((m.exit_reasons && m.exit_reasons.TIME) ?? 0) +
        "</td><td>" + esc(s.skipped ?? 0) + "</td></tr>";
    }).join("");
    const slipRows = [];
    ["A_IMMEDIATE", "B_CONFIRM"].forEach((k) => {
      (summary.slippage_sensitivity?.[k] || []).forEach((r) => {
        slipRows.push("<tr><td>" + esc(k) + "</td><td>" + esc(Number(r.slippage_pct).toFixed(2)) + "%</td><td>" + esc(r.trades) +
          "</td><td>" + esc(signedCell(r.avg_pnl_pct_net)) + "</td><td>" + esc(r.total_pnl_usd === null || r.total_pnl_usd === undefined ? "-" : "$" + Number(r.total_pnl_usd).toFixed(2)) + "</td></tr>");
      });
    });
    box.innerHTML =
      '<div class="table-wrap short"><table><thead><tr><th>Strategy</th><th>CLOSED</th><th>OPEN</th><th>ARMED</th><th>EXPIRED</th><th>CANCELLED</th><th>Entered</th><th>Fill rate</th><th>Win rate</th><th>Net TB</th><th>Median</th><th>PF</th><th>Tổng PnL$</th><th>Chuỗi lỗ max</th><th>DD max$</th><th>MFE/MAE TB</th><th>TP/SL/TIME</th><th>Skipped</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="18" class="empty">Chưa có dữ liệu trade.</td></tr>') + "</tbody></table></div>" +
      '<h3 class="pad-top">Độ nhạy slippage (xấp xỉ từ ref prices, không chạy lại state machine)</h3>' +
      '<div class="table-wrap short"><table><thead><tr><th>Strategy</th><th>Slippage/chiều</th><th>Trades</th><th>Net TB</th><th>Tổng PnL$</th></tr></thead><tbody>' +
      (slipRows.join("") || '<tr><td colspan="5" class="empty">Chưa có trade CLOSED.</td></tr>') + "</tbody></table></div>";
  }

  function renderNearMiss(data) {
    const box = $("stats-nearmiss");
    if (!box) return;
    const entries = Object.entries(data.by_condition || {});
    box.innerHTML = '<div class="muted">Tổng near-miss: <b>' + esc(data.total ?? 0) + "</b> (chỉ ghi nhận, không alert/paper/win rate)</div>" +
      (entries.length
        ? '<div class="chips">' + entries.map(([k, v]) => '<span class="pill">' + esc(k) + ": <b>" + esc(v) + "</b></span>").join("") + "</div>"
        : '<div class="muted">Chưa có near-miss.</div>');
  }

  function renderBreakdown(data) {
    const body = $("stats-breakdown-body");
    if (!body) return;
    const dim = statsState.dim;
    const rows = (data.dimensions || {})[dim] || [];
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="15" class="empty">Chưa có dữ liệu cho chiều này.</td></tr>';
      return;
    }
    body.innerHTML = rows.map((r) => {
      const o = r.outcomes || {};
      const c = o.counts || {};
      const a = (r.strategies || {}).A_IMMEDIATE || {};
      const b = (r.strategies || {}).B_CONFIRM || {};
      return "<tr><td><b>" + esc(r.bucket) + "</b></td><td>" + esc(r.signals) + "</td><td>" + esc(o.done ?? 0) +
        "</td><td>" + esc(c.XA ?? 0) + "</td><td>" + esc(c.BAY_TIEP ?? 0) + "</td><td>" + esc(c.VUA_LEN_VUA_XA ?? 0) + "</td><td>" + esc(c.DI_NGANG ?? 0) +
        "</td><td>" + esc(a.closed_count ?? 0) + "</td><td>" + esc(a.win_rate_pct === null || a.win_rate_pct === undefined ? "-" : Number(a.win_rate_pct).toFixed(0) + "%") +
        "</td><td>" + esc(pct(a.avg_pnl_pct_net)) + "</td><td>" + esc(a.total_pnl_usd === undefined ? "-" : "$" + Number(a.total_pnl_usd).toFixed(2)) +
        "</td><td>" + esc(b.closed_count ?? 0) + "</td><td>" + esc(b.win_rate_pct === null || b.win_rate_pct === undefined ? "-" : Number(b.win_rate_pct).toFixed(0) + "%") +
        "</td><td>" + esc(pct(b.avg_pnl_pct_net)) + "</td><td>" + esc(b.total_pnl_usd === undefined ? "-" : "$" + Number(b.total_pnl_usd).toFixed(2)) + "</td></tr>";
    }).join("");
  }

  async function loadStats() {
    try {
      const [summary, bd, nm] = await Promise.all([
        apiJson("/api/paper/summary"),
        apiJson("/api/stats/breakdown?dim=" + encodeURIComponent(statsState.dim)),
        apiJson("/api/stats/near-misses"),
      ]);
      statsState.summary = summary;
      renderStatsCards(summary);
      renderLabelBars(summary.outcomes || {});
      renderCompare(summary);
      renderBreakdown(bd);
      renderNearMiss(nm);
    } catch (e) {
      toast("Lỗi tải stats: " + e.message);
    }
  }

  function initStatsPage() {
    const dimSel = $("stats-dim");
    if (dimSel) {
      dimSel.addEventListener("change", async () => {
        statsState.dim = dimSel.value;
        try {
          renderBreakdown(await apiJson("/api/stats/breakdown?dim=" + encodeURIComponent(statsState.dim)));
        } catch (e) { toast("Lỗi breakdown: " + e.message); }
      });
    }
    const btn = $("recompute-labels");
    if (btn) {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const res = await apiJson("/api/outcomes/recompute-labels", { method: "POST" });
          toast("Đã tính lại nhãn: " + (res.changed ?? 0) + " signal DONE thay đổi");
          await loadStats();
        } catch (e) {
          toast("Lỗi tính lại nhãn: " + e.message);
        } finally {
          btn.disabled = false;
        }
      });
    }
    loadStats();
  }

  /* ---------------- Settings page ---------------- */
  const settingsState = { data: null };

  function renderHealth(h) {
    const box = $("settings-health");
    if (!box) return;
    const rl = h.rate_limit || {};
    const lim = rl.limiter || {};
    const used = lim.used || {};
    const budgets = lim.budgets || {};
    const parts = [
      '<span class="' + (h.status === "ok" ? "status-ok" : "status-bad") + '">Status: <b>' + esc(h.status || "-") + "</b></span>",
      "DB: <b>" + (h.db && h.db.ok ? "OK" : "LỖI") + "</b>",
      "WS: <b>" + (h.ws_ok ? "OK" : "STALE") + "</b> (age " + esc(h.ws_age_s ?? "-") + "s)",
      "Poller: <b>" + esc(h.poller || "-") + "</b>",
      "Tin chờ: <b>" + esc(h.notify_pending ?? "-") + "</b>",
      "Weight: <b>" + esc(used.prod ?? 0) + "/" + esc(budgets.prod ?? "-") + " prod</b>, " +
        esc(used.reserve ?? 0) + "/" + esc(budgets.reserve ?? "-") + " reserve, " +
        esc(used.adhoc ?? 0) + "/" + esc(budgets.adhoc ?? "-") + " adhoc",
      "blocked_until: <b>" + esc(rl.blocked_until_ms ? vnTime(rl.blocked_until_ms) + " (còn " + esc(rl.remaining_s) + "s)" : "-") + "</b>",
      "ramp_until: <b>" + esc(rl.ramp_until_ms ? vnTime(rl.ramp_until_ms) : "-") + "</b>",
      "ban_count: <b>" + esc(rl.ban_count ?? 0) + "</b>",
    ];
    box.innerHTML = parts.join(" · ");
  }

  function fieldInput(key, meta) {
    const t = meta.type || "str";
    const c = meta.constraints || {};
    const attrs = [];
    if (c.min_length !== undefined) attrs.push('minlength="' + esc(c.min_length) + '"');
    if (c.max_length !== undefined) attrs.push('maxlength="' + esc(c.max_length) + '"');
    if (t === "bool") {
      return '<label class="field"><span>' + esc(key) + '</span><input type="checkbox" data-key="' + esc(key) + '" data-type="bool"' + (meta.value ? " checked" : "") + "></label>";
    }
    if (t === "int" || t === "float") {
      if (c.ge !== undefined) attrs.push('min="' + esc(c.ge) + '"');
      if (c.gt !== undefined) attrs.push('min="' + esc(c.gt) + '"');
      if (c.le !== undefined) attrs.push('max="' + esc(c.le) + '"');
      if (c.lt !== undefined) attrs.push('max="' + esc(c.lt) + '"');
      attrs.push('step="' + (t === "int" ? "1" : "any") + '"');
      return '<label class="field"><span>' + esc(key) + '</span><input type="number" data-key="' + esc(key) + '" data-type="' + esc(t) + '" value="' + esc(meta.value ?? "") + '" ' + attrs.join(" ") + "></label>";
    }
    if (c.pattern) attrs.push('pattern="' + esc(c.pattern) + '"');
    return '<label class="field"><span>' + esc(key) + '</span><input type="text" data-key="' + esc(key) + '" data-type="str" value="' + esc(meta.value ?? "") + '" ' + attrs.join(" ") + "></label>";
  }

  function renderSettingsForm(data) {
    const form = $("settings-form");
    const imm = $("settings-immutable");
    if (!form) return;
    const editable = data.editable || {};
    const keys = Object.keys(editable).sort();
    form.innerHTML = keys.map((k) => fieldInput(k, editable[k])).join("");
    if (imm) {
      imm.innerHTML = (data.immutable || []).map((it) =>
        "<div><code>" + esc(it.env_key) + "</code> = <b>" + esc(it.value) + "</b></div>"
      ).join("");
    }
  }

  async function loadSettings() {
    try {
      const data = await apiJson("/api/settings");
      settingsState.data = data;
      renderSettingsForm(data);
    } catch (e) {
      toast("Lỗi tải settings: " + e.message);
    }
    try {
      const res = await fetch("/api/healthz", { credentials: "same-origin" });
      const h = await res.json();
      renderHealth(h);
    } catch (e) {
      const box = $("settings-health");
      if (box) box.textContent = "Lỗi tải health: " + e.message;
    }
  }

  async function saveSettings() {
    const data = settingsState.data;
    if (!data) return;
    const updates = {};
    document.querySelectorAll("#settings-form [data-key]").forEach((el) => {
      const key = el.dataset.key;
      const type = el.dataset.type;
      const original = (data.editable[key] || {}).value;
      let value;
      if (type === "bool") value = !!el.checked;
      else if (type === "int") {
        if (el.value.trim() === "") return;
        value = parseInt(el.value, 10);
      } else if (type === "float") {
        if (el.value.trim() === "") return;
        value = Number(el.value);
      } else value = el.value;
      if (typeof value === "number" && Number.isNaN(value)) return;
      if (value !== original) updates[key] = value;
    });
    if (!Object.keys(updates).length) {
      toast("Không có thay đổi để lưu.");
      return;
    }
    try {
      const res = await apiJson("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updates),
      });
      toast("Đã lưu " + (res.updated_keys || []).length + " tham số" + (res.changed ? " (đã áp dụng)" : ""));
      await loadSettings();
    } catch (e) {
      toast("Lỗi lưu settings: " + e.message);
    }
  }

  function initSettingsPage() {
    const reload = $("settings-reload");
    if (reload) reload.addEventListener("click", loadSettings);
    const save = $("settings-save");
    if (save) save.addEventListener("click", saveSettings);
    const form = $("settings-form");
    if (form) form.addEventListener("submit", (ev) => { ev.preventDefault(); saveSettings(); });
    const tgBtn = $("settings-tg-test");
    if (tgBtn) {
      tgBtn.addEventListener("click", async () => {
        try {
          const res = await apiJson("/api/telegram/test", { method: "POST" });
          toast("Đã xếp hàng tin Telegram test: " + (res.dedupe_key || "OK"));
        } catch (e) {
          toast("Lỗi gửi Telegram test: " + e.message);
        }
      });
    }
    loadSettings();
  }

  function signedCell(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
    return (Number(v) > 0 ? "+" : "") + Number(v).toFixed(2) + "%";
  }

  /* ---------------- My Account page ---------------- */
  const accountState = { page: 1, pageSize: 50, total: 0, symbol: "" };

  async function loadAccountSummary() {
    const cards = $("account-cards");
    const posBody = $("account-positions");
    const ordBody = $("account-orders");
    if (!cards) return;
    try {
      const s = await apiJson("/api/account/summary");
      const c = s.counts || {};
      cards.innerHTML = [
        cardHtml("Đồng bộ lúc", s.synced_at ? vnTime(s.synced_at) : "-", s.last_error ? "Lỗi gần nhất: " + s.last_error : "read-only"),
        cardHtml("Số dư khác 0", c.balances ?? 0, ""),
        cardHtml("Vị thế mở", c.positions ?? 0, ""),
        cardHtml("Lệnh mở", c.open_orders ?? 0, ""),
        cardHtml("Fill đã lưu", c.trades_saved ?? 0, ""),
      ].join("");
      const balances = s.balances || [];
      cards.innerHTML += '<div class="stat-card"><div class="stat-label">Số dư</div>' +
        (balances.length
          ? balances.slice(0, 8).map((b) => "<div>" + esc(b.asset) + ": <b>" + esc(num(b.balance, 4)) + "</b> (khả dụng " + esc(num(b.available_balance, 4)) + ")</div>").join("")
          : '<div class="muted">Không có số dư khác 0.</div>') + "</div>";
      const positions = s.positions || [];
      posBody.innerHTML = positions.length
        ? positions.map((p) =>
            "<tr><td><b>" + esc(p.symbol) + "</b></td><td>" + esc(p.position_side) + "</td><td>" + esc(price(p.position_amt)) +
            "</td><td>" + esc(price(p.entry_price)) + "</td><td>" + esc(price(p.mark_price)) +
            '</td><td class="' + (p.unrealized_pnl > 0 ? "up" : p.unrealized_pnl < 0 ? "down" : "") + '">' + esc(p.unrealized_pnl === null ? "-" : "$" + Number(p.unrealized_pnl).toFixed(2)) +
            "</td><td>" + esc(price(p.liquidation_price)) + "</td></tr>"
          ).join("")
        : '<tr><td colspan="7" class="empty">Không có vị thế mở.</td></tr>';
      const orders = s.open_orders || [];
      ordBody.innerHTML = orders.length
        ? orders.map((o) =>
            "<tr><td>" + esc(o.time ? vnTime(o.time) : "-") + "</td><td>" + esc(o.symbol) + "</td><td>" + esc(o.side) +
            "</td><td>" + esc(o.type) + "</td><td>" + esc(price(o.price)) + "</td><td>" + esc(num(o.orig_qty, 4)) +
            "</td><td>" + esc(num(o.executed_qty, 4)) + "</td><td>" + esc(o.status) + "</td></tr>"
          ).join("")
        : '<tr><td colspan="8" class="empty">Không có lệnh mở.</td></tr>';
    } catch (e) {
      cards.innerHTML = '<div class="muted">Lỗi tải tài khoản: ' + esc(e.message) + "</div>";
    }
  }

  async function loadAccountTrades() {
    const body = $("account-trades");
    if (!body) return;
    const params = new URLSearchParams();
    params.set("page", String(accountState.page));
    params.set("page_size", String(accountState.pageSize));
    if (accountState.symbol) params.set("symbol", accountState.symbol);
    try {
      const data = await apiJson("/api/account/trades?" + params.toString());
      const items = data.items || [];
      accountState.total = data.total || 0;
      const maxPage = Math.max(1, Math.ceil(accountState.total / accountState.pageSize));
      $("account-page-info").textContent = "Trang " + accountState.page + " / " + maxPage + " · " + accountState.total + " fills";
      body.innerHTML = items.length
        ? items.map((t) =>
            "<tr><td>" + esc(t.time ? vnTime(t.time) : "-") + "</td><td><b>" + esc(t.symbol) + "</b></td><td>" + esc(t.side || "-") +
            "</td><td>" + esc(price(t.price)) + "</td><td>" + esc(num(t.qty, 6)) + "</td><td>" + esc(num(t.quote_qty, 2)) +
            "</td><td>" + esc(t.realized_pnl === null || t.realized_pnl === undefined ? "-" : "$" + Number(t.realized_pnl).toFixed(3)) +
            "</td><td>" + esc(t.commission === null || t.commission === undefined ? "-" : num(t.commission, 4)) +
            "</td><td>" + esc(t.trade_id) + "</td></tr>"
          ).join("")
        : '<tr><td colspan="9" class="empty">Chưa có fill thật trong my_trades.</td></tr>';
    } catch (e) {
      body.innerHTML = '<tr><td colspan="9" class="empty">Lỗi tải fills: ' + esc(e.message) + "</td></tr>";
    }
  }

  function initAccountPage() {
    const refresh = $("account-refresh");
    if (refresh) refresh.addEventListener("click", () => { loadAccountSummary(); loadAccountTrades(); });
    const form = $("account-trade-filters");
    if (form) form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      accountState.symbol = $("account-trade-symbol").value.trim().toUpperCase();
      accountState.page = 1;
      loadAccountTrades();
    });
    const prev = $("account-prev"), next = $("account-next");
    if (prev) prev.addEventListener("click", () => { if (accountState.page > 1) { accountState.page--; loadAccountTrades(); } });
    if (next) next.addEventListener("click", () => {
      const maxPage = Math.max(1, Math.ceil(accountState.total / accountState.pageSize));
      if (accountState.page < maxPage) { accountState.page++; loadAccountTrades(); }
    });
    loadAccountSummary();
    loadAccountTrades();
  }

  /* ---------------- AI Chat page (P6) ---------------- */
  const chatState = {
    sessions: [],
    sessionId: null,
    title: "",
    messages: [],
    sending: false,
    abort: null,
    suggestions: [
      "Coin nào đang có tín hiệu gần đây? Tóm tắt nhanh kèm nguồn.",
      "Lịch sử pump/dump của INITUSDT 30 ngày qua thế nào?",
      "Paper A/B gần đây đang thế nào? Nhận định nên/không nên vào lệnh.",
    ],
  };

  function chatCitationsHtml(cits) {
    if (!cits || !cits.length) return "";
    const items = cits.map((c) => {
      const source = esc(c.source || c.provider || "nguồn");
      const detail = esc(c.title || c.detail || "");
      if (c.url && /^https?:\/\//i.test(String(c.url))) {
        return '<div>• ' + source + ': <a href="' + esc(c.url) + '" target="_blank" rel="noopener noreferrer">' + (detail || esc(c.url)) + "</a>" +
          (c.fetched_at ? " <span class=\"muted\">(" + esc(vnTime(c.fetched_at)) + ")</span>" : "") + "</div>";
      }
      return "<div>• " + source + (detail ? ": " + detail : "") +
        (c.fetched_at ? " <span class=\"muted\">(" + esc(vnTime(c.fetched_at)) + ")</span>" : "") + "</div>";
    }).join("");
    return '<div class="chat-citations">Nguồn:<br>' + items + "</div>";
  }

  function mdInline(escapedText) {
    let s = escapedText;
    s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/__([^_]+)__/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return s;
  }

  function mdToHtml(rawText) {
    let escaped = esc(rawText || "");
    const blocks = [];
    escaped = escaped.replace(/```([\s\S]*?)```/g, (m, code) => {
      blocks.push("<pre><code>" + code.trim() + "</code></pre>");
      return "@@CODE" + (blocks.length - 1) + "@@";
    });
    const lines = escaped.split("\n");
    const out = [];
    let listType = null;
    let listItems = [];
    const flushList = () => {
      if (!listType) return;
      out.push("<" + listType + ">" + listItems.map((x) => "<li>" + mdInline(x) + "</li>").join("") + "</" + listType + ">");
      listType = null;
      listItems = [];
    };
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      const codeMatch = line.trim().match(/^@@CODE(\d+)@@$/);
      if (codeMatch) {
        flushList();
        out.push(blocks[Number(codeMatch[1])] || "");
        i += 1;
        continue;
      }
      // Bảng Markdown: header | --- | rows
      if (line.includes("|") && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
        flushList();
        const splitRow = (r) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
        const head = splitRow(line);
        let j = i + 2;
        const rows = [];
        while (j < lines.length && lines[j].includes("|") && lines[j].trim() !== "") {
          rows.push(splitRow(lines[j]));
          j += 1;
        }
        out.push(
          '<div class="md-table-wrap"><table><thead><tr>' +
          head.map((h) => "<th>" + mdInline(h) + "</th>").join("") +
          "</tr></thead><tbody>" +
          rows.map((r) => "<tr>" + r.map((c) => "<td>" + mdInline(c) + "</td>").join("") + "</tr>").join("") +
          "</tbody></table></div>"
        );
        i = j;
        continue;
      }
      const heading = line.match(/^\s*(#{1,6})\s+(.*)$/);
      if (heading) {
        flushList();
        const tag = heading[1].length <= 2 ? "h4" : "h5";
        out.push("<" + tag + ">" + mdInline(heading[2]) + "</" + tag + ">");
        i += 1;
        continue;
      }
      if (/^\s*---+\s*$/.test(line) || /^\s*(\*\s*){3,}$/.test(line)) {
        flushList();
        out.push("<hr>");
        i += 1;
        continue;
      }
      if (/^\s*>\s?/.test(line)) {
        flushList();
        const quote = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          quote.push(lines[i].replace(/^\s*>\s?/, ""));
          i += 1;
        }
        out.push("<blockquote>" + quote.map(mdInline).join("<br>") + "</blockquote>");
        continue;
      }
      const ul = line.match(/^\s*[-*+]\s+(.*)$/);
      const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ul || ol) {
        const wanted = ul ? "ul" : "ol";
        if (listType && listType !== wanted) flushList();
        listType = wanted;
        listItems.push((ul || ol)[1]);
        i += 1;
        continue;
      }
      flushList();
      if (line.trim() === "") {
        i += 1;
        continue;
      }
      const para = [line];
      i += 1;
      while (
        i < lines.length &&
        lines[i].trim() !== "" &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+[.)]\s+/.test(lines[i]) &&
        !/^\s*#{1,6}\s+/.test(lines[i]) &&
        !/^@@CODE\d+@@$/.test(lines[i].trim()) &&
        !(lines[i].includes("|") && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1]))
      ) {
        para.push(lines[i]);
        i += 1;
      }
      out.push("<p>" + para.map(mdInline).join("<br>") + "</p>");
    }
    flushList();
    return out.join("\n").replace(/@@CODE(\d+)@@/g, (m, idx) => blocks[Number(idx)] || "");
  }

  function chatMessageHtml(m) {
    const cls = m.role === "user" ? "user" : (m.error ? "assistant error" : "assistant");
    let html = '<div class="chat-msg ' + cls + '">';
    const tools = (m.toolEvents || []).map((t) =>
      '<div class="chat-tool ' + (t.pending ? "" : (t.ok ? "ok" : "fail")) + '">' +
      (t.pending ? "⏳ " : (t.ok ? "✓ " : "✗ ")) + esc(t.name || "tool") +
      (t.summary ? " · " + esc(t.summary) : (t.pending ? " · đang chạy…" : "")) + "</div>"
    ).join("");
    html += tools;
    const text = m.content || "";
    html += '<div class="msg-text">' + (text ? mdToHtml(text) : (m.streaming ? '<span class="muted">Đang trả lời…</span>' : "")) + "</div>";
    if (m.role === "assistant" && !m.streaming) {
      const meta = [];
      if (m.model) meta.push(m.model);
      if (m.created_at) meta.push(vnTime(m.created_at));
      if (meta.length) html += '<div class="meta">' + esc(meta.join(" · ")) + "</div>";
    }
    html += chatCitationsHtml(m.citations);
    html += "</div>";
    return html;
  }

  function renderChatMessages() {
    const box = $("chat-messages");
    if (!box) return;
    if (!chatState.messages.length) {
      box.innerHTML = '<div class="empty">Hỏi bất cứ điều gì về dữ liệu hệ thống hoặc thị trường…</div>';
      return;
    }
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
    box.innerHTML = chatState.messages.map(chatMessageHtml).join("");
    if (nearBottom) box.scrollTop = box.scrollHeight;
  }

  function renderChatSessions() {
    const box = $("chat-sessions");
    if (!box) return;
    if (!chatState.sessions.length) {
      box.innerHTML = '<div class="muted">Chưa có cuộc trò chuyện.</div>';
      return;
    }
    box.innerHTML = chatState.sessions.map((s) =>
      '<div class="chat-session-item' + (s.id === chatState.sessionId ? " active" : "") + '" data-session-id="' + esc(s.id) + '">' +
      '<span class="stitle" title="' + esc(s.title) + '">' + esc(s.title) + "</span>" +
      '<button class="sdel" type="button" data-del-session="' + esc(s.id) + '" title="Xóa">✕</button></div>'
    ).join("");
    box.querySelectorAll(".chat-session-item").forEach((el) => {
      el.addEventListener("click", (ev) => {
        if (ev.target && ev.target.dataset && ev.target.dataset.delSession) return;
        selectChatSession(Number(el.dataset.sessionId));
      });
    });
    box.querySelectorAll("[data-del-session]").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const id = Number(btn.dataset.delSession);
        try {
          await apiJson("/api/chat/sessions/" + id, { method: "DELETE" });
          if (chatState.sessionId === id) { chatState.sessionId = null; chatState.messages = []; renderChatMessages(); $("chat-title").textContent = "AI Chat"; }
          await loadChatSessions();
        } catch (e) { toast("Lỗi xóa phiên: " + e.message); }
      });
    });
  }

  async function loadChatSessions() {
    try {
      const data = await apiJson("/api/chat/sessions");
      chatState.sessions = data.items || [];
      renderChatSessions();
    } catch (e) {
      const box = $("chat-sessions");
      if (box) box.innerHTML = '<div class="muted">Lỗi tải phiên: ' + esc(e.message) + "</div>";
    }
  }

  async function createChatSession() {
    const data = await apiJson("/api/chat/sessions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
    chatState.sessionId = data.id;
    chatState.title = data.title;
    chatState.messages = [];
    $("chat-title").textContent = data.title;
    $("chat-model").textContent = data.model || "";
    renderChatMessages();
    await loadChatSessions();
    return data;
  }

  async function selectChatSession(id) {
    if (chatState.sending) { toast("Đang có câu trả lời, hãy đợi hoặc bấm Dừng."); return; }
    try {
      const data = await apiJson("/api/chat/sessions/" + id + "/messages");
      chatState.sessionId = id;
      chatState.messages = (data.items || []).map((m) => ({
        id: m.id, role: m.role, content: m.content || "", citations: m.citations || [],
        model: m.model, created_at: m.created_at, toolEvents: (m.tool_calls || []).map((t) => ({ name: t.name, ok: t.ok !== false, summary: "" })),
      }));
      const s = chatState.sessions.find((x) => x.id === id);
      chatState.title = s ? s.title : "AI Chat";
      $("chat-title").textContent = chatState.title;
      $("chat-model").textContent = s && s.model ? s.model : "";
      renderChatSessions();
      renderChatMessages();
    } catch (e) { toast("Lỗi tải tin nhắn: " + e.message); }
  }

  async function sendChatMessage(rawText) {
    const text = String(rawText || "").trim();
    if (!text || chatState.sending) return;
    try {
      if (!chatState.sessionId) await createChatSession();
      const sid = chatState.sessionId;
      const input = $("chat-input");
      if (input) input.value = "";
      chatState.messages.push({ role: "user", content: text, citations: [] });
      const assistant = { role: "assistant", content: "", citations: [], toolEvents: [], streaming: true, created_at: Date.now() };
      chatState.messages.push(assistant);
      renderChatMessages();
      chatState.sending = true;
      $("chat-stop").disabled = false;
      const formBtn = document.querySelector("#chat-form button[type=submit]");
      if (formBtn) formBtn.disabled = true;
      chatState.abort = new AbortController();
      const res = await fetch("/api/chat/sessions/" + sid + "/messages", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Radar-Request": "web", "Accept": "text/event-stream" },
        body: JSON.stringify({ content: text }),
        signal: chatState.abort.signal,
      });
      if (!res.ok) {
        let msg = "HTTP " + res.status;
        try { const b = await res.json(); if (b.detail) msg += ": " + b.detail; } catch (e) {}
        throw new Error(msg);
      }
      const applySseBlock = (block) => {
        const dataLines = block.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trim());
        if (!dataLines.length) return;
        let ev;
        try { ev = JSON.parse(dataLines.join("\n")); } catch (e) { return; }
        if (ev.type === "delta") {
          assistant.content += ev.text || "";
          renderChatMessages();
        } else if (ev.type === "tool_start") {
          assistant.toolEvents.push({ name: ev.name, pending: true, summary: "" });
          renderChatMessages();
        } else if (ev.type === "tool_end") {
          const t = assistant.toolEvents.find((x) => x.pending && x.name === ev.name) || assistant.toolEvents[assistant.toolEvents.length - 1];
          if (t) { t.pending = false; t.ok = !!ev.ok; t.summary = ev.summary || ""; }
          renderChatMessages();
        } else if (ev.type === "citations") {
          assistant.citations = ev.citations || [];
          renderChatMessages();
        } else if (ev.type === "error") {
          assistant.error = true;
          assistant.content = (assistant.content ? assistant.content + "\n" : "") + "Lỗi AI Chat: " + (ev.detail || "unknown");
          assistant.streaming = false;
          renderChatMessages();
        } else if (ev.type === "done") {
          assistant.streaming = false;
          if (ev.model) assistant.model = ev.model;
          renderChatMessages();
        }
      };
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        let sep;
        while ((sep = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, sep);
          buffer = buffer.slice(sep + 2);
          applySseBlock(block);
        }
      }
      buffer += decoder.decode();
      if (buffer.trim()) applySseBlock(buffer);
      assistant.streaming = false;
      renderChatMessages();
      await loadChatSessions();
    } catch (e) {
      const last = chatState.messages[chatState.messages.length - 1];
      if (e && e.name === "AbortError") {
        if (last && last.role === "assistant") { last.streaming = false; last.content += (last.content ? "\n" : "") + "(Đã dừng)"; }
        renderChatMessages();
      } else {
        toast("Lỗi gửi AI Chat: " + e.message);
        if (last && last.role === "assistant" && last.streaming) {
          last.streaming = false; last.error = true; last.content = "Lỗi: " + e.message; renderChatMessages();
        }
      }
    } finally {
      chatState.sending = false;
      chatState.abort = null;
      $("chat-stop").disabled = true;
      const formBtn = document.querySelector("#chat-form button[type=submit]");
      if (formBtn) formBtn.disabled = false;
    }
  }

  function initChatPage() {
    const box = $("chat-suggest");
    if (box) {
      box.innerHTML = chatState.suggestions.map((s) => '<button class="chip" type="button" data-suggest="' + esc(s) + '">' + esc(s) + "</button>").join("");
      box.querySelectorAll("[data-suggest]").forEach((btn) => btn.addEventListener("click", () => sendChatMessage(btn.dataset.suggest)));
    }
    const newBtn = $("chat-new");
    if (newBtn) newBtn.addEventListener("click", async () => {
      if (chatState.sending) { toast("Đang trả lời, hãy đợi hoặc bấm Dừng."); return; }
      try { await createChatSession(); } catch (e) { toast("Lỗi tạo phiên: " + e.message); }
    });
    const form = $("chat-form");
    if (form) form.addEventListener("submit", (ev) => { ev.preventDefault(); sendChatMessage($("chat-input").value); });
    const input = $("chat-input");
    if (input) input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); sendChatMessage(input.value); }
    });
    const stopBtn = $("chat-stop");
    if (stopBtn) stopBtn.addEventListener("click", () => { if (chatState.abort) chatState.abort.abort(); });
    const exp = $("chat-export");
    if (exp) exp.addEventListener("click", () => {
      if (!chatState.messages.length) { toast("Chưa có nội dung để xuất."); return; }
      const md = chatState.messages.map((m) => "## " + (m.role === "user" ? "Người dùng" : "AI Chat") + "\n\n" + (m.content || "") + "\n").join("\n");
      const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "ai-chat-" + (chatState.sessionId || "session") + ".md";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    });
    loadChatSessions();
  }

  /* ---------------- Boot ---------------- */
  state.wsToken = RADAR.wsAuth || "";
  if (PAGE === "dashboard" || PAGE === "signals") connectWs();
  refreshStatus();
  setInterval(refreshStatus, 15000);
  if (PAGE === "dashboard" || PAGE === "signals") setInterval(refreshWsToken, 4 * 60 * 1000);
  if (PAGE === "dashboard") initDashboard();
  else if (PAGE === "signals") initSignalsPage();
  else if (PAGE === "paper") initPaperPage();
  else if (PAGE === "stats") initStatsPage();
  else if (PAGE === "settings") initSettingsPage();
  else if (PAGE === "account") initAccountPage();
  else if (PAGE === "chat") initChatPage();
})();
