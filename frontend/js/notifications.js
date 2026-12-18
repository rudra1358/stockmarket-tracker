/*
 * Notification history: GET /api/notifications (filters + paging).
 * Each row is one attempt on one channel, with the status the provider reported.
 * Rows update live through the SSE "notification_update" event.
 */
(function () {
  "use strict";
  const { $, esc, fmt } = App;
  const state = { channel: "", status: "", kind: "", page: 1 };
  const PAGE = 50;
  const STATUS_TEXT = { delivered: "Delivered", sent: "Sent", failed: "Failed", skipped: "Skipped", pending: "Sending" };
  const KIND_TEXT = { alert: "Alert", reminder: "Reminder", test: "Test", system: "System" };
  let labels = {};

  async function load() {
    const box = $("#n-list");
    const qs = new URLSearchParams(Object.entries({ ...state, page_size: PAGE }).filter(([, v]) => v !== "")).toString();
    try {
      const d = await App.api("/api/notifications?" + qs);
      const s = d.summary || {};
      $("#n-summary").textContent = ["delivered", "sent", "failed", "skipped"].filter((k) => s[k])
        .map((k) => `${s[k]} ${STATUS_TEXT[k].toLowerCase()}`).join(", ");
      if (!d.items.length) {
        box.innerHTML = `<div class="empty">${Object.values(state).some((v) => v && v !== 1) ? "Nothing matches these filters."
          : "No notifications yet. Use the test buttons in Settings to check each channel."}</div>`;
      } else {
        box.innerHTML = `<table class="data stack"><thead><tr><th>When</th><th>Channel</th><th>Type</th><th>Status</th>
          <th>Message and provider response</th></tr></thead><tbody>${d.items.map(row).join("")}</tbody></table>`;
      }
      const from = (state.page - 1) * PAGE + 1, to = Math.min(d.total, state.page * PAGE);
      $("#pg-info").textContent = d.total ? `${from}–${to} of ${d.total}` : "";
      $("#pg-prev").disabled = state.page <= 1;
      $("#pg-next").disabled = to >= d.total;
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  }

  function row(n) {
    const msg = (n.message || "").split("\n")[0];
    return `<tr>
      <td style="white-space:nowrap" data-label="When">${fmt.datetime(n.created_at)}</td>
      <td data-label="Channel">${esc(labels[n.channel] || n.channel)}</td>
      <td data-label="Type"><span class="alert-sub">${KIND_TEXT[n.kind] || n.kind}</span></td>
      <td data-label="Status"><span class="tag tag-${n.delivery_status}">${STATUS_TEXT[n.delivery_status] || n.delivery_status}</span>
        ${n.attempts > 1 ? `<span class="alert-sub">${n.attempts} attempts</span>` : ""}</td>
      <td class="stack-full" data-label="Message and provider response"><span style="font-size:var(--fs-sm)">${esc(msg.slice(0, 140))}</span>
        ${n.error ? `<span class="alert-sub warn-text" style="display:block">${esc(n.error)}</span>` : ""}
        ${n.provider_ref ? `<span class="alert-sub" style="display:block">Ref ${esc(n.provider_ref)}</span>` : ""}</td>
    </tr>`;
  }

  document.addEventListener("DOMContentLoaded", async () => {
    if (!(await App.init({ page: "notifications", title: "Notification history" }))) return;
    try {
      const ch = await App.api("/api/notifications/channels");
      labels = Object.fromEntries(ch.channels.map((c) => [c.channel, c.label]));
      $("#f-channel").insertAdjacentHTML("beforeend", ch.channels.map((c) => `<option value="${c.channel}">${esc(c.label)}</option>`).join(""));
    } catch (e) { /* list shows errors */ }
    ["channel", "status", "kind"].forEach((k) => $("#f-" + k).addEventListener("change", (e) => { state[k] = e.target.value; state.page = 1; load(); }));
    $("#pg-prev").addEventListener("click", () => { state.page--; load(); });
    $("#pg-next").addEventListener("click", () => { state.page++; load(); });
    load();
    const refresh = App.debounce(() => { if (state.page === 1) load(); }, 600);
    document.addEventListener("isa:notification_update", refresh);
    document.addEventListener("isa:alert_triggered", refresh);
  });
})();
