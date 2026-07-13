/* ============================================================
   DC TRADE — dashboard front-end
   ============================================================ */
"use strict";

const STATE = {
  currency: "USD",     // "USD" | "INR"
  fxRate: 1,           // live USD->INR
  fxStale: false,
  fxSource: "",
  refreshSec: 5,
  tab: "account",
  timer: null,
  expandedBaskets: new Set(),  // track which baskets are expanded
};
const charts = {};

/* ---------------- helpers ---------------- */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

function curSym() { return STATE.currency === "INR" ? "₹" : "$"; }
function rate() { return STATE.currency === "INR" ? STATE.fxRate : 1; }

function money(usd, dp = 2) {
  if (usd === null || usd === undefined || isNaN(usd)) return "—";
  const v = usd * rate();
  return curSym() + v.toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp });
}
function signed(usd) {
  if (usd === null || usd === undefined || isNaN(usd)) return "—";
  const s = usd >= 0 ? "+" : "";
  return s + money(usd);
}
function num(v, dp = 2) {
  if (v === null || v === undefined || isNaN(v)) return "—";
  return Number(v).toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp });
}
function price(v) { return v == null ? "—" : Number(v).toLocaleString(undefined, { maximumFractionDigits: 5 }); }
function cls(v) { return v > 0 ? "up" : v < 0 ? "down" : "mute"; }
function pf(v) { return v === null ? "—" : (v === null || v === Infinity || v === "Infinity") ? "∞" : num(v, 2); }
function tshort(iso) { return iso ? iso.replace("T", " ").slice(0, 19) : "—"; }

function kpi(k, v, extra = "", hl = false) {
  return `<div class="kpi ${hl ? "hl" : ""}"><div class="k">${k}</div>
    <div class="v">${v}</div><div class="x">${extra}</div></div>`;
}
function flashChanged(container) {
  $$(".kpi .v", container).forEach(el => {
    if (el.dataset.prev !== undefined && el.dataset.prev !== el.textContent) {
      el.parentElement.classList.remove("flash");
      void el.parentElement.offsetWidth;
      el.parentElement.classList.add("flash");
    }
    el.dataset.prev = el.textContent;
  });
}

async function getJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
function applyFx(fx) {
  if (!fx) return;
  STATE.fxRate = fx.rate || STATE.fxRate;
  STATE.fxStale = !!fx.stale;
  STATE.fxSource = fx.source || "";
}
function fxNote() {
  if (STATE.currency === "USD") return "showing account currency (USD)";
  return `USD→INR ${num(STATE.fxRate, 4)} · ${STATE.fxStale ? "stale" : "live"} (${STATE.fxSource})`;
}

/* ---------------- status pills ---------------- */
function renderStatus(s) {
  const bot = $("#dot-bot"), lbot = $("#lbl-bot");
  if (s.bot_active) { bot.className = "dot ok"; lbot.textContent = "bot active"; }
  else if (s.bot_state === "reconnecting" || s.bot_state === "starting") { bot.className = "dot warn"; lbot.textContent = "bot " + s.bot_state; }
  else { bot.className = "dot bad"; lbot.textContent = "bot " + (s.bot_state || "offline"); }

  const m = $("#dot-mt5"), lm = $("#lbl-mt5");
  if (s.mt5_connected) { m.className = "dot ok"; lm.textContent = "MT5 connected"; }
  else { m.className = "dot warn"; lm.textContent = "MT5 offline (stored data)"; }
}

