/*
 * Dashboard page.
 * Data flow:
 *   /api/market/overview   -> index board (also drives the topbar tape, via common.js "overview" event)
 *   /api/alerts?status=active -> "Watching for you" ladders
 *   /api/market/movers     -> gainers / losers / most active table
 *   /api/alerts/triggers   -> recent triggers
 *   /api/system/status     -> monitor + data source health
 * Live updates arrive over SSE (isa:* events dispatched by common.js).
 */
(function () {
  "use strict";
  const { $, $$, esc, fmt } = App;
  let moversKind = "gainers";

  // ---------------------------------------------------------------- indices
  function renderIndices(ov) {
    const box = $("#index-board");
    if (!ov.indices.length) {
      const errs = Object.values(ov.provider.errors || {}).join("; ");
      box.innerHTML = `<div class="panel-body"><div class="notice notice-warn"><i data-lucide="cloud-off"></i><div>
        <p><b>Index prices are unavailable right now.</b> The data source (${esc(ov.provider.label)}) did not answer.
        Nothing is shown rather than an old or invented number.</p>${errs ? `<p class="hint">${esc(errs)}</p>` : ""}</div></div></div>`;
      App.icons();
      return;
    }
    box.innerHTML = ov.indices.map((i) => {
      const d = fmt.dir(i.change);
      return `<div class="index-cell ${d}">
        <div class="name"><span>${esc(i.name)}</span>${App.badge(i.display_status, fmt.datetime(i.exchange_ts || i.fetched_at))}</div>
        <div class="val num">${fmt.num(i.ltp)}</div>
        <div class="chg ${d}">${fmt.change(i.change)} (${fmt.pct(i.pchange)})</div>
        <div class="range">
          <span>Prev close</span><span>${fmt.num(i.prev_close)}</span>
          <span>Day high</span><span>${fmt.num(i.high)}</span>
          <span>Day low</span><span>${fmt.num(i.low)}</span>
        </div></div>`;
    }).join("");
    const ts = ov.indices.map((i) => i.exchange_ts || i.fetched_at).filter(Boolean).sort().pop();
    $("#idx-sub").textContent = `${ov.market_status.message || ""}${ts ? ", as of " + fmt.datetime(ts) + " IST" : ""}`;
  }

  // ---------------------------------------------------------------- watching (active alerts)
  async function loadWatching() {
    const box = $("#watching");
    try {
      const d = await App.api("/api/alerts?status=active");
      $("#watching-sub").textContent = d.items.length ? `${d.items.length} active` : "";
      if (!d.items.length) {
        box.innerHTML = `<div class="empty">No active alerts. <a href="alerts.html">Set a target price</a> and the server will watch it for you,
          even when this tab is closed.</div>`;
        return;
      }
      // closest to target first
      d.items.sort((a, b) => Math.abs(a.distance_pct ?? 1e9) - Math.abs(b.distance_pct ?? 1e9));
      box.innerHTML = d.items.slice(0, 8).map((a) => `
        <div class="watch-row">
          <div class="who"><a href="search.html?id=${a.stock_id}">${esc(a.nse_symbol || a.bse_code)}</a>
            <small>${esc(a.company_name)}</small></div>
          ${App.ladder(a, { compact: true })}
          <div class="cond">${esc(a.description)}<br>${App.badge(a.quote ? a.quote.display_status : a.last_price_status)}</div>
        </div>`).join("")
        + (d.items.length > 8 ? `<div class="panel-foot"><a href="alerts.html">All ${d.items.length} alerts</a></div>` : "");
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }

  // ---------------------------------------------------------------- movers
  async function loadMovers() {
    const box = $("#movers");
    try {
      const d = await App.api("/api/market/movers?kind=" + moversKind + "&limit=10");
      $("#movers-sub").textContent = d.as_of ? "Prices as of " + fmt.datetime(d.as_of) : "";
      if (!d.items.length) {
        box.innerHTML = `<div class="empty">${esc(d.note || "No movers yet. They appear after the first full market snapshot.")}</div>`;
        return;
      }
      box.innerHTML = `<table class="data"><thead><tr><th>Company</th><th class="r">Price</th><th class="r">Change</th>
        <th class="r hide-sm">Volume</th></tr></thead><tbody>${d.items.map((s) => {
          const q = s.quote || {};
          const dir = fmt.dir(q.change);
          return `<tr class="mover-row"><td><a class="co-name" href="search.html?id=${s.id}">${esc(s.company_name)}</a>
            <span class="co-codes">${esc(s.nse_symbol || "")}</span></td>
            <td class="r num">${fmt.price(q.ltp)}</td>
            <td class="r"><span class="chg ${dir}">${fmt.pct(q.pchange)}</span></td>
            <td class="r num hide-sm">${fmt.volume(q.volume)}</td></tr>`;
        }).join("")}</tbody></table>`;
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }

  // ---------------------------------------------------------------- triggers
  async function loadTriggers() {
    const box = $("#triggers");
    try {
      const d = await App.api("/api/alerts/triggers?limit=6");
      if (!d.items.length) {
        box.innerHTML = `<div class="empty">No alert has fired yet.</div>`;
        return;
      }
      box.innerHTML = d.items.map((t) => `
        <div class="trigger-item">
          <span><b>${esc(t.symbol)}</b> at <span class="num">${fmt.price(t.price)}</span></span>
          <span class="when">${fmt.datetime(t.triggered_at)}</span>
          <span class="muted">${esc(t.description)}${t.data_status === "SIMULATED" ? " (simulated)" : ""}</span>
          ${t.acknowledged_at ? `<span class="when">Acknowledged</span>`
            : `<button class="btn btn-sm" type="button" data-ack="${t.id}">Acknowledge</button>`}
        </div>`).join("");
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }

  // ---------------------------------------------------------------- health
  async function loadHealth() {
    try {
      const s = await App.api("/api/system/status");
      const m = s.monitor, p = s.provider;
      const snap = s.snapshot || {};
      const rows = [
        ["Monitor", m.running ? `<span class="up">Running</span>` : `<span class="down">${esc(m.message)}</span>`],
        ["Last check", m.last_beat ? fmt.ago(m.last_beat) : "never"],
        ["Price source", esc(p.label)],
        ["Market", esc(s.market_status.status)],
        ["Companies tracked", fmt.int(s.universe.count) + (s.universe.seed_rows ? ` <span class="warn-text">(starter list)</span>` : "")],
        ["Full-market snapshot", snap.at ? fmt.ago(snap.at) + (snap.count ? `, ${fmt.int(snap.count)} stocks` : "") : "not yet"],
      ];
      const errs = Object.entries(p.errors || {});
      $("#health").innerHTML = rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")
        + (errs.length ? `<div class="health-err"><dt>Last data error</dt><dd class="warn-text">${esc(errs.map(([k, v]) => k + ": " + v).join("; ").slice(0, 180))}</dd></div>` : "")
        + (m.last_error ? `<div class="health-err"><dt>Monitor error</dt><dd class="warn-text">${esc(m.last_error.slice(0, 160))}</dd></div>` : "");
    } catch (e) {
      $("#health").innerHTML = `<div><dt>Status</dt><dd class="down">${esc(e.message)}</dd></div>`;
    }
  }

  // ---------------------------------------------------------------- wiring
  document.addEventListener("DOMContentLoaded", async () => {
    if (!(await App.init({ page: "dashboard", title: "Dashboard" }))) return;
    document.addEventListener("overview", (e) => renderIndices(e.detail));

    $("#movers-seg").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-kind]");
      if (!b) return;
      moversKind = b.dataset.kind;
      $$("#movers-seg button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      loadMovers();
    });
    $("#triggers").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-ack]");
      if (!b) return;
      b.disabled = true;
      try { await App.api(`/api/alerts/triggers/${b.dataset.ack}/acknowledge`, { method: "POST" }); loadTriggers(); }
      catch (err) { App.toast(err.message, "error"); b.disabled = false; }
    });

    loadWatching(); loadMovers(); loadTriggers(); loadHealth();
    const refreshAlerts = App.debounce(() => { loadWatching(); loadTriggers(); }, 400);
    ["isa:alert_triggered", "isa:alert_acknowledged", "isa:alerts_changed", "isa:alert_rearmed"]
      .forEach((t) => document.addEventListener(t, refreshAlerts));
    document.addEventListener("isa:quotes", App.debounce(loadWatching, 1000));
    document.addEventListener("isa:monitor_cycle", App.debounce(loadHealth, 1000));
    setInterval(loadMovers, 60000);
  });
})();
