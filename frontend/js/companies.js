/*
 * All companies page: server-side paginated table over GET /api/stocks.
 * Every filter/sort change rebuilds the query string and refetches; nothing is
 * filtered in the browser, so it scales to the full ~5,000+ company list.
 */
(function () {
  "use strict";
  const { $, $$, esc, fmt } = App;
  const state = { q: "", sector: "", exchange: "", view: "all", sort: "mcap", order: "desc", page: 1, page_size: 50 };
  let seq = 0;

  function readUrl() {
    const p = new URLSearchParams(location.search);
    Object.keys(state).forEach((k) => { if (p.has(k)) state[k] = k === "page" ? +p.get(k) || 1 : p.get(k); });
  }
  function writeUrl() {
    const p = new URLSearchParams();
    Object.entries(state).forEach(([k, v]) => { if (v && !(k === "page" && v === 1) && k !== "page_size") p.set(k, v); });
    history.replaceState(null, "", "companies.html" + (p.toString() ? "?" + p : ""));
  }

  async function load() {
    writeUrl();
    const my = ++seq;
    const body = $("#co-body");
    body.innerHTML = `<tr><td colspan="8"><div class="skeleton"></div></td></tr>`;
    const qs = new URLSearchParams(Object.entries(state).filter(([, v]) => v !== "")).toString();
    try {
      const d = await App.api("/api/stocks?" + qs);
      if (my !== seq) return;
      renderNotice(d);
      if (!d.items.length) {
        body.innerHTML = `<tr><td colspan="8" class="empty">${state.view !== "all"
          ? "No prices stored yet for this view. Movers appear once the monitor has taken a market snapshot."
          : "No company matches these filters."}</td></tr>`;
      } else {
        body.innerHTML = d.items.map(row).join("");
      }
      const from = (d.page - 1) * d.page_size + 1, to = Math.min(d.total, d.page * d.page_size);
      $("#pg-info").textContent = d.total ? `${fmt.int(from)}–${fmt.int(to)} of ${fmt.int(d.total)} companies` : "0 companies";
      $("#pg-prev").disabled = d.page <= 1;
      $("#pg-next").disabled = to >= d.total;
      App.icons();
    } catch (e) {
      body.innerHTML = `<tr><td colspan="8" class="empty">${esc(e.message)}</td></tr>`;
    }
  }

  function row(s) {
    const q = s.quote;
    const dir = q ? fmt.dir(q.change) : "flat";
    const badge = q ? App.badge(q.display_status, fmt.datetime(q.exchange_ts || q.fetched_at)) : '<span class="muted">—</span>';
    return `<tr>
      <td><a class="co-name" href="search.html?id=${s.id}">${esc(s.company_name)}</a>
        <span class="co-codes">${s.nse_symbol ? `<b>${esc(s.nse_symbol)}</b>` : ""}${s.bse_code ? ` BSE ${esc(s.bse_code)}` : ""}</span></td>
      <td class="hide-sm"><span class="sector-chip">${esc(s.sector || "Others")}</span></td>
      <td class="r num">${q ? fmt.price(q.ltp) : "—"}${q ? `<span class="show-sm">${badge}</span>` : ""}</td>
      <td class="r">${q ? `<span class="chg ${dir}">${fmt.pct(q.pchange)}</span>` : "—"}</td>
      <td class="r num hide-sm">${q ? fmt.volume(q.volume) : "—"}</td>
      <td class="r num hide-sm">${fmt.mcap((q && q.market_cap_cr) || s.market_cap_cr)}</td>
      <td class="hide-sm">${badge}</td>
      <td class="r"><div class="row-actions">
        <a class="btn btn-sm btn-ghost btn-icon" href="alerts.html?stock=${s.id}" title="Create price alert" aria-label="Create price alert for ${esc(s.company_name)}"><i data-lucide="bell-plus"></i></a>
        <button class="btn btn-sm btn-ghost btn-icon" type="button" data-watch="${s.id}" title="Add to watchlist" aria-label="Add ${esc(s.company_name)} to watchlist"><i data-lucide="star"></i></button>
      </div></td></tr>`;
  }

  function renderNotice(d) {
    const box = $("#universe-notice");
    const sync = d.universe_sync;
    let html = "";
    if (sync && sync.ok === false) {
      const errs = Object.entries(sync.sources || {}).filter(([, v]) => !v.ok).map(([k, v]) => `${k.toUpperCase()}: ${v.error}`).join("; ");
      html = `<div class="notice notice-warn" style="margin-bottom:16px"><i data-lucide="triangle-alert"></i><div>
        <p><b>The full company list could not be downloaded from NSE/BSE</b>, so only a starter list of large companies is shown.
        The monitor retries every hour; you can also retry from Settings.</p><p class="hint">${esc(errs)}</p></div></div>`;
    }
    box.innerHTML = html;
  }

  function setSort(key) {
    if (state.sort === key) state.order = state.order === "desc" ? "asc" : "desc";
    else { state.sort = key; state.order = key === "name" ? "asc" : "desc"; }
    state.view = "all";
    syncControls();
    state.page = 1;
    load();
  }

  function syncControls() {
    $("#f-q").value = state.q;
    $("#f-sector").value = state.sector;
    $("#f-exchange").value = state.exchange;
    $$("#f-view button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === state.view)));
    $$("#co-table th.sortable").forEach((th) => {
      if (th.dataset.sort === state.sort && state.view === "all") th.setAttribute("aria-sort", state.order === "desc" ? "descending" : "ascending");
      else th.removeAttribute("aria-sort");
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    if (!(await App.init({ page: "companies", title: "All companies" }))) return;
    readUrl();
    try {
      const s = await App.api("/api/stocks/sectors");
      $("#f-sector").insertAdjacentHTML("beforeend", s.sectors.map((x) =>
        `<option value="${esc(x.name)}">${esc(x.name)} (${fmt.int(x.count)})</option>`).join(""));
    } catch (e) { /* the table will show the error */ }
    syncControls();

    $("#f-q").addEventListener("input", App.debounce(() => { state.q = $("#f-q").value.trim(); state.page = 1; load(); }, 300));
    $("#f-sector").addEventListener("change", (e) => { state.sector = e.target.value; state.page = 1; load(); });
    $("#f-exchange").addEventListener("change", (e) => { state.exchange = e.target.value; state.page = 1; load(); });
    $("#f-view").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-view]");
      if (!b) return;
      state.view = b.dataset.view; state.page = 1;
      syncControls(); load();
    });
    $$("#co-table th.sortable").forEach((th) => {
      th.tabIndex = 0;
      th.addEventListener("click", () => setSort(th.dataset.sort));
      th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSort(th.dataset.sort); } });
    });
    $("#pg-prev").addEventListener("click", () => { state.page = Math.max(1, state.page - 1); load(); window.scrollTo(0, 0); });
    $("#pg-next").addEventListener("click", () => { state.page += 1; load(); window.scrollTo(0, 0); });
    $("#co-body").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-watch]");
      if (!b) return;
      try { await App.api("/api/watchlist", { method: "POST", body: { stock_id: +b.dataset.watch } }); App.toast("Added to watchlist", "ok"); }
      catch (err) { App.toast(err.message, "error"); }
    });
    load();
  });
})();
