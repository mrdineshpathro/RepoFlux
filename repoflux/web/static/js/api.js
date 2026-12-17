/* RepoFlux client helpers: CSRF-aware fetch, strict HTML escaping, formatting, modals, toasts */
window.RF = window.RF || {};

(function (RF) {
  "use strict";

  RF.csrfToken = "";
  RF.views = RF.views || {};
  RF.activeCleanup = null;

  const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  RF.esc = function (val) {
    if (val === null || val === undefined) return "";
    return String(val).replace(/[&<>"']/g, (ch) => ESC_MAP[ch]);
  };

  RF.safeUrl = function (url) {
    if (!url) return "#";
    try {
      const u = new URL(String(url), window.location.origin);
      if (u.protocol === "https:" || u.protocol === "http:") return u.href;
    } catch (_) {
      return "#";
    }
    return "#";
  };

  RF.fmtNum = function (n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    return Number(n).toLocaleString();
  };

  RF.fmtBytes = function (b) {
    if (b === null || b === undefined) return "Unavailable";
    let v = Number(b);
    if (!Number.isFinite(v)) return "Unavailable";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return (i === 0 ? v.toFixed(0) : v.toFixed(1)) + " " + units[i];
  };

  RF.fmtDuration = function (sec) {
    if (sec === null || sec === undefined) return "—";
    let s = Math.max(0, Math.floor(Number(sec)));
    const d = Math.floor(s / 86400); s %= 86400;
    const h = Math.floor(s / 3600); s %= 3600;
    const m = Math.floor(s / 60); s %= 60;
    const parts = [];
    if (d) parts.push(d + "d");
    if (h) parts.push(h + "h");
    if (m) parts.push(m + "m");
    parts.push(s + "s");
    return parts.join(" ");
  };

  RF.fmtDate = function (iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return RF.esc(iso);
    return d.toISOString().replace("T", " ").slice(0, 19) + "Z";
  };

  RF.badge = function (text, kind) {
    const k = kind || String(text || "").toLowerCase().replace(/[^a-z0-9_]+/g, "");
    return `<span class="badge badge-${RF.esc(k)}">${RF.esc(text || "—")}</span>`;
  };

  RF.toast = function (msg, kind) {
    const wrap = document.getElementById("toast-wrap");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = String(msg);
    wrap.appendChild(el);
    setTimeout(() => { el.remove(); }, 4200);
  };

  RF.api = async function (path, opts) {
    const options = Object.assign({ method: "GET", credentials: "same-origin" }, opts || {});
    options.headers = Object.assign({ Accept: "application/json" }, options.headers || {});
    const method = options.method.toUpperCase();
    if (options.body && typeof options.body === "object" && !(options.body instanceof FormData)) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(options.body);
    }
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && RF.csrfToken) {
      options.headers["X-CSRF-Token"] = RF.csrfToken;
    }
    const res = await fetch(path, options);
    if (res.status === 401) {
      window.location.replace("/login");
      throw new Error("Session expired.");
    }
    const text = await res.text();
    let data = {};
    if (text) {
      try { data = JSON.parse(text); } catch (_) { data = { detail: text }; }
    }
    if (!res.ok) {
      const msg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || `HTTP ${res.status}`);
      throw new Error(msg);
    }
    return data;
  };

  RF.ensureAuth = async function () {
    const me = await RF.api("/api/v1/auth/me");
    if (!me.authenticated) {
      window.location.replace("/login");
      return false;
    }
    RF.csrfToken = me.csrf_token || "";
    const ub = document.getElementById("user-badge");
    if (ub) ub.textContent = me.username || "admin";
    return true;
  };

  RF.confirm = function (title, message, confirmLabel, danger) {
    return new Promise((resolve) => {
      const root = document.getElementById("modal-root");
      root.innerHTML = `
        <div class="modal-backdrop" id="rf-confirm-bg">
          <div class="modal-box" role="dialog" aria-modal="true">
            <h3 style="margin:0 0 8px;">${RF.esc(title)}</h3>
            <p class="muted" style="margin:0 0 16px;font-size:13px;">${RF.esc(message)}</p>
            <div class="flex" style="justify-content:flex-end;">
              <button class="btn" id="rf-confirm-no" type="button">Cancel</button>
              <button class="btn ${danger ? "btn-danger" : "btn-primary"}" id="rf-confirm-yes" type="button">${RF.esc(confirmLabel || "Confirm")}</button>
            </div>
          </div>
        </div>`;
      const done = (val) => { root.innerHTML = ""; resolve(val); };
      document.getElementById("rf-confirm-no").onclick = () => done(false);
      document.getElementById("rf-confirm-yes").onclick = () => done(true);
      document.getElementById("rf-confirm-bg").onclick = (e) => { if (e.target.id === "rf-confirm-bg") done(false); };
    });
  };

  RF.modal = function (title, bodyHtml) {
    const root = document.getElementById("modal-root");
    root.innerHTML = `
      <div class="modal-backdrop" id="rf-modal-bg">
        <div class="modal-box" style="max-width:720px;" role="dialog" aria-modal="true">
          <div class="flex-between mb-12">
            <h3 style="margin:0;">${RF.esc(title)}</h3>
            <button class="btn btn-sm btn-ghost" id="rf-modal-close" type="button">✕</button>
          </div>
          <div id="rf-modal-body">${bodyHtml}</div>
        </div>
      </div>`;
    const close = () => { root.innerHTML = ""; };
    document.getElementById("rf-modal-close").onclick = close;
    document.getElementById("rf-modal-bg").onclick = (e) => { if (e.target.id === "rf-modal-bg") close(); };
    return close;
  };

  RF.copy = async function (text) {
    try {
      await navigator.clipboard.writeText(String(text));
      RF.toast("Copied to clipboard.", "ok");
    } catch (_) {
      RF.toast("Clipboard copy unavailable in this browser context.", "err");
    }
  };
})(window.RF);
