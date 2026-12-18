/*
 * Price alerts page.
 *
 * Left: create / edit form  -> POST /api/alerts  or  PUT /api/alerts/{id}
 * Right: alert list         -> GET /api/alerts?status=…   (+ pause / resume / reset / delete)
 *        triggered history  -> GET /api/alerts/triggers  (+ acknowledge)
 *
 * The browser never evaluates alerts. It only stores them on the server; the
 * background monitor (backend/services/stock_monitor.py) checks prices and fires.
 */
(function () {
  "use strict";
  const { $, $$, esc, fmt } = App;

  const CONDITIONS = [
    ["above", "Price goes above"],
    ["below", "Price goes below"],
    ["reaches", "Price reaches exactly"],
    ["pct_up", "Price rises by a percentage"],
    ["pct_down", "Price falls by a percentage"],
  ];
  const SHORT_CH = { sound: "Sound", browser: "Desktop", telegram: "Telegram", callmebot_call: "Telegram call",
    twilio_call: "Phone call", email: "Email", ntfy: "ntfy push", whatsapp: "WhatsApp" };

  const form = { stock: null, exchange: "NSE", condition: "above", frequency: "once", editing: null, price: null };
  let channels = [];          // from /api/notifications/channels
  let statusFilter = "";

  // ---------------------------------------------------------------- form
  function renderForm() {
    const f = $("#alert-form");
    const s = form.stock;
    const pct = form.condition === "pct_up" || form.condition === "pct_down";
    const chosen = form._channels || (form.editing ? form.editing.channels
      : ((App.settings && App.settings.default_channels) || ["sound", "browser", "telegram"]));
    f.innerHTML = `
      <div class="field">
        <label for="a-stock">Stock</label>
        ${s ? `<div class="picked-stock"><div><b>${esc(s.company_name)}</b>
              <small>${s.nse_symbol ? "NSE " + esc(s.nse_symbol) : ""}${s.nse_symbol && s.bse_code ? ", " : ""}${s.bse_code ? "BSE " + esc(s.bse_code) : ""}</small>
              <small id="a-price" style="display:block"></small></div>
              ${form.editing ? "" : '<button class="btn btn-sm btn-ghost" type="button" id="a-change">Change</button>'}</div>`
          : `<div class="ac-wrap"><input class="input" id="a-stock" placeholder="Search company, NSE symbol or BSE code"></div>`}
      </div>
      ${s && s.nse_symbol && s.bse_code ? `<div class="field"><span class="label">Exchange to watch</span>
        <div class="seg" id="a-ex" role="group" aria-label="Exchange">
          <button type="button" data-ex="NSE" aria-pressed="${form.exchange === "NSE"}">NSE</button>
          <button type="button" data-ex="BSE" aria-pressed="${form.exchange === "BSE"}">BSE</button></div></div>` : ""}
      <div class="field">
        <label for="a-cond">Alert me when</label>
        <select class="input" id="a-cond">${CONDITIONS.map(([v, l]) => `<option value="${v}" ${v === form.condition ? "selected" : ""}>${l}</option>`).join("")}</select>
      </div>
      ${pct ? `
        <div class="form-grid">
          <div class="field"><label for="a-pct">Change</label>
            <div class="input-prefix"><span>%</span><input class="input" id="a-pct" type="number" min="0.01" step="0.01" required value="${form.editing && form.editing.percent ? form.editing.percent : ""}"></div></div>
          <div class="field"><label for="a-base">Measured from</label>
            <div class="input-prefix"><span>₹</span><input class="input" id="a-base" type="number" min="0.05" step="0.05" placeholder="current price" value="${form.editing && form.editing.base_price ? form.editing.base_price : ""}"></div></div>
        </div>
        <p class="hint" id="a-pct-hint">Leave “measured from” empty to use the price at the moment you save.</p>`
      : `<div class="field"><label for="a-target">Target price</label>
          <div class="input-prefix"><span>₹</span><input class="input num" id="a-target" type="number" min="0.05" step="0.05" required value="${form._target || (form.editing ? form.editing.target_price : "")}"></div>
          <p class="hint" id="a-target-hint"></p></div>`}
      <div class="field">
        <span class="label">Notify me by</span>
        <div class="channel-grid" id="a-channels">${channels.map((c) => `
          <label class="channel-opt ${c.ready ? "" : "not-ready"}">
            <input type="checkbox" value="${c.channel}" ${chosen.includes(c.channel) ? "checked" : ""}>
            <span>${esc(c.label)}${c.ready ? "" : `<small>Needs ${esc(c.missing.join(" and "))}</small>`}</span>
          </label>`).join("")}</div>
        <p class="hint">Telegram, calls and email reach you even when your computer is off. Sound and desktop notifications only work while a PriceWatch tab is open and, on a phone, the screen is on. For a siren on a locked phone, use Phone push (ntfy).</p>
      </div>
      <div class="field">
        <span class="label">How often</span>
        <div class="seg" id="a-freq" role="group" aria-label="Frequency">
          <button type="button" data-freq="once" aria-pressed="${form.frequency === "once"}">Once</button>
          <button type="button" data-freq="recurring" aria-pressed="${form.frequency === "recurring"}">Every time it crosses</button>
        </div>
        <div id="a-cool-wrap" ${form.frequency === "recurring" ? "" : "hidden"} style="margin-top:10px">
          <label for="a-cool" class="hint">Wait at least this many minutes before alerting again</label>
          <input class="input" id="a-cool" type="number" min="0" max="1440" value="${form.editing ? form.editing.cooldown_minutes : 30}">
        </div>
      </div>
      <div class="field"><label for="a-note">Note (optional)</label>
        <input class="input" id="a-note" maxlength="255" placeholder="e.g. Buy 10 shares" value="${esc(form.editing && form.editing.note ? form.editing.note : "")}"></div>
      <button class="btn btn-primary btn-lg" type="submit" ${s ? "" : "disabled"}>${form.editing ? "Save changes" : "Create alert"}</button>`;

    $("#form-h").textContent = form.editing ? `Edit alert for ${form.editing.nse_symbol || form.editing.bse_code}` : "New alert";
    $("#form-cancel").hidden = !form.editing;

    if (!s) App.stockPicker($("#a-stock"), (st) => pickStock(st));
    else {
      const ch = $("#a-change");
      if (ch) ch.addEventListener("click", () => { form.stock = null; form.price = null; renderForm(); $("#a-stock").focus(); });
      showPrice();
    }
    const ex = $("#a-ex");
    if (ex) ex.addEventListener("click", (e) => {
      const b = e.target.closest("[data-ex]");
      if (!b) return;
      form.exchange = b.dataset.ex;
      $$("#a-ex button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      loadPrice();
    });
    $("#a-cond").addEventListener("change", (e) => { keepValues(); form.condition = e.target.value; renderForm(); });
    $("#a-freq").addEventListener("click", (e) => {
      const b = e.target.closest("[data-freq]");
      if (!b) return;
      form.frequency = b.dataset.freq;
      $$("#a-freq button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      $("#a-cool-wrap").hidden = form.frequency !== "recurring";
    });
    const tgt = $("#a-target");
    if (tgt) tgt.addEventListener("input", targetHint);
  }

  // keep typed values when the condition select re-renders the form
  function keepValues() {
    form._channels = $$("#a-channels input:checked").map((i) => i.value);
    const t = $("#a-target");
    if (t) form._target = t.value;
  }

  async function pickStock(s) {
    form.stock = s;
    form.exchange = s.nse_symbol ? "NSE" : "BSE";
    renderForm();
    loadPrice();
  }

  async function loadPrice() {
    form.price = null;
    showPrice("Fetching current price…");
    try {
      const d = await App.api(`/api/stocks/${form.stock.id}/quote?exchange=${form.exchange}`);
      form.price = d.quote;
      showPrice(d.ok ? null : "Live price unavailable: " + d.error);
    } catch (e) { showPrice(e.message); }
  }

  function showPrice(msg) {
    const el = $("#a-price");
    if (!el) return;
    const q = form.price;
    if (q) el.innerHTML = `Now <b class="num">${fmt.price(q.ltp)}</b> on ${form.exchange} ${App.badge(q.display_status, fmt.datetime(q.exchange_ts || q.fetched_at))}`
      + (msg ? `<br><span class="warn-text">${esc(msg)}</span>` : "");
    else el.textContent = msg || "";
    targetHint();
  }

  function targetHint() {
    const h = $("#a-target-hint"), t = $("#a-target");
    if (!h || !t) return;
    const v = parseFloat(t.value), q = form.price;
    if (!q || !v) { h.textContent = ""; return; }
    const diff = ((v - q.ltp) / q.ltp) * 100;
    let txt = `${fmt.pct(diff)} from the current price.`;
    if (form.condition === "above" && q.ltp >= v) txt = "The price is already above this target, so the alert will fire on the next check.";
    if (form.condition === "below" && q.ltp <= v) txt = "The price is already below this target, so the alert will fire on the next check.";
    h.textContent = txt;
  }

  async function submit(e) {
    e.preventDefault();
    if (!form.stock) return;
    const body = {
      condition: form.condition,
      exchange: form.exchange,
      channels: $$("#a-channels input:checked").map((i) => i.value),
      frequency: form.frequency,
      cooldown_minutes: parseInt($("#a-cool").value, 10) || 0,
      note: $("#a-note").value.trim() || null,
    };
    if (!body.channels.length) { App.toast("Choose at least one way to be notified", "warn"); return; }
    if (form.condition === "pct_up" || form.condition === "pct_down") {
      body.percent = parseFloat($("#a-pct").value);
      const base = parseFloat($("#a-base").value);
      if (base) body.base_price = base;
      if (!body.percent) { App.toast("Enter the percentage change", "warn"); $("#a-pct").focus(); return; }
    } else {
      body.target_price = parseFloat($("#a-target").value);
      if (!body.target_price) { App.toast("Enter a target price", "warn"); $("#a-target").focus(); return; }
    }
    const notReady = channels.filter((c) => body.channels.includes(c.channel) && !c.ready);
    const btn = $("#alert-form button[type=submit]");
    btn.disabled = true;
    try {
      let res;
      if (form.editing) {
        res = await App.api("/api/alerts/" + form.editing.id, { method: "PUT", body });
        App.toast("Alert saved", "ok");
      } else {
        body.stock_id = form.stock.id;
        res = await App.api("/api/alerts", { method: "POST", body });
        App.toast(`Alert created: ${res.alert.description}`, "ok");
      }
      if (res.warning) App.toast(res.warning, "warn");
      if (notReady.length) App.toast(`Not set up yet, will be skipped: ${notReady.map((c) => SHORT_CH[c.channel]).join(", ")}. Finish them in Settings.`, "warn");
      resetForm();
      loadAlerts();
    } catch (err) {
      App.toast(err.message, "error");
    } finally { btn.disabled = false; }
  }

  function resetForm() {
    Object.assign(form, { stock: null, exchange: "NSE", condition: "above", frequency: "once", editing: null, price: null,
      _channels: null, _target: null });
    renderForm();
  }

  function edit(a) {
    form.editing = a;
    form._channels = null; form._target = null;
    form.stock = { id: a.stock_id, company_name: a.company_name, nse_symbol: a.nse_symbol, bse_code: a.bse_code };
    form.exchange = a.exchange;
    form.condition = a.condition;
    form.frequency = a.frequency;
    renderForm();
    loadPrice();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // ---------------------------------------------------------------- list
  let alertsById = {};
  async function loadAlerts() {
    const box = $("#alert-list");
    try {
      const d = await App.api("/api/alerts" + (statusFilter ? "?status=" + statusFilter : ""));
      alertsById = Object.fromEntries(d.items.map((a) => [a.id, a]));
      $("#list-sub").textContent = d.items.length ? `${d.items.length} shown` : "";
      if (!d.items.length) {
        box.innerHTML = `<div class="empty">${statusFilter ? "No alerts with this status." : "No alerts yet. Create one with the form."}</div>`;
        return;
      }
      box.innerHTML = `<table class="data alert-table"><thead><tr><th>Stock and condition</th><th>Current vs target</th>
        <th>Notify by</th><th>Status</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>
        ${d.items.map((a) => `<tr>
          <td class="c-stock"><a class="co-name" href="search.html?id=${a.stock_id}">${esc(a.nse_symbol || a.bse_code)}</a>
            <span class="alert-sub">${esc(a.description)} on ${a.exchange}${a.frequency === "recurring" ? ", repeats" : ""}</span>
            ${a.note ? `<span class="alert-sub">${esc(a.note)}</span>` : ""}</td>
          <td class="ladder-cell">${App.ladder(a, { compact: true })}
            <span class="alert-sub">${a.last_checked_at ? "Checked " + fmt.ago(a.last_checked_at) : "Not checked yet"}
            ${a.last_price_status ? " " + App.badge(a.quote ? a.quote.display_status : a.last_price_status) : ""}</span></td>
          <td class="c-ch"><span class="alert-sub"><span class="c-ch-label">Notify by: </span>${a.channels.map((c) => SHORT_CH[c] || c).join(", ")}</span></td>
          <td class="c-status"><span class="tag tag-${a.status}">${a.status === "active" ? "Watching" : a.status === "paused" ? "Paused" : "Triggered"}</span>
            ${a.trigger_count ? `<span class="alert-sub">Fired ${a.trigger_count}×</span>` : ""}</td>
          <td class="r c-act"><div class="row-actions">
            ${a.status === "active" ? btn("pause", a.id, "pause", "Pause") : ""}
            ${a.status === "paused" ? btn("resume", a.id, "play", "Resume") : ""}
            ${a.status === "triggered" ? btn("reset", a.id, "rotate-ccw", "Re-arm this alert") : ""}
            ${btn("edit", a.id, "pencil", "Edit")}
            ${btn("delete", a.id, "trash-2", "Delete")}
          </div></td></tr>`).join("")}</tbody></table>`;
      App.icons();
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }
  const btn = (act, id, icon, label) =>
    `<button class="btn btn-sm btn-ghost btn-icon" type="button" data-act="${act}" data-id="${id}" title="${label}" aria-label="${label}"><i data-lucide="${icon}"></i></button>`;

  async function act(action, id) {
    const a = alertsById[id];
    try {
      if (action === "edit") { edit(a); return; }
      if (action === "delete") {
        const m = App.modal(`<div class="modal-head"><h2>Delete this alert?</h2></div>
          <div class="modal-body"><p>${esc(a.nse_symbol || a.bse_code)}: ${esc(a.description)}. Its trigger history is deleted too.</p></div>
          <div class="modal-foot"><button class="btn btn-ghost" data-close type="button">Keep it</button>
          <button class="btn btn-danger" id="confirm-del" type="button">Delete alert</button></div>`);
        $("#confirm-del", m.el).addEventListener("click", async () => {
          try { await App.api("/api/alerts/" + id, { method: "DELETE" }); App.toast("Alert deleted", "ok"); loadAlerts(); }
          catch (e) { App.toast(e.message, "error"); }
          m.close();
        });
        return;
      }
      const res = await App.api(`/api/alerts/${id}/${action}`, { method: "POST" });
      App.toast({ pause: "Alert paused", resume: "Alert resumed", reset: "Alert re-armed" }[action], "ok");
      if (res.warning) App.toast(res.warning, "warn");
      loadAlerts();
    } catch (e) { App.toast(e.message, "error"); }
  }

  // ---------------------------------------------------------------- triggers
  async function loadTriggers() {
    const box = $("#trigger-list");
    try {
      const d = await App.api("/api/alerts/triggers?limit=50");
      if (!d.items.length) { box.innerHTML = `<div class="empty">No alert has fired yet.</div>`; return; }
      box.innerHTML = `<table class="data stack"><thead><tr><th>When</th><th>Stock</th><th class="r">Detected price</th>
        <th class="hide-sm">Condition</th><th>Price data</th><th>Acknowledged</th></tr></thead><tbody>
        ${d.items.map((t) => `<tr>
          <td data-label="When">${fmt.datetime(t.triggered_at)}</td>
          <td data-label="Stock"><b>${esc(t.symbol)}</b> <span class="alert-sub">${t.exchange}</span></td>
          <td class="r num" data-label="Detected price">${fmt.price(t.price)}</td>
          <td class="hide-sm" data-label="Condition"><span class="alert-sub">${esc(t.description)}</span></td>
          <td data-label="Price data">${App.badge(t.data_status === "LIVE" || t.data_status === "SIMULATED" || t.data_status === "EOD" ? t.data_status : "DELAYED")}
            ${t.data_status === "SIMULATED" ? "" : `<span class="alert-sub">${esc(App.SOURCE_LABELS[t.data_source] || t.data_source || "")}</span>`}</td>
          <td data-label="Acknowledged">${t.acknowledged_at ? `<span class="alert-sub">${fmt.datetime(t.acknowledged_at)}${t.ack_via ? " via " + esc(t.ack_via) : ""}</span>`
            : `<button class="btn btn-sm" type="button" data-ack="${t.id}">Acknowledge</button>`}
            ${t.reminders_sent ? `<span class="alert-sub" style="display:block">${t.reminders_sent} reminder${t.reminders_sent > 1 ? "s" : ""} sent</span>` : ""}</td>
        </tr>`).join("")}</tbody></table>`;
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }

  // ---------------------------------------------------------------- init
  document.addEventListener("DOMContentLoaded", async () => {
    if (!(await App.init({ page: "alerts", title: "Price alerts" }))) return;
    try {
      const [ch, st] = await Promise.all([App.api("/api/notifications/channels"), App.api("/api/settings")]);
      channels = ch.channels;
      App.settings = st;
    } catch (e) { App.toast(e.message, "error"); }
    renderForm();
    $("#alert-form").addEventListener("submit", submit);
    $("#form-cancel").addEventListener("click", resetForm);

    const p = new URLSearchParams(location.search);
    if (p.get("stock")) {
      try {
        const s = await App.api("/api/stocks/" + p.get("stock"));
        await pickStock(s);
        if (p.get("ex") === "BSE" && s.bse_code) { form.exchange = "BSE"; renderForm(); loadPrice(); }
      } catch (e) { App.toast(e.message, "error"); }
    }

    $("#st-seg").addEventListener("click", (e) => {
      const b = e.target.closest("[data-st]");
      if (!b) return;
      statusFilter = b.dataset.st;
      $$("#st-seg button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      loadAlerts();
    });
    $("#alert-list").addEventListener("click", (e) => {
      const b = e.target.closest("[data-act]");
      if (b) act(b.dataset.act, +b.dataset.id);
    });
    $("#trigger-list").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-ack]");
      if (!b) return;
      b.disabled = true;
      try { await App.api(`/api/alerts/triggers/${b.dataset.ack}/acknowledge`, { method: "POST" }); loadTriggers(); }
      catch (err) { App.toast(err.message, "error"); b.disabled = false; }
    });
    $("#ack-all").addEventListener("click", async () => {
      try { const r = await App.api("/api/alerts/acknowledge-all", { method: "POST" }); App.toast(`${r.acknowledged} acknowledged`, "ok"); loadTriggers(); }
      catch (e) { App.toast(e.message, "error"); }
    });

    loadAlerts(); loadTriggers();
    const refresh = App.debounce(() => { loadAlerts(); loadTriggers(); }, 400);
    ["isa:alert_triggered", "isa:alert_acknowledged", "isa:alerts_changed", "isa:alert_rearmed"].forEach((t) => document.addEventListener(t, refresh));
    document.addEventListener("isa:monitor_cycle", App.debounce(loadAlerts, 2000));
  });
})();
