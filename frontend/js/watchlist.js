/*
 * Watchlist page: GET/POST/DELETE /api/watchlist.
 * Prices come from the quotes table; the monitor refreshes them while the market
 * is open, and the SSE "quotes" event tells this page to re-render.
 */
(function () {
  "use strict";
  const { $, esc, fmt } = App;

  async function load() {
    const box = $("#wl");
    try {
      const d = await App.api("/api/watchlist");
      if (!d.items.length) {
        box.innerHTML = `<div class="empty">Your watchlist is empty. Search above to add a company.</div>`;
        return;
      }
      box.innerHTML = `<table class="data"><thead><tr><th>Company</th><th class="r">Price</th><th class="r">Change</th>
        <th class="r hide-sm">Day range</th><th class="r hide-sm">Volume</th><th class="hide-sm">Data</th><th><span class="sr-only">Actions</span></th></tr></thead>
        <tbody>${d.items.map((s) => {
          const q = s.quote;
          const dir = q ? fmt.dir(q.change) : "flat";
          const badge = q ? App.badge(q.display_status, fmt.datetime(q.exchange_ts || q.fetched_at)) : App.badge("UNAVAILABLE");
          return `<tr>
            <td><a class="co-name" href="search.html?id=${s.id}">${esc(s.company_name)}</a>
              <span class="co-codes">${s.nse_symbol ? `<b>${esc(s.nse_symbol)}</b>` : ""}${s.bse_code ? ` BSE ${esc(s.bse_code)}` : ""}</span></td>
            <td class="r num">${q ? fmt.price(q.ltp) : "—"}<span class="show-sm">${badge}</span></td>
            <td class="r">${q ? `<span class="chg ${dir}"><span class="hide-sm">${fmt.change(q.change)} (</span>${fmt.pct(q.pchange)}<span class="hide-sm">)</span></span>` : "—"}</td>
            <td class="r num hide-sm">${q && q.low ? fmt.num(q.low) + " – " + fmt.num(q.high) : "—"}</td>
            <td class="r num hide-sm">${q ? fmt.volume(q.volume) : "—"}</td>
            <td class="hide-sm">${badge}</td>
            <td class="r"><div class="row-actions">
              <a class="btn btn-sm btn-ghost btn-icon" href="alerts.html?stock=${s.id}" title="Create price alert" aria-label="Create price alert"><i data-lucide="bell-plus"></i></a>
              <button class="btn btn-sm btn-ghost btn-icon" type="button" data-remove="${s.id}" title="Remove" aria-label="Remove ${esc(s.company_name)}"><i data-lucide="x"></i></button>
            </div></td></tr>`;
        }).join("")}</tbody></table>`;
      App.icons();
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }

  document.addEventListener("DOMContentLoaded", async () => {
    if (!(await App.init({ page: "watchlist", title: "My watchlist" }))) return;
    App.stockPicker($("#add-q"), async (s) => {
      try {
        await App.api("/api/watchlist", { method: "POST", body: { stock_id: s.id } });
        App.toast(`${s.company_name} added`, "ok");
        load();
      } catch (e) { App.toast(e.message, "error"); }
    });
    $("#wl").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-remove]");
      if (!b) return;
      try { await App.api("/api/watchlist/" + b.dataset.remove, { method: "DELETE" }); load(); }
      catch (err) { App.toast(err.message, "error"); }
    });
    load();
    document.addEventListener("isa:quotes", App.debounce(load, 1500));
    setInterval(load, 60000);
  });
})();
