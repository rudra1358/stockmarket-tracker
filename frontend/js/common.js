/*
 * Shared front-end core (loaded by every page).
 *
 *  App.api(path, opts)     fetch wrapper -> JSON, redirects to login on 401
 *  App.fmt.*               ₹ / % / volume / time formatters (Indian grouping)
 *  App.badge(status)       data-freshness badge: LIVE, CLOSED, STALE, EOD, SIMULATED
 *  App.ladder(alert)       the price-ladder graphic used for alerts
 *  App.stockPicker(el,cb)  autocomplete search box
 *  App.events              Server-Sent Events -> alarms, live prices, heartbeat
 *  App.alarm               loud sound + popup + desktop notification on trigger
 *
 * Pages call App.init({page, title}) and then do their own work.
 */
(function () {
  "use strict";

  const App = {};
  window.App = App;

  // ------------------------------------------------------------------ utils
  App.$ = (sel, root) => (root || document).querySelector(sel);
  App.$$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  App.esc = function (v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  };

  App.h = function (html) {
    const t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  };

  App.icons = function () {
    if (window.lucide) window.lucide.createIcons({ attrs: { "stroke-width": 1.75 } });
  };

  App.debounce = function (fn, ms) {
    let t;
    return function (...a) { clearTimeout(t); t = setTimeout(() => fn.apply(this, a), ms); };
  };

  // ------------------------------------------------------------------ API
  App.api = async function (path, opts) {
    opts = opts || {};
    const init = { method: opts.method || "GET", headers: {}, credentials: "same-origin" };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (e) {
      throw new Error("Cannot reach the server. Is the backend running?");
    }
    if (res.status === 401 && !location.pathname.endsWith("login.html")) {
      location.href = "login.html?next=" + encodeURIComponent(location.pathname + location.search);
      throw new Error("Login required");
    }
    let data = null;
    const text = await res.text();
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = { detail: text }; }
    if (!res.ok) {
      const msg = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))
        : "Request failed (" + res.status + ")";
      const err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return data;
  };

  // ------------------------------------------------------------------ formatting
  const inrFmt = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const intFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

  App.fmt = {
    price(v) { return v == null || isNaN(v) ? "—" : "₹" + inrFmt.format(v); },
    num(v) { return v == null || isNaN(v) ? "—" : inrFmt.format(v); },
    int(v) { return v == null || isNaN(v) ? "—" : intFmt.format(v); },
    change(v) {
      if (v == null || isNaN(v)) return "—";
      return (v > 0 ? "+" : v < 0 ? "−" : "") + inrFmt.format(Math.abs(v));
    },
    pct(v) {
      if (v == null || isNaN(v)) return "—";
      return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2) + "%";
    },
    /** Indian short scale: 1.25 Cr, 34.5 L, 12.3 K */
    volume(v) {
      if (v == null || isNaN(v)) return "—";
      if (v >= 1e7) return (v / 1e7).toFixed(2) + " Cr";
      if (v >= 1e5) return (v / 1e5).toFixed(2) + " L";
      if (v >= 1e3) return (v / 1e3).toFixed(1) + " K";
      return intFmt.format(v);
    },
    /** market cap given in ₹ crore */
    mcap(cr) {
      if (cr == null || isNaN(cr)) return "—";
      if (cr >= 1e5) return "₹" + (cr / 1e5).toFixed(2) + " L Cr";
      return "₹" + intFmt.format(cr) + " Cr";
    },
    time(iso) {
      if (!iso) return "—";
      return new Date(iso).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    },
    datetime(iso) {
      if (!iso) return "—";
      return new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short",
        hour: "2-digit", minute: "2-digit" });
    },
    ago(iso) {
      if (!iso) return "never";
      const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
      if (s < 60) return s + "s ago";
      if (s < 3600) return Math.round(s / 60) + " min ago";
      if (s < 86400) return Math.round(s / 3600) + " h ago";
      return Math.round(s / 86400) + " d ago";
    },
    dir(v) { return v > 0 ? "up" : v < 0 ? "down" : "flat"; },
  };

  const STATUS_TEXT = {
    LIVE: ["Live", "Real-time exchange price, fetched just now"],
    CLOSED: ["Closed", "Market is closed. Showing the last traded price of the session"],
    STALE: ["Stale", "This price has not refreshed recently - the data source may be failing"],
    EOD: ["End of day", "Official closing price from the exchange's end-of-day file, not live"],
    DELAYED: ["Delayed", "Delayed price from the data source"],
    SIMULATED: ["Simulated", "TEST MODE: a fake price, not real market data"],
    HISTORICAL: ["Historical", "Historical data"],
    UNAVAILABLE: ["No data", "Market data unavailable right now"],
  };

  App.badge = function (status, extraTitle) {
    const s = (status || "UNAVAILABLE").toUpperCase();
    const [text, title] = STATUS_TEXT[s] || [s, ""];
    return `<span class="badge badge-${s.toLowerCase()}" title="${App.esc(title + (extraTitle ? " · " + extraTitle : ""))}">${text}</span>`;
  };

  App.SOURCE_LABELS = { nse_public: "NSE website", bse_public: "BSE website", angelone: "Angel One SmartAPI",
    simulated: "Simulated", nse_bhavcopy: "NSE end-of-day file", schedule: "Exchange timetable" };

  App.priceBlock = function (q) {
    if (!q) return `<span class="muted">No price yet</span>`;
    const d = App.fmt.dir(q.change);
    return `<span class="num">${App.fmt.price(q.ltp)}</span>
      <span class="chg ${d}">${App.fmt.change(q.change)} (${App.fmt.pct(q.pchange)})</span>`;
  };

  // ------------------------------------------------------------------ toast
  App.toast = function (msg, kind) {
    let box = App.$("#toasts");
    if (!box) { box = App.h('<div id="toasts" aria-live="polite"></div>'); document.body.appendChild(box); }
    const t = App.h(`<div class="toast toast-${kind || "info"}" role="status">${App.esc(msg)}</div>`);
    box.appendChild(t);
    setTimeout(() => t.classList.add("out"), 4200);
    setTimeout(() => t.remove(), 4700);
  };

  // ------------------------------------------------------------------ modal
  App.modal = function (html, opts) {
    opts = opts || {};
    const wrap = App.h(`<div class="modal-backdrop"><div class="modal ${opts.cls || ""}" role="dialog" aria-modal="true">${html}</div></div>`);
    document.body.appendChild(wrap);
    const close = () => { wrap.remove(); document.removeEventListener("keydown", onKey); if (opts.onClose) opts.onClose(); };
    const onKey = (e) => { if (e.key === "Escape" && !opts.noEscape) close(); };
    document.addEventListener("keydown", onKey);
    wrap.addEventListener("click", (e) => { if (e.target === wrap && !opts.noEscape) close(); });
    App.$$("[data-close]", wrap).forEach((b) => b.addEventListener("click", close));
    App.icons();
    const first = App.$("input, select, button", wrap);
    if (first) first.focus();
    return { el: wrap, close };
  };

  // ------------------------------------------------------------------ price ladder
  /**
   * Horizontal track: marigold line = your target, dot = current price.
   * alert: {condition, target_price, last_price, status}
   */
  App.ladder = function (a, opts) {
    opts = opts || {};
    const p = a.last_price, t = a.target_price;
    if (p == null) {
      return `<div class="ladder ladder-empty"><span class="muted">Waiting for the first price check…</span></div>`;
    }
    const lo = Math.min(p, t), hi = Math.max(p, t);
    const pad = Math.max((hi - lo) * 0.35, hi * 0.01);
    const min = lo - pad, max = hi + pad;
    const pos = (v) => ((v - min) / (max - min)) * 100;
    const up = a.condition === "above" || a.condition === "pct_up";
    const reached = a.status === "triggered" || (up ? p >= t : a.condition === "reaches" ? Math.abs(p - t) / t < 0.0005 : p <= t);
    const diff = t - p;
    const diffPct = (diff / p) * 100;
    const fillL = Math.min(pos(p), pos(t)), fillW = Math.abs(pos(t) - pos(p));
    const label = reached
      ? (a.status === "triggered" ? "Target hit" : "At target")
      : `${App.fmt.price(Math.abs(diff))} (${Math.abs(diffPct).toFixed(2)}%) to go`;
    return `<div class="ladder ${reached ? "is-reached" : ""} ${opts.compact ? "ladder-compact" : ""}"
        role="img" aria-label="Current ${App.fmt.price(p)}, target ${App.fmt.price(t)}, ${label}">
      <div class="ladder-track">
        <div class="ladder-gap" style="left:${fillL}%;width:${fillW}%"></div>
        <div class="ladder-target" style="left:${pos(t)}%"><span>${App.fmt.price(t)}</span></div>
        <div class="ladder-dot ${up ? "dir-up" : "dir-down"}" style="left:${pos(p)}%"></div>
      </div>
      <div class="ladder-meta"><span class="num">${App.fmt.price(p)}</span><span class="ladder-togo">${label}</span></div>
    </div>`;
  };

  // ------------------------------------------------------------------ stock picker (autocomplete)
  App.stockPicker = function (input, onPick, opts) {
    opts = opts || {};
    const list = App.h('<ul class="ac-list" role="listbox" hidden></ul>');
    input.parentNode.appendChild(list);
    input.setAttribute("autocomplete", "off");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-expanded", "false");
    let items = [], active = -1, seq = 0;

    const render = () => {
      if (!items.length) {
        list.innerHTML = `<li class="ac-empty">No company matches “${App.esc(input.value)}”. Try the NSE symbol or BSE code.</li>`;
      } else {
        list.innerHTML = items.map((s, i) => `
          <li role="option" class="ac-item ${i === active ? "active" : ""}" data-i="${i}" aria-selected="${i === active}">
            <span class="ac-name">${App.esc(s.company_name)}</span>
            <span class="ac-codes">${s.nse_symbol ? `<b>${App.esc(s.nse_symbol)}</b>` : ""}${s.bse_code ? `<span>BSE ${App.esc(s.bse_code)}</span>` : ""}</span>
            <span class="ac-price">${s.quote ? App.fmt.price(s.quote.ltp) : ""}</span>
          </li>`).join("");
      }
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    };
    const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); active = -1; };
    const pick = (i) => { const s = items[i]; if (!s) return; close(); if (opts.keepText) input.value = s.company_name; else input.value = ""; onPick(s); };

    input.addEventListener("input", App.debounce(async () => {
      const q = input.value.trim();
      if (!q) { close(); return; }
      const my = ++seq;
      try {
        const d = await App.api("/api/stocks/search?q=" + encodeURIComponent(q) + "&limit=8");
        if (my !== seq) return;
        items = d.items; active = items.length ? 0 : -1; render();
      } catch (e) { /* toast not needed while typing */ }
    }, 180));
    input.addEventListener("keydown", (e) => {
      if (list.hidden) return;
      if (e.key === "ArrowDown") { active = Math.min(items.length - 1, active + 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(0, active - 1); render(); e.preventDefault(); }
      else if (e.key === "Enter") { if (active >= 0) { pick(active); e.preventDefault(); } }
      else if (e.key === "Escape") close();
    });
    list.addEventListener("mousedown", (e) => { const li = e.target.closest("[data-i]"); if (li) { e.preventDefault(); pick(+li.dataset.i); } });
    input.addEventListener("blur", () => setTimeout(close, 120));
  };

  // ------------------------------------------------------------------ theme
  App.applyTheme = function (theme) {
    const t = theme || localStorage.getItem("isa-theme") || "dark";
    document.documentElement.dataset.theme = t;
    localStorage.setItem("isa-theme", t);
    document.dispatchEvent(new CustomEvent("themechange", { detail: t }));
  };
  App.applyTheme();

  // ------------------------------------------------------------------ layout
  const NAV = [
    ["dashboard", "index.html", "layout-dashboard", "Dashboard"],
    ["companies", "companies.html", "building-2", "All companies"],
    ["search", "search.html", "search", "Search stocks"],
    ["watchlist", "watchlist.html", "star", "My watchlist"],
    ["alerts", "alerts.html", "bell-ring", "Price alerts"],
    ["notifications", "notifications.html", "inbox", "Notification history"],
    ["settings", "settings.html", "settings", "Settings"],
  ];

  // Bottom tab bar on phones: the most used pages one tap away; "More" opens the full menu.
  const TABS = [
    ["dashboard", "index.html", "layout-dashboard", "Home"],
    ["alerts", "alerts.html", "bell-ring", "Alerts"],
    ["watchlist", "watchlist.html", "star", "Watchlist"],
    ["search", "search.html", "search", "Search"],
  ];

  function renderTabbar(page) {
    const inTabs = TABS.some(([id]) => id === page);
    const bar = App.h(`<nav class="tabbar" aria-label="Quick navigation">
      ${TABS.map(([id, href, icon, label]) => `
        <a href="${href}" class="tab ${id === page ? "active" : ""}" ${id === page ? 'aria-current="page"' : ""}>
          <i data-lucide="${icon}"></i><span>${label}</span>
          ${id === "alerts" ? '<span class="tab-count" id="tab-alert-count" hidden></span>' : ""}
        </a>`).join("")}
      <button type="button" class="tab ${inTabs ? "" : "active"}" id="tab-more" aria-label="More pages and monitor status">
        <i data-lucide="menu"></i><span>More</span></button>
    </nav>`);
    document.body.appendChild(bar);
    App.$("#tab-more").addEventListener("click", () => document.body.classList.toggle("nav-open"));
  }

  function renderShell(page) {
    const side = App.$("#sidebar");
    side.innerHTML = `
      <a class="brand" href="index.html" aria-label="Indian Stock Alert home">
        <span class="brand-mark" aria-hidden="true"><svg viewBox="0 0 32 32"><path d="M3 22 L11 14 L17 19 L29 7" /><path d="M3 26 H29" class="brand-line"/></svg></span>
        <span class="brand-text"><span>Price<b>Watch</b></span><small>NSE &amp; BSE price alerts</small></span>
      </a>
      <nav class="nav" aria-label="Main">
        ${NAV.map(([id, href, icon, label]) => `
          <a href="${href}" class="nav-link ${id === page ? "active" : ""}" ${id === page ? 'aria-current="page"' : ""}>
            <i data-lucide="${icon}"></i><span>${label}</span>
            ${id === "alerts" ? '<span class="nav-count" id="nav-alert-count" hidden></span>' : ""}
          </a>`).join("")}
      </nav>
      <div class="monitor-card" id="monitor-card" aria-live="polite">
        <div class="monitor-row"><span class="pulse-dot" id="monitor-dot"></span><span id="monitor-text">Connecting to monitor…</span></div>
        <div class="monitor-sub" id="monitor-sub"></div>
        <button class="sound-unlock" id="sound-unlock" type="button" hidden><i data-lucide="volume-x"></i> Click to enable alarm sound</button>
      </div>`;

    const top = App.$("#topbar");
    top.innerHTML = `
      <button class="icon-btn menu-btn" id="menu-btn" type="button" aria-label="Open menu"><i data-lucide="menu"></i></button>
      <div class="tape" id="tape" aria-label="Market indices"><span class="muted">Loading indices…</span></div>
      <div class="top-actions">
        <span class="market-pill" id="market-pill" title="">…</span>
        <button class="icon-btn" id="notif-perm" type="button" title="Enable desktop notifications" hidden><i data-lucide="bell-plus"></i></button>
        <button class="icon-btn" id="theme-btn" type="button" aria-label="Switch light/dark theme"><i data-lucide="sun-moon"></i></button>
      </div>`;
    const banner = App.h('<div class="sim-banner" id="sim-banner" hidden>Test mode: prices are SIMULATED, not real market data. Switch the data provider in Settings.</div>');
    App.$("main").insertBefore(banner, App.$("main").firstChild);
    renderTabbar(page);

    App.$("#theme-btn").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      App.applyTheme(next);
      App.api("/api/settings", { method: "PUT", body: { theme: next } }).catch(() => {});
    });
    App.$("#menu-btn").addEventListener("click", () => document.body.classList.toggle("nav-open"));
    side.addEventListener("click", (e) => { if (e.target.closest("a")) document.body.classList.remove("nav-open"); });

    const permBtn = App.$("#notif-perm");
    if ("Notification" in window && Notification.permission === "default") {
      permBtn.hidden = false;
      permBtn.addEventListener("click", async () => {
        const r = await Notification.requestPermission();
        permBtn.hidden = r !== "default";
        App.toast(r === "granted" ? "Desktop notifications enabled" : "Desktop notifications were blocked in the browser", r === "granted" ? "ok" : "warn");
      });
    }
    App.icons();
  }

  App.renderTape = function (overview) {
    const tape = App.$("#tape");
    if (!tape || !overview) return;
    if (!overview.indices.length) {
      tape.innerHTML = `<span class="muted">Index data unavailable from ${App.esc(overview.provider.label)}</span>`;
    } else {
      tape.innerHTML = overview.indices.map((i) => {
        const d = App.fmt.dir(i.change);
        return `<div class="tape-item" title="${App.esc(i.name)} · ${App.esc(App.SOURCE_LABELS[i.source] || i.source)} · ${App.fmt.datetime(i.exchange_ts || i.fetched_at)}">
          <span class="tape-name">${App.esc(i.name.replace("NIFTY ", "Nifty ").replace("SMALLCAP", "Smallcap").replace("MIDCAP", "Midcap").replace("NEXT", "Next").replace("BANK", "Bank"))}</span>
          <span class="num">${App.fmt.num(i.ltp)}</span>
          <span class="chg ${d}">${App.fmt.pct(i.pchange)}</span></div>`;
      }).join("");
    }
    const ms = overview.market_status;
    const pill = App.$("#market-pill");
    pill.className = "market-pill " + (ms.is_open ? "open" : "closed");
    pill.textContent = ms.simulated ? "Simulated" : ms.status === "Open" ? "Market open" : ms.status === "Pre-open" ? "Pre-open" : "Market closed";
    pill.title = ms.message + (ms.source === "schedule" ? " (from exchange timetable)" : "");
    App.$("#sim-banner").hidden = !overview.simulated;
  };

  async function loadOverview() {
    try {
      const ov = await App.api("/api/market/overview");
      App.overview = ov;
      App.renderTape(ov);
      document.dispatchEvent(new CustomEvent("overview", { detail: ov }));
    } catch (e) {
      const tape = App.$("#tape");
      if (tape) tape.innerHTML = `<span class="muted">${App.esc(e.message)}</span>`;
    }
  }

  // ------------------------------------------------------------------ monitor heartbeat
  let lastCycle = null;
  function renderMonitor() {
    const dot = App.$("#monitor-dot"), text = App.$("#monitor-text"), sub = App.$("#monitor-sub");
    if (!dot) return;
    if (!lastCycle) return;
    const age = (Date.now() - new Date(lastCycle._at || lastCycle.at).getTime()) / 1000;
    const expected = (lastCycle.next_check_in_sec || 60) * 2 + 30;
    const ok = age < expected;
    dot.className = "pulse-dot " + (ok ? "ok" : "bad");
    text.textContent = ok ? "Monitor running" : "Monitor not responding";
    sub.innerHTML = `Checked ${App.fmt.ago(lastCycle._at || lastCycle.at)}, watching ${lastCycle.active_alerts} alert${lastCycle.active_alerts === 1 ? "" : "s"}`
      + (lastCycle.price_unavailable ? `<br><span class="warn-text">${lastCycle.price_unavailable} without price data</span>` : "");
    const cnt = App.$("#nav-alert-count");
    if (cnt) { cnt.hidden = !lastCycle.active_alerts; cnt.textContent = lastCycle.active_alerts; }
    const tcnt = App.$("#tab-alert-count");
    if (tcnt) { tcnt.hidden = !lastCycle.active_alerts; tcnt.textContent = lastCycle.active_alerts; }
  }

  async function loadMonitor() {
    try {
      const s = await App.api("/api/system/status");
      const m = s.monitor;
      if (m.info && m.info.at) {
        lastCycle = Object.assign({}, m.info, { _at: m.last_beat });
      } else if (!m.running) {
        App.$("#monitor-dot").className = "pulse-dot bad";
        App.$("#monitor-text").textContent = m.message;
      }
      renderMonitor();
    } catch (e) { /* shown elsewhere */ }
  }

  // ------------------------------------------------------------------ alarm (sound + popup + desktop)
  App.settings = null;
  const activeAlarms = new Map();   // trigger_id -> modal handle
  let vibrateTimer = null;
  // Phones: vibrate along with the siren until the alarm is silenced. Browsers only
  // allow this after you have tapped the page once, and never with the screen off.
  function startVibration() {
    if (!navigator.vibrate || vibrateTimer) return;
    const buzz = () => navigator.vibrate([700, 300, 700, 300, 700]);
    buzz();
    vibrateTimer = setInterval(buzz, 4000);
  }
  function stopAlarmEffects() {
    window.AlarmSound.stop();
    if (vibrateTimer) { clearInterval(vibrateTimer); vibrateTimer = null; }
    if (navigator.vibrate) navigator.vibrate(0);
  }

  App.alarm = {
    show(ev) {
      const id = ev.trigger_id || ("test-" + ev._event_id);
      if (activeAlarms.has(id)) activeAlarms.get(id).close();
      const shown = { popup: true, sound: false, desktop: false };
      if (ev.sound) {
        const ok = window.AlarmSound.start(ev.sound_name || (App.settings && App.settings.alert_sound) || "siren",
          ev.volume != null ? ev.volume : (App.settings ? App.settings.volume : 90));
        if (!ok) App.$("#sound-unlock").hidden = false;
        shown.sound = !!ok;
        startVibration();
      }
      if (ev.desktop && "Notification" in window && Notification.permission === "granted") {
        try {
          const n = new Notification(ev.title, { body: ev.text, tag: "trigger-" + id, requireInteraction: true });
          n.onclick = () => { window.focus(); n.close(); };
          shown.desktop = true;
        } catch (e) { /* some browsers need a service worker on mobile */ }
      }
      const sim = ev.simulated ? '<p class="alarm-sim">TEST: simulated price, not real market data</p>' : "";
      const m = App.modal(`
        <div class="alarm">
          <div class="alarm-head"><i data-lucide="siren"></i><span>${ev.kind === "reminder" ? "Reminder: target reached" : ev.kind === "test" ? "Test alert" : "Target reached"}</span></div>
          ${sim}
          <h2 class="alarm-stock">${App.esc(ev.stock || "")}</h2>
          <dl class="alarm-grid">
            <div><dt>Your target</dt><dd class="num target">${App.esc(ev.target || "")}</dd></div>
            <div><dt>Detected price</dt><dd class="num">${App.esc(ev.price || "")}</dd></div>
            <div><dt>Condition</dt><dd>${App.esc(ev.condition || "")}</dd></div>
            <div><dt>Detected at</dt><dd>${App.esc(ev.time || "")}</dd></div>
          </dl>
          <div class="alarm-actions">
            ${ev.trigger_id ? '<button class="btn btn-primary btn-lg" data-ack type="button"><i data-lucide="check"></i> Acknowledge</button>' : ""}
            <button class="btn btn-ghost" data-silence type="button">${ev.trigger_id ? "Silence this tab" : "Close"}</button>
          </div>
          ${ev.trigger_id ? '<p class="alarm-foot">Acknowledging stops the sound in every open tab and cancels further reminders and calls.</p>' : ""}
        </div>`, { cls: "modal-alarm", noEscape: true });
      activeAlarms.set(id, m);
      const silence = () => { m.close(); activeAlarms.delete(id); if (!activeAlarms.size) stopAlarmEffects(); };
      App.$("[data-silence]", m.el).addEventListener("click", silence);
      const ack = App.$("[data-ack]", m.el);
      if (ack) ack.addEventListener("click", async () => {
        ack.disabled = true;
        try { await App.api(`/api/alerts/triggers/${ev.trigger_id}/acknowledge`, { method: "POST" }); App.toast("Alert acknowledged", "ok"); }
        catch (e) { App.toast(e.message, "error"); }
        silence();
      });
      // report only what this tab really showed: sound needs an unlocked audio context,
      // the desktop notification needs permission. Anything else stays "sent", not "delivered".
      const hid = ev.history_ids || {};
      const ids = [];
      if (hid.sound && shown.sound) ids.push(hid.sound);
      if (hid.browser && shown.desktop) ids.push(hid.browser);
      if (ids.length) App.api("/api/notifications/displayed", { method: "POST", body: { history_ids: ids } }).catch(() => {});
    },
    acknowledged(ev) {
      if (ev.trigger_id == null) { activeAlarms.forEach((m) => m.close()); activeAlarms.clear(); }
      else if (activeAlarms.has(ev.trigger_id)) { activeAlarms.get(ev.trigger_id).close(); activeAlarms.delete(ev.trigger_id); }
      if (!activeAlarms.size) stopAlarmEffects();
    },
  };

  // ------------------------------------------------------------------ Server-Sent Events
  App.events = {
    source: null,
    connect() {
      if (!window.EventSource) return;
      const es = new EventSource("/api/events/stream");
      this.source = es;
      es.addEventListener("alert_triggered", (e) => {
        const ev = JSON.parse(e.data);
        App.alarm.show(ev);
        document.dispatchEvent(new CustomEvent("isa:alert_triggered", { detail: ev }));
      });
      es.addEventListener("test_notification", (e) => App.alarm.show(JSON.parse(e.data)));
      es.addEventListener("alert_acknowledged", (e) => {
        const ev = JSON.parse(e.data);
        App.alarm.acknowledged(ev);
        document.dispatchEvent(new CustomEvent("isa:alert_acknowledged", { detail: ev }));
      });
      es.addEventListener("monitor_cycle", (e) => {
        lastCycle = JSON.parse(e.data);
        renderMonitor();
        document.dispatchEvent(new CustomEvent("isa:monitor_cycle", { detail: lastCycle }));
      });
      ["quotes", "alerts_changed", "notification_update", "alert_rearmed"].forEach((t) =>
        es.addEventListener(t, (e) => document.dispatchEvent(new CustomEvent("isa:" + t, { detail: JSON.parse(e.data) }))));
      es.onerror = () => {
        const t = App.$("#monitor-text");
        if (t && es.readyState !== 1) t.textContent = "Reconnecting to server…";
      };
    },
  };

  // ------------------------------------------------------------------ init
  App.init = async function (opts) {
    opts = opts || {};
    try {
      const st = await App.api("/api/auth/status");
      if (st.setup_required || (st.auth_enabled && !st.authenticated)) {
        location.href = "login.html?next=" + encodeURIComponent(location.pathname + location.search);
        return false;
      }
    } catch (e) { /* server down: pages show their own errors */ }
    renderShell(opts.page);
    document.title = (opts.title ? opts.title + " · " : "") + "PriceWatch";
    // unlock audio on the first interaction (browser autoplay rule)
    const unlock = () => { window.AlarmSound.unlock(); App.$("#sound-unlock").hidden = true; };
    ["pointerdown", "touchend", "click", "keydown"].forEach((t) => document.addEventListener(t, unlock, { once: true }));
    App.$("#sound-unlock").addEventListener("click", unlock);
    setTimeout(() => { if (!window.AlarmSound.unlocked) App.$("#sound-unlock").hidden = false; }, 1500);

    App.api("/api/settings").then((s) => {
      App.settings = s;
      if (s.theme && s.theme !== document.documentElement.dataset.theme) App.applyTheme(s.theme);
    }).catch(() => {});
    loadOverview();
    loadMonitor();
    setInterval(loadOverview, 30000);
    setInterval(renderMonitor, 5000);
    App.events.connect();
    return true;
  };
})();