/* ---------------- error / event log ---------------- */
function logRow(e) {
  const t = e.text || "";
  let c = "";
  if (/\[ERR|\[FATAL|FAILED|FLOOR/.test(t)) c = "err";
  else if (/\[CONN|STOP-LOSS|reconnect/i.test(t)) c = "warnc";
  else if (/SEED|CLOSE|started/.test(t)) c = "okc";
  return `<div class="row"><span class="t">${tshort(e.ts)}</span><span class="${c}">${t}</span></div>`;
}

/* ============================================================
   TAB 1 — ACCOUNT
   ============================================================ */
async function loadAccount() {
  const d = await getJSON("/api/overview");
  applyFx(d.fx);
  renderStatus(d.status);

  const a = d.account;
  $("#ov-meta").textContent = a.source === "mt5"
    ? `live · #${a.login || "?"} · ${a.server || ""}`
    : "stored snapshot (MT5 offline)";
  $("#eq-src").textContent = a.source;

  const k = $("#ov-kpis");
  k.innerHTML =
    kpi("Balance", money(a.balance), a.currency, true) +
    kpi("Equity", money(a.equity), `${a.eq_vs_bal_pct >= 0 ? "+" : ""}${num(a.eq_vs_bal_pct)}% vs balance`) +
    kpi("Floating P/L", `<span class="${cls(a.profit)}">${signed(a.profit)}</span>`, "open positions") +
    kpi("Margin", money(a.margin), `free ${money(a.margin_free)}`) +
    kpi("Margin level", a.margin_level ? num(a.margin_level) + "%" : "—", "stop-out risk if low") +
    kpi("Open positions", a.open_positions, `leverage 1:${a.leverage || "?"}`);
  flashChanged(k);

  // status + log
  const s = d.status;
  $("#ov-status").innerHTML =
    `state <b class="cyan">${s.bot_state}</b> · trading <b>${s.enable_trading}</b> · ` +
    `last beat ${tshort(s.heartbeat)}` + (s.last_error ? ` · <span class="down">${s.last_error}</span>` : "");
  $("#ov-log").innerHTML = (d.events || []).map(logRow).join("") || `<div class="dim">No events yet.</div>`;

  // equity chart
  drawEquity(d.equity_curve || []);

  // baskets
  renderBaskets(d.baskets);
}

function renderBaskets(b) {
  const wrap = $("#ov-baskets");
  if (!b || !b.available) {
    wrap.innerHTML = `<div class="empty">MT5 terminal not reachable — open trades appear here when the dashboard runs on the same machine as MT5.</div>`;
    return;
  }
  if (!b.baskets.length) { wrap.innerHTML = `<div class="empty">No open baskets. Bot is flat.</div>`; return; }
  wrap.innerHTML = b.baskets.map((g, i) => {
    const rows = g.trades.map(t => `<tr>
      <td>${t.level || "—"}</td><td class="num">${num(t.volume)}</td>
      <td class="num">${price(t.open)}</td><td class="num">${price(t.current)}</td>
      <td class="num ${cls(t.profit)}">${signed(t.profit)}</td></tr>`).join("");
    const isOpen = STATE.expandedBaskets.has(i);
    return `<div class="basket" data-i="${i}" ${isOpen ? 'style="display:block"' : ''}>
      <div class="bhd">
        <div><span class="sym">${g.symbol}</span><span class="side-tag ${g.side}">${g.side}</span>
          <div class="meta"><span>${g.levels} levels</span><span>vol ${num(g.volume)}</span>
            <span>wap ${price(g.wap)}</span></div></div>
        <div style="text-align:right">
          <div class="num ${cls(g.profit)}" style="font-size:16px">${signed(g.profit)}</div>
          <span class="chev">▸</span></div>
      </div>
      <div class="body"><table>
        <thead><tr><th>Level</th><th>Vol</th><th>Open</th><th>Now</th><th>P/L</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
    </div>`;
  }).join("");
  $$(".basket .bhd", wrap).forEach(h => {
    const basket = h.parentElement;
    const basketIndex = parseInt(basket.dataset.i);
    // Re-apply open class if it was expanded
    if (STATE.expandedBaskets.has(basketIndex)) {
      basket.classList.add("open");
    }
    // Add click listener to toggle expanded state
    h.addEventListener("click", () => {
      basket.classList.toggle("open");
      if (basket.classList.contains("open")) {
        STATE.expandedBaskets.add(basketIndex);
      } else {
        STATE.expandedBaskets.delete(basketIndex);
      }
    });
  });
}

/* ============================================================
   TAB 2 — ACTIVE TRADES
   ============================================================ */
async function loadActive() {
  const d = await getJSON("/api/positions");
  applyFx(d.fx);
  $("#act-fx").textContent = fxNote();

  const p = d.positions;
  if (!p.available) {
    $("#act-table").innerHTML = "";
    $("#act-kpis").innerHTML = `<div class="empty" style="grid-column:1/-1">MT5 terminal not reachable. Active trades require the dashboard to run on the MT5 machine.</div>`;
    return;
  }
  let rows = p.positions;
  const side = $("#act-side").value, sym = $("#act-symbol").value;
  if (side !== "ALL") rows = rows.filter(r => r.side === side);
  if (sym !== "ALL") rows = rows.filter(r => r.symbol === sym);

  const tot = rows.reduce((s, r) => s + r.profit, 0);
  const vol = rows.reduce((s, r) => s + r.volume, 0);
  const k = $("#act-kpis");
  k.innerHTML =
    kpi("Open trades", rows.length, "after filters") +
    kpi("Total volume", num(vol), "lots") +
    kpi("Floating P/L", `<span class="${cls(tot)}">${signed(tot)}</span>`, "filtered") +
    kpi("Buy / Sell", `${rows.filter(r => r.side === "BUY").length} / ${rows.filter(r => r.side === "SELL").length}`, "positions");
  flashChanged(k);

  $("#act-table").innerHTML = rows.length ? `
    <thead><tr><th>Symbol</th><th>Side</th><th>Level</th><th>Vol</th><th>Open</th>
      <th>Now</th><th>Swap</th><th>P/L</th><th>Opened</th><th>Ticket</th></tr></thead>
    <tbody>${rows.map(r => `<tr>
      <td><b>${r.symbol}</b></td><td><span class="side-tag ${r.side}">${r.side}</span></td>
      <td>${r.level || "—"}</td><td class="num">${num(r.volume)}</td>
      <td class="num">${price(r.open)}</td><td class="num">${price(r.current)}</td>
      <td class="num ${cls(r.swap)}">${num(r.swap)}</td>
      <td class="num ${cls(r.profit)}">${signed(r.profit)}</td>
      <td class="num dim">${tshort(r.time)}</td><td class="num dim">${r.ticket}</td></tr>`).join("")}</tbody>`
    : `<tbody><tr><td colspan="10"><div class="empty">No open positions match the filter.</div></td></tr></tbody>`;
}

/* ============================================================
   TAB 3 — ANALYSIS
   ============================================================ */
function sideCard(title, s, color) {
  return `<div class="panel" style="margin:0">
    <h3 style="color:${color}">${title} <span class="tag">${s.trades} trades</span></h3>
    <div class="kpis" style="margin:0">
      ${kpi("Win rate", num(s.win_rate) + "%", `${s.wins}W / ${s.losses}L`)}
      ${kpi("Profit factor", pf(s.profit_factor), "gross win ÷ loss")}
      ${kpi("Net", `<span class="${cls(s.net)}">${signed(s.net)}</span>`, "realized")}
      ${kpi("Expectancy", `<span class="${cls(s.expectancy)}">${signed(s.expectancy)}</span>`, "avg / trade")}
    </div></div>`;
}

function verdict(o) {
  let badge = "mid", word = "MIXED", note;
  const profitable = o.net > 0;
  const goodPF = o.profit_factor && o.profit_factor !== "Infinity" && o.profit_factor >= 1.3;
  if (profitable && goodPF && o.expectancy > 0) { badge = "good"; word = "WORKING"; }
  else if (!profitable || (o.profit_factor && o.profit_factor < 1)) { badge = "bad"; word = "LOSING"; }
  if (badge === "good") note = "Positive expectancy and a healthy profit factor over the window. Keep risk controls on.";
  else if (badge === "bad") note = "The bot is net negative here — the no-stop tail is likely eating the small wins. Review max levels & per-side stop.";
  else note = "Profitable but thin margins, or recovering. Watch the largest-loss vs avg-win gap.";
  return `<div class="badge ${badge}">${word}</div>
    <div><div style="font-family:var(--disp);font-size:15px;margin-bottom:3px">Is the bot worth it?</div>
    <div class="mute">${note} · Net ${signed(o.net)} · PF ${pf(o.profit_factor)} · ${num(o.win_rate)}% win over ${o.trades} trades.</div></div>`;
}

async function loadAnalysis() {
  const days = $("#an-days").value;
  const d = await getJSON("/api/analysis?days=" + days);
  applyFx(d.fx);
  const a = d.analysis;
  if (!a.available) {
    $("#an-kpis").innerHTML = `<div class="empty" style="grid-column:1/-1">MT5 terminal not reachable — analysis needs trade history from MT5.</div>`;
    $("#an-verdict").innerHTML = ""; $("#an-sides").innerHTML = ""; $("#an-symbol").innerHTML = "";
    return;
  }
  const o = a.overall;
  $("#an-verdict").innerHTML = verdict(o);
  const k = $("#an-kpis");
  k.innerHTML =
    kpi("Trades", o.trades, `${o.wins}W / ${o.losses}L`) +
    kpi("Win rate", num(o.win_rate) + "%", "all closed", true) +
    kpi("Profit factor", pf(o.profit_factor), "win ÷ loss") +
    kpi("Net realized", `<span class="${cls(o.net)}">${signed(o.net)}</span>`, days === "all" ? "all time" : `${days}d`) +
    kpi("Avg win", `<span class="up">${money(o.avg_win)}</span>`, "per winning trade") +
    kpi("Avg loss", `<span class="down">${money(o.avg_loss)}</span>`, "per losing trade") +
    kpi("Largest win", `<span class="up">${money(o.largest_win)}</span>`, "") +
    kpi("Largest loss", `<span class="down">${money(o.largest_loss)}</span>`, "the tail to watch");

  $("#an-sides").innerHTML =
    sideCard("BUY side", a.buy, "var(--up)") + sideCard("SELL side", a.sell, "var(--down)");

  const sym = Object.entries(a.by_symbol);
  $("#an-symbol").innerHTML = sym.length ? `
    <thead><tr><th>Symbol</th><th>Trades</th><th>Win%</th><th>PF</th><th>Net</th>
      <th>Avg win</th><th>Avg loss</th></tr></thead>
    <tbody>${sym.map(([s, v]) => `<tr><td><b>${s}</b></td><td class="num">${v.trades}</td>
      <td class="num">${num(v.win_rate)}%</td><td class="num">${pf(v.profit_factor)}</td>
      <td class="num ${cls(v.net)}">${signed(v.net)}</td>
      <td class="num up">${money(v.avg_win)}</td><td class="num down">${money(v.avg_loss)}</td></tr>`).join("")}</tbody>`
    : `<tbody><tr><td><div class="empty">No closed trades in this window.</div></td></tr></tbody>`;

  drawCum(a.cumulative || []);
  drawDist(a.pnl_values || []);
}

/* ============================================================
   TAB 4 — HISTORY
   ============================================================ */
async function loadHistory() {
  const qs = new URLSearchParams({
    from: $("#h-from").value, to: $("#h-to").value,
    side: $("#h-side").value, symbol: $("#h-symbol").value,
  });
  const d = await getJSON("/api/history?" + qs.toString());
  applyFx(d.fx);
  $("#h-fx").textContent = fxNote();
  const h = d.history;
  if (!h.available) {
    $("#h-table").innerHTML = "";
    $("#h-kpis").innerHTML = `<div class="empty" style="grid-column:1/-1">MT5 terminal not reachable — history needs MT5.</div>`;
    return;
  }
  const s = h.summary;
  $("#h-kpis").innerHTML =
    kpi("Trades", s.trades, `${s.wins}W / ${s.losses}L`) +
    kpi("Win rate", num(s.win_rate) + "%", "filtered set") +
    kpi("Net", `<span class="${cls(s.net)}">${signed(s.net)}</span>`, "") +
    kpi("Profit factor", pf(s.profit_factor), "");

  $("#h-table").innerHTML = h.trades.length ? `
    <thead><tr><th>Closed</th><th>Symbol</th><th>Side</th><th>Vol</th><th>P/L</th><th>Magic</th><th>Ticket</th></tr></thead>
    <tbody>${h.trades.map(t => `<tr>
      <td class="dim">${tshort(t.time)}</td><td><b>${t.symbol}</b></td>
      <td><span class="side-tag ${t.side}">${t.side}</span></td>
      <td class="num">${num(t.volume)}</td><td class="num ${cls(t.profit)}">${signed(t.profit)}</td>
      <td class="num dim">${t.magic}</td><td class="num dim">${t.ticket}</td></tr>`).join("")}</tbody>`
    : `<tbody><tr><td colspan="7"><div class="empty">No trades in this range.</div></td></tr></tbody>`;
}

/* ============================================================
   TAB 5 — BACKTEST
   ============================================================ */
const BT = { symbol: "XAUUSD", source: "auto", last: null, running: false };

function btHint() {
  const h = $("#bt-hint");
  if (BT.source === "auto")
    h.innerHTML = `Downloads free OHLC with no API key — <b>BTCUSD</b> from Binance, <b>XAUUSD</b> via PAX&nbsp;Gold (tracks spot gold). Falls back to Coinbase if Binance is blocked.`;
  else if (BT.source === "upload")
    h.innerHTML = `Upload a <b>.csv</b> or <b>.xlsx</b> with columns <code>time, open, high, low, close</code> (header names are flexible). The bars are replayed through the live engine.`;
  else
    h.innerHTML = `Pulls bars straight from a connected MetaTrader&nbsp;5 terminal. Only works when the dashboard runs on the Windows machine with MT5 open.`;
}

function btSetSource(src) {
  BT.source = src;
  $$("#bt-source button").forEach(b => b.classList.toggle("active", b.dataset.src === src));
  $$(".bt-auto-only").forEach(e => e.style.display = (src === "mt5" || src === "auto") ? "" : "none");
  $$(".bt-upload-only").forEach(e => e.style.display = src === "upload" ? "" : "none");
  btHint();
}

function btStatus(html, kind = "info") {
  const s = $("#bt-status");
  s.className = "bt-status " + kind;
  s.innerHTML = html;
}

async function runBacktest() {
  if (BT.running) return;
  BT.running = true;
  const btn = $("#bt-run");
  btn.disabled = true; btn.textContent = "Running…";
  btStatus(`<span class="bt-spin"></span> Fetching data &amp; replaying the grid engine for <b>${BT.symbol}</b>…`, "info");
  try {
    let res;
    if (BT.source === "upload") {
      const file = $("#bt-file").files[0];
      if (!file) { btStatus("Choose a CSV or Excel file first.", "warn"); return; }
      const fd = new FormData();
      fd.append("file", file); fd.append("symbol", BT.symbol);
      const r = await fetch("/api/backtest/upload", { method: "POST", body: fd });
      res = await r.json();
    } else {
      const body = {
        symbol: BT.symbol, source: BT.source,
        interval: $("#bt-interval").value, bars: parseInt($("#bt-bars").value),
      };
      const r = await fetch("/api/backtest/run", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      res = await r.json();
    }
    if (!res.ok) { btStatus("⚠ " + (res.error || "Backtest failed."), "warn"); $("#bt-results").style.display = "none"; BT.last = null; return; }
    BT.last = res;
    btStatus(`✓ Backtested <b>${res.bars.toLocaleString()}</b> bars · ${tshort(res.from)} → ${tshort(res.to)} · <span class="dim">${res.source}</span>`, "ok");
    renderBacktest(res);
  } catch (e) {
    btStatus("⚠ Could not reach the server: " + e, "warn");
  } finally {
    BT.running = false; btn.disabled = false; btn.textContent = "▶ Run backtest";
  }
}

function btVerdict(s) {
  let badge = "mid", word = "MIXED", note;
  const profitable = s.net > 0;
  const goodPF = s.profit_factor != null && s.profit_factor >= 1.3;
  if (profitable && goodPF && s.expectancy > 0) { badge = "good"; word = "PROFITABLE"; }
  else if (!profitable || (s.profit_factor != null && s.profit_factor < 1)) { badge = "bad"; word = "LOSING"; }
  if (badge === "good") note = "Positive expectancy and a healthy profit factor over this sample — but past bars are not the future.";
  else if (badge === "bad") note = "Net negative over this sample — the no-stop grid tail is likely eating the small wins. Try a wider grid step or the per-side stop.";
  else note = "Thin edge over this sample. Watch the max drawdown vs net, and the largest-loss tail.";
  return `<div class="badge ${badge}">${word}</div>
    <div><div style="font-family:var(--disp);font-size:15px;margin-bottom:3px">Backtest verdict</div>
    <div class="mute">${note} · Net ${signed(s.net)} · PF ${pf(s.profit_factor)} · ${num(s.win_rate)}% win · max DD ${signed(s.max_drawdown)} over ${s.trades} trades.</div></div>`;
}

function renderBacktest(res) {
  if (!res) return;
  $("#bt-results").style.display = "block";
  const s = res.stats, p = res.params;
  $("#bt-src-tag").textContent = res.source;
  $("#bt-verdict").innerHTML = btVerdict(s);

  $("#bt-kpis").innerHTML =
    kpi("Net profit", `<span class="${cls(s.net)}">${signed(s.net)}</span>`, `${res.bars.toLocaleString()} bars`, true) +
    kpi("Win rate", num(s.win_rate) + "%", `${s.wins}W / ${s.losses}L`) +
    kpi("Profit factor", pf(s.profit_factor), "gross win ÷ loss") +
    kpi("Max drawdown", `<span class="down">${signed(s.max_drawdown)}</span>`, "peak-to-trough") +
    kpi("Trades", s.trades, "baskets closed") +
    kpi("Expectancy", `<span class="${cls(s.expectancy)}">${signed(s.expectancy)}</span>`, "avg / trade") +
    kpi("Avg win", `<span class="up">${money(s.avg_win)}</span>`, "") +
    kpi("Avg loss", `<span class="down">${money(s.avg_loss)}</span>`, "");

  const lc = p.loss_control || {};
  $("#bt-params").innerHTML = [
    ["Symbol", `${res.label}`],
    ["Point / contract", `${p.point} / ${p.contract}`],
    ["Base lot · step", `${num(p.base_lot)} · +${num(p.lot_step)}/level`],
    ["Max levels", p.max_levels],
    ["Grid step", `${p.grid_step_pts} pts`],
    ["Modelled spread", `${p.spread_pts} pts`],
    ["Money take-profit", p.use_money_tp ? `on · $${num(p.profit_per_001lot)} per 0.01 lot` : `off (${p.take_profit_pts} pts)`],
    ["Per-side stop", lc.use_side_stop ? `on · max ${money(lc.max_loss_per_side)} / side` : "off"],
    ["Cooldown", lc.cooldown_seconds ? `${lc.cooldown_seconds}s after a stop` : "off"],
  ].map(([k, v]) => `<div class="bt-prow"><span>${k}</span><b class="num">${v}</b></div>`).join("");

  drawBtEquity(res.equity || []);
  drawBtDist(res.pnl_values || []);

  $("#bt-tcount").textContent = `${s.trades} total · showing ${res.trades.length}`;
  $("#bt-table").innerHTML = res.trades.length ? `
    <thead><tr><th>Closed</th><th>Symbol</th><th>Side</th><th>Level</th><th>Vol</th>
      <th>Open</th><th>Close</th><th>P/L</th></tr></thead>
    <tbody>${res.trades.map(t => `<tr>
      <td class="dim">${tshort(t.close_time)}</td><td><b>${t.symbol}</b></td>
      <td><span class="side-tag ${t.side}">${t.side}</span></td>
      <td>${t.level || "—"}</td><td class="num">${num(t.volume)}</td>
      <td class="num">${price(t.open)}</td><td class="num">${price(t.close)}</td>
      <td class="num ${cls(t.profit)}">${signed(t.profit)}</td></tr>`).join("")}</tbody>`
    : `<tbody><tr><td colspan="8"><div class="empty">No trades were closed over this data.</div></td></tr></tbody>`;
}

/* ============================================================
   CHARTS
   ============================================================ */
const AX = { grid: { color: "rgba(30,44,70,.5)" }, ticks: { color: "#7488A8", font: { family: "JetBrains Mono", size: 10 } } };
function baseOpts(extra = {}) {
  return Object.assign({
    responsive: true, maintainAspectRatio: false,
    plugins: { legend: { labels: { color: "#7488A8", font: { family: "Inter", size: 11 } } } },
    scales: { x: AX, y: AX },
  }, extra);
}
function drawEquity(rows) {
  const ctx = $("#chart-equity");
  const labels = rows.map(r => r.ts.replace("T", " ").slice(5, 16));
  const bal = rows.map(r => r.balance * rate());
  const eq = rows.map(r => r.equity * rate());
  const data = {
    labels, datasets: [
      { label: "Balance", data: bal, borderColor: "#E7B65A", backgroundColor: "transparent", borderWidth: 2, pointRadius: 0, tension: .25 },
      { label: "Equity", data: eq, borderColor: "#3DE0D0", backgroundColor: "rgba(61,224,208,.08)", borderWidth: 1.5, pointRadius: 0, fill: true, tension: .25 },
    ]
  };
  if (charts.eq) { charts.eq.data = data; charts.eq.update("none"); }
  else charts.eq = new Chart(ctx, { type: "line", data, options: baseOpts() });
}
function drawCum(rows) {
  const ctx = $("#chart-cum");
  const labels = rows.map(r => r.time.replace("T", " ").slice(0, 16));
  const data = {
    labels, datasets: [{
      label: "Cumulative P/L", data: rows.map(r => r.cum * rate()),
      borderColor: "#3DE0D0", backgroundColor: "rgba(61,224,208,.08)", borderWidth: 2, pointRadius: 0, fill: true, tension: .2
    }]
  };
  if (charts.cum) { charts.cum.data = data; charts.cum.update("none"); }
  else charts.cum = new Chart(ctx, { type: "line", data, options: baseOpts({ plugins: { legend: { display: false } } }) });
}
function drawDist(vals) {
  const ctx = $("#chart-dist");
  if (!vals.length) { if (charts.dist) { charts.dist.destroy(); charts.dist = null; } return; }
  const conv = vals.map(v => v * rate());
  const min = Math.min(...conv), max = Math.max(...conv);
  const bins = 24, w = (max - min) / bins || 1;
  const counts = new Array(bins).fill(0), labels = [];
  for (let i = 0; i < bins; i++) labels.push((min + i * w).toFixed(0));
  conv.forEach(v => { let i = Math.min(bins - 1, Math.floor((v - min) / w)); counts[i]++; });
  const colors = labels.map(l => parseFloat(l) >= 0 ? "#2BD98C" : "#FF5B6E");
  const data = { labels, datasets: [{ label: "Trades", data: counts, backgroundColor: colors }] };
  if (charts.dist) { charts.dist.data = data; charts.dist.update("none"); }
  else charts.dist = new Chart(ctx, { type: "bar", data, options: baseOpts({ plugins: { legend: { display: false } } }) });
}

function drawBtEquity(rows) {
  const ctx = $("#chart-bt");
  const labels = rows.map(r => r.t.replace("T", " ").slice(0, 16));
  const data = {
    labels, datasets: [{
      label: "Equity", data: rows.map(r => r.equity * rate()),
      borderColor: "#3DE0D0", backgroundColor: "rgba(61,224,208,.08)",
      borderWidth: 2, pointRadius: 0, fill: true, tension: .2
    }]
  };
  if (charts.bt) { charts.bt.data = data; charts.bt.update("none"); }
  else charts.bt = new Chart(ctx, { type: "line", data, options: baseOpts({ plugins: { legend: { display: false } } }) });
}
function drawBtDist(vals) {
  const ctx = $("#chart-bt-dist");
  if (!vals.length) { if (charts.btDist) { charts.btDist.destroy(); charts.btDist = null; } return; }
  const conv = vals.map(v => v * rate());
  const min = Math.min(...conv), max = Math.max(...conv);
  const bins = 24, w = (max - min) / bins || 1;
  const counts = new Array(bins).fill(0), labels = [];
  for (let i = 0; i < bins; i++) labels.push((min + i * w).toFixed(0));
  conv.forEach(v => { let i = Math.min(bins - 1, Math.floor((v - min) / w)); counts[i]++; });
  const colors = labels.map(l => parseFloat(l) >= 0 ? "#2BD98C" : "#FF5B6E");
  const data = { labels, datasets: [{ label: "Trades", data: counts, backgroundColor: colors }] };
  if (charts.btDist) { charts.btDist.data = data; charts.btDist.update("none"); }
  else charts.btDist = new Chart(ctx, { type: "bar", data, options: baseOpts({ plugins: { legend: { display: false } } }) });
}

/* ============================================================
   POLLING + WIRING
   ============================================================ */
// Backtest is on-demand (expensive) — its "loader" only re-renders the last
// result so a currency switch / auto-refresh recolours without re-fetching.
const LOADERS = {
  account: loadAccount, active: loadActive, analysis: loadAnalysis,
  history: loadHistory, backtest: () => { if (BT.last) renderBacktest(BT.last); },
};

async function refreshStatusPills() {
  try { const d = await getJSON("/api/status"); renderStatus(d.status); } catch (e) {}
}
async function poll() {
  try { await LOADERS[STATE.tab](); } catch (e) { console.warn("poll error", e); }
  refreshStatusPills();
}
function restartTimer() {
  if (STATE.timer) clearInterval(STATE.timer);
  if (STATE.refreshSec > 0) STATE.timer = setInterval(poll, STATE.refreshSec * 1000);
}
function switchTab(name) {
  STATE.tab = name;
  $$(".nav a").forEach(a => a.classList.toggle("active", a.dataset.tab === name));
  $$(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + name));
  poll();
}

function init() {
  // nav
  $$("#nav a").forEach(a => a.addEventListener("click", () => switchTab(a.dataset.tab)));
  // currency
  $$("#cur-toggle button").forEach(b => b.addEventListener("click", () => {
    STATE.currency = b.dataset.cur;
    $$("#cur-toggle button").forEach(x => x.classList.toggle("active", x === b));
    poll();
  }));
  // refresh
  $("#refresh-sel").addEventListener("change", e => { STATE.refreshSec = parseInt(e.target.value); restartTimer(); });
  $("#btn-refresh").addEventListener("click", poll);
  // tab-specific
  $("#act-side").addEventListener("change", loadActive);
  $("#act-symbol").addEventListener("change", loadActive);
  $("#an-days").addEventListener("change", loadAnalysis);
  $("#h-apply").addEventListener("click", loadHistory);
  // "All time": pull the whole account history (back to 2000-01-01)
  $("#h-all").addEventListener("click", () => {
    $("#h-from").value = "2000-01-01";
    $("#h-to").value = new Date().toISOString().slice(0, 10);
    loadHistory();
  });
  // default history dates: last 30d
  const today = new Date(), prior = new Date(Date.now() - 30 * 864e5);
  $("#h-to").value = today.toISOString().slice(0, 10);
  $("#h-from").value = prior.toISOString().slice(0, 10);

  // ---- backtest tab ----
  $$("#bt-symbol button").forEach(b => b.addEventListener("click", () => {
    BT.symbol = b.dataset.sym;
    $$("#bt-symbol button").forEach(x => x.classList.toggle("active", x === b));
  }));
  $$("#bt-source button").forEach(b => b.addEventListener("click", () => btSetSource(b.dataset.src)));
  $("#bt-run").addEventListener("click", runBacktest);
  // disable the MT5 source button when no terminal is available
  const meta = window.DC_META || {};
  const btMeta = meta.backtest || {};
  if (!btMeta.mt5_available) {
    const mb = $("#bt-mt5-btn");
    if (mb) { mb.disabled = true; mb.title = "No MT5 terminal detected on this machine"; mb.classList.add("disabled"); }
  }
  btSetSource("auto");

  switchTab("account");
  restartTimer();
}
document.addEventListener("DOMContentLoaded", init);
