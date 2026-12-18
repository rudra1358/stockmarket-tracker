/*
 * Settings page.
 *   GET  /api/settings              -> fill the form (secrets are never sent: only true/false "integrations")
 *   PUT  /api/settings              -> save (server validates phone, email, chat ID, topic…)
 *   GET  /api/notifications/channels-> readiness list on the right
 *   POST /api/settings/test/{ch}    -> send a REAL test and show what the provider answered
 *   POST /api/system/sync-universe, /refresh-snapshot, /simulate-price  (maintenance + test mode)
 */
(function () {
  "use strict";
  const { $, $$, esc, fmt } = App;
  const SOUNDS = [["siren", "Siren (rising and falling)"], ["alarm", "Alarm clock (fast beeps)"],
    ["beacon", "Beacon (two-tone)"], ["chime", "Chime (gentle)"], ["pulse", "Pulse (low, steady)"]];
  let S = null;           // settings from the server
  let simStock = null;

  const field = (id, label, value, attrs, hint) => `<div class="field"><label for="${id}">${label}</label>
    <input class="input" id="${id}" value="${esc(value == null ? "" : value)}" ${attrs || ""}>${hint ? `<p class="hint">${hint}</p>` : ""}</div>`;

  function render() {
    const f = $("#settings-form");
    const prov = S.provider;
    const chosen = S.default_channels || [];
    f.innerHTML = `
      <section class="panel"><div class="panel-head"><h2>Where to reach you</h2></div><div class="panel-body form-grid">
        ${field("s-name", "Your name", S.name, 'maxlength="120"')}
        ${field("s-email", "Email address", S.email, 'type="email" autocomplete="email"', "Alerts by email need the SMTP settings in .env.")}
        ${field("s-phone", "Mobile number", S.phone_number, 'type="tel" placeholder="+91 98765 43210"', "For Twilio calls. 10-digit numbers get +91 added.")}
        ${field("s-wa", "WhatsApp number", S.whatsapp_number, 'type="tel" placeholder="same as mobile if empty"')}
      </div></section>

      <section class="panel"><div class="panel-head"><h2>Telegram, calls and phone push</h2><span class="sub">All free</span></div><div class="panel-body form-grid">
        ${field("s-chat", "Telegram chat ID", S.telegram_chat_id, 'inputmode="numeric" placeholder="e.g. 123456789"',
          "Open your bot in Telegram and send <b>/id</b>. It replies with this number.")}
        ${field("s-cmb", "Telegram username for voice calls", S.callmebot_username, 'placeholder="@yourname"',
          "CallMeBot rings your Telegram app and reads the alert aloud. First send <b>/start</b> to <b>@CallMeBot_txtbot</b> once to allow it.")}
        <div class="field span-2"><label for="s-ntfy">ntfy topic for phone push</label>
          <div style="display:flex;gap:8px"><input class="input" id="s-ntfy" value="${esc(S.ntfy_topic || "")}" placeholder="a long secret name">
          <button class="btn" type="button" id="ntfy-gen">Generate</button></div>
          <p class="hint">Install the free ntfy app and subscribe to <span class="mono" id="ntfy-url">${esc(S.ntfy_server)}/${esc(S.ntfy_topic || "your-topic")}</span>. Alerts are sent as <b>urgent</b>, so they work with the screen locked. For a siren: in the ntfy app open the topic → Notification settings → pick an alarm sound for urgent messages, allow it to override Do Not Disturb, and turn on the app's option to keep alerting for the highest priority until you tap it. Anyone who knows the topic can read it, so keep it random.</p></div>
      </div></section>

      <section class="panel"><div class="panel-head"><h2>Alarm and defaults</h2></div><div class="panel-body alert-form">
        <div class="form-grid">
          <div class="field"><label for="s-sound">Alarm sound</label>
            <div style="display:flex;gap:8px"><select class="input" id="s-sound">${SOUNDS.map(([v, l]) => `<option value="${v}" ${v === S.alert_sound ? "selected" : ""}>${l}</option>`).join("")}</select>
            <button class="btn" type="button" id="sound-preview"><i data-lucide="volume-2"></i> Play</button></div></div>
          <div class="field"><label for="s-vol">Volume <span id="vol-out" class="num">${S.volume}%</span></label>
            <input id="s-vol" type="range" min="0" max="100" step="5" value="${S.volume}" style="width:100%;accent-color:var(--mari)"></div>
        </div>
        <p class="hint">The alarm keeps sounding until you press Acknowledge. Browsers only allow sound after you have clicked somewhere on the page once.</p>
        <div class="field"><span class="label">Pre-selected for new alerts</span>
          <div class="channel-grid" id="s-defch"></div></div>
      </div></section>

      <section class="panel"><div class="panel-head"><h2>Repeats until you acknowledge</h2></div><div class="panel-body form-grid">
        ${field("s-rem-int", "Remind me every (minutes)", S.reminder_interval_min, 'type="number" min="1" max="120"')}
        ${field("s-rem-max", "Maximum reminders", S.max_reminders, 'type="number" min="0" max="20"', "0 turns reminders off.")}
        ${field("s-call-max", "Phone call attempts per alert", S.call_max_attempts, 'type="number" min="1" max="5"', "Twilio only: calls again if you do not pick up.")}
        ${field("s-call-gap", "Minutes between call attempts", S.call_retry_interval_min, 'type="number" min="1" max="30"')}
        <div class="field"><label for="s-voice">Voice call language</label>
          <select class="input" id="s-voice"><option value="en-IN" ${S.voice_language === "en-IN" ? "selected" : ""}>English (India)</option>
          <option value="hi-IN" ${S.voice_language === "hi-IN" ? "selected" : ""}>Hindi voice</option></select></div>
      </div></section>

      <section class="panel"><div class="panel-head"><h2>Price data</h2><span class="sub">Using ${esc(prov.label)}</span></div><div class="panel-body alert-form">
        <div class="provider-cards">
          ${["auto", ...Object.keys(prov.available)].map((k) => {
            const info = k === "auto" ? { label: "Server default", cost: "Free",
              notes: `Follow MARKET_DATA_PROVIDER in .env (now “${prov.configured_env}”). “auto” there means Angel One if its keys are set, otherwise the NSE/BSE website.`,
              configured: true } : prov.available[k];
            return `<label class="provider-opt"><input type="radio" name="prov" value="${k}" ${S.data_provider === k ? "checked" : ""} ${info.configured ? "" : "disabled"}>
              <b>${esc(info.label)}</b><small>${esc(info.cost)}. ${esc(info.notes)}${info.configured ? "" : " <span class=\"warn-text\">Add ANGEL_* keys to .env to enable.</span>"}</small></label>`;
          }).join("")}
        </div>
        <div class="form-grid">
          ${field("s-poll", "Check prices every (seconds) while the market is open", S.poll_interval_sec, 'type="number" min="5" max="300"',
            "15 seconds is gentle on the free sources. Going lower risks being blocked.")}
          ${field("s-closed", "Check every (seconds) while the market is closed", S.closed_market_interval_sec, 'type="number" min="60" max="3600"')}
        </div>
      </div></section>

      <section class="panel"><div class="panel-head"><h2>Appearance</h2></div><div class="panel-body">
        <div class="seg" id="s-theme" role="group" aria-label="Theme">
          <button type="button" data-theme="dark" aria-pressed="${S.theme !== "light"}">Dark</button>
          <button type="button" data-theme="light" aria-pressed="${S.theme === "light"}">Light</button></div>
      </div></section>

      <div class="save-bar"><button class="btn btn-primary btn-lg" type="submit">Save settings</button></div>`;
    App.icons();

    $("#s-vol").addEventListener("input", (e) => { $("#vol-out").textContent = e.target.value + "%"; });
    $("#sound-preview").addEventListener("click", () => {
      window.AlarmSound.unlock();
      window.AlarmSound.preview($("#s-sound").value, +$("#s-vol").value);
    });
    $("#ntfy-gen").addEventListener("click", () => {
      const a = new Uint8Array(9); crypto.getRandomValues(a);
      const t = "pricewatch-" + Array.from(a, (b) => b.toString(36).padStart(2, "0")).join("").slice(0, 14);
      $("#s-ntfy").value = t;
      $("#ntfy-url").textContent = S.ntfy_server + "/" + t;
    });
    $("#s-ntfy").addEventListener("input", (e) => { $("#ntfy-url").textContent = S.ntfy_server + "/" + (e.target.value || "your-topic"); });
    $("#s-theme").addEventListener("click", (e) => {
      const b = e.target.closest("[data-theme]");
      if (!b) return;
      $$("#s-theme button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      App.applyTheme(b.dataset.theme);
    });
    renderDefaultChannels(chosen);
  }

  let channelInfo = [];
  function renderDefaultChannels(chosen) {
    const box = $("#s-defch");
    if (!box) return;
    box.innerHTML = channelInfo.map((c) => `<label class="channel-opt ${c.ready ? "" : "not-ready"}">
      <input type="checkbox" value="${c.channel}" ${chosen.includes(c.channel) ? "checked" : ""}>
      <span>${esc(c.label)}${c.ready ? "" : `<small>Needs ${esc(c.missing.join(" and "))}</small>`}</span></label>`).join("");
  }

  const num = (id) => { const v = $(id).value.trim(); return v === "" ? null : parseInt(v, 10); };

  async function save(e) {
    e.preventDefault();
    const body = {
      name: $("#s-name").value.trim() || null,
      email: $("#s-email").value.trim(),
      phone_number: $("#s-phone").value.trim(),
      whatsapp_number: $("#s-wa").value.trim(),
      telegram_chat_id: $("#s-chat").value.trim(),
      callmebot_username: $("#s-cmb").value.trim(),
      ntfy_topic: $("#s-ntfy").value.trim(),
      alert_sound: $("#s-sound").value,
      volume: +$("#s-vol").value,
      default_channels: $$("#s-defch input:checked").map((i) => i.value),
      reminder_interval_min: num("#s-rem-int"),
      max_reminders: num("#s-rem-max"),
      call_max_attempts: num("#s-call-max"),
      call_retry_interval_min: num("#s-call-gap"),
      voice_language: $("#s-voice").value,
      poll_interval_sec: num("#s-poll"),
      closed_market_interval_sec: num("#s-closed"),
      theme: document.documentElement.dataset.theme,
    };
    const prov = $("input[name=prov]:checked");
    if (prov) body.data_provider = prov.value;
    Object.keys(body).forEach((k) => { if (body[k] === null && k !== "name") delete body[k]; });
    const btn = $(".save-bar button");
    btn.disabled = true;
    try {
      const providerChanged = body.data_provider && body.data_provider !== S.data_provider;
      S = await App.api("/api/settings", { method: "PUT", body });
      App.settings = S;
      App.toast("Settings saved", "ok");
      if (providerChanged) App.toast("Price source changed. The monitor is switching now.", "info");
      render();
      loadChannels();
      loadSystem();
    } catch (err) {
      App.toast(err.message, "error");
    } finally { btn.disabled = false; }
  }

  // ---------------------------------------------------------------- right column
  async function loadChannels() {
    try {
      const d = await App.api("/api/notifications/channels");
      channelInfo = d.channels;
      $("#chan-status").innerHTML = d.channels.map((c) => `
        <div class="chan-line" data-ch="${c.channel}">
          <b><span class="ready-dot ${c.ready ? "on" : ""}"></span>${esc(c.label)}</b>
          <button class="btn btn-sm" type="button" data-test="${c.channel}" ${c.ready ? "" : "disabled"}>Send test</button>
          <small>${c.ready ? "Ready" : "Needs " + esc(c.missing.join(" and "))}</small>
          <div class="test-result" aria-live="polite"></div>
        </div>`).join("");
      if (S) renderDefaultChannels($$("#s-defch input").length ? $$("#s-defch input:checked").map((i) => i.value) : S.default_channels);
    } catch (e) {
      $("#chan-status").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }

  async function test(ch, btn) {
    const out = btn.closest(".chan-line").querySelector(".test-result");
    btn.disabled = true;
    out.innerHTML = `<span class="muted">Sending…</span>`;
    if (ch === "sound") window.AlarmSound.unlock();
    try {
      const r = await App.api("/api/settings/test/" + ch, { method: "POST" });
      const ok = r.status === "delivered" || r.status === "sent";
      out.innerHTML = `<span class="tag tag-${r.status}">${esc(r.status)}</span> `
        + (ok ? (r.status === "sent" ? "The provider accepted it. Check that it arrived." : "Confirmed by the provider.")
          : `<span class="warn-text">${esc(r.error || "Failed")}</span>`);
    } catch (e) {
      out.innerHTML = `<span class="warn-text">${esc(e.message)}</span>`;
    } finally { btn.disabled = false; }
  }

  async function loadSystem() {
    try {
      const s = await App.api("/api/system/status");
      const sync = s.universe.last_sync || {};
      const snap = s.snapshot || {};
      const bc = s.bhavcopy || {};
      const rows = [
        ["Monitor", s.monitor.running ? `<span class="up">Running</span>` : `<span class="down">${esc(s.monitor.message)}</span>`],
        ["Price source", esc(s.provider.label)],
        ["Companies", fmt.int(s.universe.count) + (s.universe.seed_rows ? ` <span class="warn-text">(starter list)</span>` : "")],
        ["List updated", sync.finished_at ? fmt.ago(sync.finished_at) : sync.ok === false ? `<span class="warn-text">failed</span>` : "never"],
        ["Market snapshot", snap.at ? fmt.ago(snap.at) : "not yet"],
        ["End-of-day file", bc.date ? esc(bc.date) : "not loaded"],
        ["NSE connection", s.provider.active === "simulated" ? "not used" : s.http_clients.nse.open
          ? `<span class="warn-text">paused ${s.http_clients.nse.retry_in_sec}s after errors</span>`
          : s.http_clients.nse.fail_streak ? `<span class="warn-text">${s.http_clients.nse.fail_streak} recent errors</span>` : "OK"],
        ["Login", s.auth_enabled ? "Password on" : `<span class="warn-text">No password (set APP_PASSWORD)</span>`],
      ];
      $("#sys").innerHTML = rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
      $("#sim-panel").hidden = s.provider.active !== "simulated";
    } catch (e) {
      $("#sys").innerHTML = `<div><dt>Status</dt><dd class="down">${esc(e.message)}</dd></div>`;
    }
  }

  async function runJob(btn, path, done) {
    btn.disabled = true;
    const old = btn.innerHTML;
    btn.textContent = "Working…";
    try { const r = await App.api(path, { method: "POST" }); App.toast(done(r), r.ok === false ? "warn" : "ok"); loadSystem(); }
    catch (e) { App.toast(e.message, "error"); }
    finally { btn.disabled = false; btn.innerHTML = old; App.icons(); }
  }

  // ---------------------------------------------------------------- init
  document.addEventListener("DOMContentLoaded", async () => {
    if (!(await App.init({ page: "settings", title: "Settings" }))) return;
    try {
      [S] = await Promise.all([App.api("/api/settings"), loadChannels()]);
      App.settings = S;
      render();
    } catch (e) {
      $("#settings-form").innerHTML = `<div class="notice notice-error"><i data-lucide="circle-x"></i><div><p>${esc(e.message)}</p></div></div>`;
      App.icons();
    }
    loadSystem();
    $("#settings-form").addEventListener("submit", save);
    $("#chan-status").addEventListener("click", (e) => { const b = e.target.closest("[data-test]"); if (b) test(b.dataset.test, b); });
    $("#sync-btn").addEventListener("click", (e) => runJob(e.currentTarget, "/api/system/sync-universe",
      (r) => r.ok ? `Company list updated: ${fmt.int(r.total_active)} companies` : (r.message || "Sync failed")));
    $("#snap-btn").addEventListener("click", (e) => runJob(e.currentTarget, "/api/system/refresh-snapshot",
      (r) => r.count ? `Prices refreshed for ${fmt.int(r.count)} stocks` : r.bhavcopy ? `Loaded end-of-day prices for ${r.bhavcopy.date}` : (r.error || r.bhavcopy_error || "No prices returned")));

    App.stockPicker($("#sim-q"), (s) => { simStock = s; $("#sim-go").disabled = false; }, { keepText: true });
    $("#sim-go").addEventListener("click", async () => {
      const price = parseFloat($("#sim-price").value);
      if (!simStock || !price) { App.toast("Pick a stock and enter a price", "warn"); return; }
      try {
        await App.api("/api/system/simulate-price", { method: "POST", body: { stock_id: simStock.id, exchange: simStock.nse_symbol ? "NSE" : "BSE", price } });
        App.toast(`${simStock.nse_symbol || simStock.company_name} will show a simulated ${fmt.price(price)} on the next check`, "ok");
      } catch (e) { App.toast(e.message, "error"); }
    });
  });
})();
