/*
 * Search + stock detail page.
 *   search box  -> App.stockPicker -> /api/stocks/search
 *   pick stock  -> /api/stocks/{id}            (static info, stored quote, watchlist flag)
 *               -> /api/stocks/{id}/quote      (FRESH quote from the provider)
 *               -> /api/stocks/{id}/history    (chart candles for the chosen range)
 * The URL keeps ?id=…&ex=…&range=… so a page can be bookmarked or linked.
 */
(function () {
  "use strict";
  const { $, $$, esc, fmt } = App;
  const RANGES = ["1D", "1W", "1M", "3M", "6M", "1Y", "5Y"];
  let stock = null, exchange = "NSE", range = "1M", chart = null, refreshTimer = null;

  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  function setUrl() {
    const p = new URLSearchParams({ id: stock.id });
    if (exchange !== "NSE") p.set("ex", exchange);
    if (range !== "1M") p.set("range", range);
    history.replaceState(null, "", "search.html?" + p);
  }

  async function open(id) {
    clearInterval(refreshTimer);
    $("#detail").innerHTML = `<div class="panel"><div class="panel-body"><div class="skeleton"></div></div></div>`;
    try {
      stock = await App.api("/api/stocks/" + id);
    } catch (e) {
      $("#detail").innerHTML = `<div class="notice notice-error"><i data-lucide="circle-x"></i><div><p>${esc(e.message)}</p></div></div>`;
      App.icons();
      return;
    }
    if (!stock.nse_symbol) exchange = "BSE";
    if (!stock.bse_code) exchange = "NSE";
    document.title = (stock.nse_symbol || stock.company_name) + " · PriceWatch";
    renderSkeleton();
    setUrl();
    loadQuote();
    loadChart();
    refreshTimer = setInterval(() => { if (App.overview && App.overview.market_status.is_open) loadQuote(); }, 20000);
  }

  function renderSkeleton() {
    const s = stock;
    const exSeg = s.nse_symbol && s.bse_code ? `<div class="seg" id="ex-seg" role="group" aria-label="Exchange">
        <button type="button" data-ex="NSE" aria-pressed="${exchange === "NSE"}">NSE</button>
        <button type="button" data-ex="BSE" aria-pressed="${exchange === "BSE"}">BSE</button></div>` : "";
    $("#detail").innerHTML = `
      <section class="panel">
        <div class="stock-head">
          <div class="stock-title">
            <h1>${esc(s.company_name)}</h1>
            <div class="codes">
              ${s.nse_symbol ? `<span>NSE <b>${esc(s.nse_symbol)}</b></span>` : ""}
              ${s.bse_code ? `<span>BSE <b>${esc(s.bse_code)}</b></span>` : ""}
              ${s.isin ? `<span>ISIN ${esc(s.isin)}</span>` : ""}
              <span>${esc(s.sector || "Others")}${s.industry && s.industry !== s.sector ? ", " + esc(s.industry) : ""}</span>
            </div>
            <div class="stock-actions" style="margin-top:14px">
              ${exSeg}
              <a class="btn btn-primary btn-sm" href="alerts.html?stock=${s.id}&ex=${exchange}" id="mk-alert"><i data-lucide="bell-plus"></i> Create price alert</a>
              <button class="btn btn-sm" type="button" id="watch-btn"></button>
            </div>
          </div>
          <div class="stock-price" id="price-box"><div class="skeleton" style="width:200px"></div></div>
        </div>
        <div id="quote-error"></div>
        <dl class="stat-grid" id="stats"></dl>
        <div class="chart-bar">
          <div class="seg" id="range-seg" role="group" aria-label="Chart range">
            ${RANGES.map((r) => `<button type="button" data-range="${r}" aria-pressed="${r === range}">${r}</button>`).join("")}
          </div>
          <span id="chart-src" class="muted" style="font-size:var(--fs-xs)"></span>
        </div>
        <div class="chart-box"><canvas id="chart" aria-label="Price chart" role="img"></canvas></div>
        <p class="chart-note" id="chart-note"></p>
      </section>`;
    renderWatchBtn();
    App.icons();
    $("#range-seg").addEventListener("click", (e) => {
      const b = e.target.closest("[data-range]");
      if (!b) return;
      range = b.dataset.range;
      $$("#range-seg button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      setUrl(); loadChart();
    });
    const seg = $("#ex-seg");
    if (seg) seg.addEventListener("click", (e) => {
      const b = e.target.closest("[data-ex]");
      if (!b) return;
      exchange = b.dataset.ex;
      $$("#ex-seg button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      $("#mk-alert").href = `alerts.html?stock=${stock.id}&ex=${exchange}`;
      setUrl(); loadQuote(); loadChart();
    });
    $("#watch-btn").addEventListener("click", toggleWatch);
  }

  function renderWatchBtn() {
    const b = $("#watch-btn");
    b.innerHTML = stock.in_watchlist ? '<i data-lucide="star-off"></i> Remove from watchlist' : '<i data-lucide="star"></i> Add to watchlist';
    App.icons();
  }

  async function toggleWatch() {
    try {
      if (stock.in_watchlist) await App.api("/api/watchlist/" + stock.id, { method: "DELETE" });
      else await App.api("/api/watchlist", { method: "POST", body: { stock_id: stock.id } });
      stock.in_watchlist = !stock.in_watchlist;
      App.toast(stock.in_watchlist ? "Added to watchlist" : "Removed from watchlist", "ok");
      renderWatchBtn();
    } catch (e) { App.toast(e.message, "error"); }
  }

  async function loadQuote() {
    let d;
    try { d = await App.api(`/api/stocks/${stock.id}/quote?exchange=${exchange}`); }
    catch (e) { d = { ok: false, error: e.message, quote: null }; }
    const q = d.quote;
    $("#quote-error").innerHTML = d.ok ? "" : `<div class="notice notice-warn" style="margin:14px 22px 0"><i data-lucide="cloud-off"></i><div>
      <p><b>Could not fetch a fresh price.</b> ${q ? "Showing the last price this server stored, with its timestamp." : "No stored price either."}</p>
      <p class="hint">${esc(d.error || "")}</p></div></div>`;
    if (!q) {
      $("#price-box").innerHTML = `<div class="big muted">—</div><div class="stamp">${App.badge("UNAVAILABLE")}</div>`;
      $("#stats").innerHTML = "";
      App.icons();
      return;
    }
    const dir = fmt.dir(q.change);
    $("#price-box").innerHTML = `
      <div class="big num">${fmt.price(q.ltp)}</div>
      <span class="chg ${dir}">${fmt.change(q.change)} (${fmt.pct(q.pchange)})</span>
      <div class="stamp">${App.badge(q.display_status)}<span>${esc(App.SOURCE_LABELS[q.source] || q.source)},
        ${fmt.datetime(q.exchange_ts || q.fetched_at)} IST</span></div>`;
    const mcap = q.market_cap_cr || d.market_cap_cr;
    const stat = (k, v) => `<div class="stat"><dt>${k}</dt><dd>${v}</dd></div>`;
    let r52 = "";
    if (q.week52_high && q.week52_low && q.week52_high > q.week52_low) {
      const pos = Math.max(0, Math.min(100, ((q.ltp - q.week52_low) / (q.week52_high - q.week52_low)) * 100));
      r52 = `<div class="stat range52"><dt>52-week range</dt><dd>
        <div class="range52-bar"><i style="left:${pos}%"></i></div>
        <div class="range52-ends"><span>${fmt.price(q.week52_low)}</span><span>${fmt.price(q.week52_high)}</span></div></dd></div>`;
    } else {
      r52 = stat("52-week high", fmt.price(q.week52_high)) + stat("52-week low", fmt.price(q.week52_low));
    }
    $("#stats").innerHTML = stat("Previous close", fmt.price(q.prev_close)) + stat("Open", fmt.price(q.open))
      + stat("Day high", fmt.price(q.high)) + stat("Day low", fmt.price(q.low)) + stat("Volume", fmt.volume(q.volume))
      + r52 + stat("Market cap", fmt.mcap(mcap)) + stat("Sector", esc(d.sector || stock.sector || "Others"))
      + stat("Exchange", exchange);
    App.icons();
  }

  async function loadChart() {
    const note = $("#chart-note"), src = $("#chart-src");
    note.textContent = "Loading chart…";
    let d;
    try { d = await App.api(`/api/stocks/${stock.id}/history?range=${range}&exchange=${exchange}`); }
    catch (e) { d = { points: [], note: e.message }; }
    if (chart) { chart.destroy(); chart = null; }
    if (!d.points.length) {
      note.textContent = "No chart data for this range. " + (d.note || "");
      src.innerHTML = App.badge("UNAVAILABLE");
      return;
    }
    src.innerHTML = `${App.badge(d.data_status === "LIVE" ? "LIVE" : d.data_status === "SIMULATED" ? "SIMULATED" : "HISTORICAL")}
      ${d.data_status === "SIMULATED" ? "" : esc(App.SOURCE_LABELS[d.source] || d.source)}`;
    note.textContent = d.note || "";
    const intraday = range === "1D" || range === "1W";
    const labels = d.points.map((p) => {
      const t = new Date(p.t);
      return intraday
        ? t.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: range === "1W" ? "2-digit" : undefined, month: range === "1W" ? "short" : undefined, hour: "2-digit", minute: "2-digit" })
        : t.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: range === "5Y" || range === "1Y" ? "2-digit" : undefined });
    });
    const closes = d.points.map((p) => p.c);
    const up = closes[closes.length - 1] >= closes[0];
    const line = up ? css("--rise") : css("--fall");
    const ctx = $("#chart").getContext("2d");
    const grad = ctx.createLinearGradient(0, 0, 0, 320);
    grad.addColorStop(0, line + "33");
    grad.addColorStop(1, line + "00");
    chart = new Chart(ctx, {
      type: "line",
      data: { labels, datasets: [{ data: closes, borderColor: line, backgroundColor: grad, fill: true, borderWidth: 1.75,
        pointRadius: 0, pointHoverRadius: 4, tension: 0 }] },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (c) => " " + fmt.price(c.parsed.y) } },
        },
        scales: {
          x: { ticks: { color: css("--muted"), maxTicksLimit: 7, maxRotation: 0 }, grid: { display: false } },
          y: { position: "right", ticks: { color: css("--muted"), callback: (v) => fmt.num(v) }, grid: { color: css("--rule") } },
        },
      },
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    if (!(await App.init({ page: "search", title: "Search stocks" }))) return;
    App.stockPicker($("#q"), (s) => { range = "1M"; exchange = s.nse_symbol ? "NSE" : "BSE"; open(s.id); });
    const p = new URLSearchParams(location.search);
    if (p.get("range") && RANGES.includes(p.get("range"))) range = p.get("range");
    if (p.get("ex") === "BSE") exchange = "BSE";
    if (p.get("id")) open(+p.get("id"));
    else {
      $("#detail").innerHTML = `<p class="muted">Pick a company to see its price, day range, 52-week range, volume, market cap and chart.</p>`;
      $("#q").focus();
    }
    document.addEventListener("themechange", () => { if (stock) loadChart(); });
  });
})();
