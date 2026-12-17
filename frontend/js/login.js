/* Login page: POST /api/auth/login sets an HttpOnly session cookie, then go back to ?next=. */
(function () {
  "use strict";
  document.addEventListener("DOMContentLoaded", async () => {
    const next = new URLSearchParams(location.search).get("next") || "index.html";
    const safeNext = /^\/?[\w\-./?=&%]*$/.test(next) && !next.startsWith("//") ? next : "index.html";
    try {
      const st = await App.api("/api/auth/status");
      if (st.setup_required) {
        document.getElementById("login-form").innerHTML = `<div class="brand" style="padding:0 0 14px"><span class="brand-text"><span>Price<b>Watch</b></span><small>One step left</small></span></div>
          <p>${App.esc(st.setup_message)}</p>
          <p class="hint" style="margin-top:12px">On Hugging Face: open your Space → Settings → Variables and secrets → New secret → name <code>APP_PASSWORD</code>, choose a password → Save. The Space restarts by itself; then reload this page.</p>`;
        return;
      }
      if (!st.auth_enabled || st.authenticated) { location.replace(safeNext); return; }
    } catch (e) { document.getElementById("err").textContent = e.message; }
    const pw = document.getElementById("pw");
    pw.focus();
    document.getElementById("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const err = document.getElementById("err");
      err.textContent = "";
      try {
        await App.api("/api/auth/login", { method: "POST", body: { password: pw.value } });
        location.replace(safeNext);
      } catch (ex) {
        err.textContent = ex.message;
        pw.select();
      }
    });
  });
})();
