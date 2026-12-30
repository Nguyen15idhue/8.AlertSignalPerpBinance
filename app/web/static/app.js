/* Pump-Short Radar UI — vanilla JS, chỉ gọi backend /api/* và /ws/live */
(function () {
  "use strict";

  const RADAR = window.RADAR_CONFIG || {};
  const PAGE = RADAR.page || window.RADAR_PAGE || "dashboard";
  const state = {
    items: [],
    filter: "all",
    todaySymbols: new Set(),
    ws: null,
    wsRetry: 1000,
    modalSymbol: null,
    modalInterval: "1m",
    modalSeq: 0,
    chart: null,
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
    const res = await fetch(url, Object.assign({ credentials: "same-origin" }, opts || {}));
    if (!res.ok) throw new Error("HTTP " + res.status);
    return res.json();
  }

  /* ---------------- Status bar ---------------- */
  async function refreshStatus() {
    const el = $("glob-status");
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
      if (blocked) {
        parts.push(
          '<span class="status-bad">REST BLOCKED còn ' +
            esc(num(h.rate_limit.remaining_s, 0)) + "s</span>"
        );
      }
      el.innerHTML = parts.join("");
    } catch (err) {
      el.innerHTML = '<span class="status-bad">Health lỗi: ' + esc(err.message) + "</span>";
    }
  }

  /* ---------------- WebSocket ---------------- */
  function connectWs() {
    if (!("WebSocket" in window)) return;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    let url = proto + "//" + location.host + "/ws/live";
    if (RADAR.wsAuth) url += "?token=" + encodeURIComponent(RADAR.wsAuth);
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
          state.items = msg.data.items || [];
          if (PAGE === "dashboard") renderLive();
          refreshStatus();
        } else if (msg.type === "signal" && msg.data) {
          const sym = String(msg.data.symbol || "").toUpperCase();
          if (sym) state.todaySymbols.add(sym);
          toast("🚨 PUMP " + sym + (msg.data.alert_status ? " · " + msg.data.alert_status : ""));
          refreshStatus();
          if (PAGE === "dashboard") renderLive();
          if (PAGE === "signals") loadSignals();
        }
      };
      ws.onclose = () => {
        state.ws = null;
        setTimeout(connectWs, state.wsRetry);
        state.wsRetry = Math.min(30000, state.wsRetry * 2);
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

  function renderLive() {
    const body = $("live-body");
    if (!body) return;
    const rows = filteredItems();
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="15" class="empty">Chưa có dữ liệu universe (đang chờ poller/WS).</td></tr>';
      return;
    }
    const html = rows.map((it) => {
      const sym = String(it.symbol || "");
      const stateText = String(it.state || "COLD");
      const isHot = stateText.indexOf("PUMP") >= 0 || stateClass(stateText).indexOf("HOT") >= 0;
      const taker = it.takerBuy5m === null || it.takerBuy5m === undefined ? "-" : (Number(it.takerBuy5m) * 100).toFixed(0) + "%";
      const warn = it.warnings && it.warnings.length ? ' <span class="warn">⚠</span>' : "";
      return (
        '<tr data-symbol="' + esc(sym) + '" class="' + (isHot ? "signal-hot" : "") + '">' +
        '<td><b>' + esc(sym) + "</b></td>" +
        "<td>" + esc(price(it.price)) + "</td>" +
        pctCell(it.chg1m) + pctCell(it.chg5m) + pctCell(it.chg15m) + pctCell(it.chg1h) +
        "<td>" + (it.legDurationMin === null || it.legDurationMin === undefined ? "-" : esc(num(it.legDurationMin, 0))) + "</td>" +
        "<td>" + (it.volRatio5m === null || it.volRatio5m === undefined ? "-" : esc(num(it.volRatio5m, 1)) + "×") + "</td>" +
        "<td>" + esc(taker) + "</td>" +
        "<td><b>" + esc(num(it.score, 0)) + "</b></td>" +
        '<td><span class="' + stateClass(stateText) + '">' + esc(stateText) + "</span>" + warn + "</td>" +
        "<td>" + esc(usd(it.mcap)) + "</td>" +
        "<td>" + esc(usd(it.qv24_usd)) + "</td>" +
        "<td>" + (it.funding === null || it.funding === undefined ? "-" : esc((Number(it.funding) * 100).toFixed(3) + "%")) + "</td>" +
        "<td>" + (it.basis === null || it.basis === undefined ? "-" : esc(pct(it.basis))) + "</td>" +
        "</tr>"
      );
    }).join("");
    body.innerHTML = html;
    body.querySelectorAll("tr[data-symbol]").forEach((tr) => {
      tr.addEventListener("click", () => openModal(tr.dataset.symbol));
    });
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
      if (PAGE === "dashboard") renderLive();
    } catch (e) { /* ignore */ }
  }

  function openModal(symbol) {
    const modal = $("chart-modal");
    if (!modal) return;
    state.modalSymbol = symbol;
    state.modalInterval = "1m";
    $("modal-title").textContent = symbol;
    $("modal-binance").href = "https://www.binance.com/vi/futures/" + encodeURIComponent(symbol);
    modal.hidden = false;
    modal.querySelectorAll("[data-interval]").forEach((b) =>
      b.classList.toggle("active", b.dataset.interval === "1m")
    );
    loadChart();
    loadSignalSummary(symbol);
  }

  function closeModal() {
    const modal = $("chart-modal");
    if (modal) modal.hidden = true;
    if (state.chart) { try { state.chart.remove(); } catch (e) {} }
    state.chart = null;
    state.candleSeries = null;
  }

  async function loadChart() {
    const box = $("chart");
    const errBox = $("chart-error");
    if (!box) return;
    const seq = ++state.modalSeq;
    const symbol = state.modalSymbol;
    const interval = state.modalInterval;
    box.innerHTML = "";
    errBox.hidden = true;
    if (state.chart) { try { state.chart.remove(); } catch (e) {} state.chart = null; }
    if (!window.LightweightCharts) {
      errBox.hidden = false;
      errBox.textContent = "Không tải được thư viện biểu đồ (vendor static).";
      return;
    }
    try {
      const data = await apiJson("/api/klines?symbol=" + encodeURIComponent(symbol) + "&interval=" + interval + "&limit=240");
      if (seq !== state.modalSeq || symbol !== state.modalSymbol) return;
      const bars = (data.items || []).map((b) => ({
        time: Math.floor(Number(b.open_time) / 1000),
        open: Number(b.open), high: Number(b.high), low: Number(b.low), close: Number(b.close),
      }));
      if (!bars.length) {
        errBox.hidden = false;
        errBox.textContent = "Chưa có nến 1m trong DB cho symbol này.";
        return;
      }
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
      state.candleSeries.setData(bars);
      try {
        const sigs = await apiJson("/api/signals?symbol=" + encodeURIComponent(symbol) + "&page_size=50");
        if (seq !== state.modalSeq || symbol !== state.modalSymbol || !state.candleSeries) return;
        const first = bars[0].time;
        const last = bars[bars.length - 1].time;
        const markers = (sigs.items || [])
          .map((s) => ({ time: Math.floor((Number(s.trigger_time) - 60000) / 1000), position: "aboveBar", color: "#f59e0b", shape: "arrowDown", text: "PUMP" }))
          .filter((m) => m.time >= first && m.time <= last)
          .sort((a, b) => a.time - b.time);
        if (markers.length) state.candleSeries.setMarkers(markers);
      } catch (e) { /* marker optional */ }
      state.chart.timeScale().fitContent();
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
        renderLive();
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
    apiJson("/api/live").then((data) => {
      state.items = data.items || [];
      renderLive();
      refreshStatus();
      const qs = new URLSearchParams(location.search).get("symbol");
      if (qs) openModal(String(qs).toUpperCase());
    }).catch((e) => {
      const body = $("live-body");
      if (body) body.innerHTML = '<tr><td colspan="15" class="empty">Lỗi tải /api/live: ' + esc(e.message) + "</td></tr>";
    });
    loadTodaySymbols();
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
        body.innerHTML = '<tr><td colspan="14" class="empty">Chưa có tín hiệu.</td></tr>';
        return;
      }
      body.innerHTML = items.map((s) => {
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
      body.innerHTML = '<tr><td colspan="14" class="empty">Lỗi tải tín hiệu: ' + esc(e.message) + "</td></tr>";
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
        ["Max up / Max DD", pct(s.peak_pct) + " / " + pct(s.max_dd_from_peak_pct)],
        ["Flags", JSON.stringify(s.flags || {})],
      ];
      const info = '<div class="card"><h3>Thông tin tín hiệu</h3><div class="kv">' +
        fields.map((f) => "<span>" + esc(f[0]) + "</span><span>" + esc(f[1]) + "</span>").join("") +
        "</div></div>";
      const paper = '<div class="card"><h3>Paper trades</h3>' +
        ((s.paper_trades || []).length
          ? s.paper_trades.map((t) => "<div>#" + esc(t.id) + " " + esc(t.strategy) + " · " + esc(t.status) + " · net " + esc(pct(t.pnl_pct_net)) + "</div>").join("")
          : '<div class="muted">Chưa có dữ liệu paper (P3).</div>') +
        "</div>";
      const ext = '<div class="card"><h3>Phân tích đa sàn</h3><div class="muted">Chưa có dữ liệu phân tích đa sàn (P6 — enrichment sau tín hiệu).</div></div>';
      box.innerHTML = info + paper + ext;
    } catch (e) {
      box.innerHTML = '<div class="empty">Lỗi tải chi tiết: ' + esc(e.message) + "</div>";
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

  /* ---------------- Boot ---------------- */
  connectWs();
  refreshStatus();
  setInterval(refreshStatus, 5000);
  if (PAGE === "dashboard") initDashboard();
  else if (PAGE === "signals") initSignalsPage();
})();
