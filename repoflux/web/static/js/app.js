/* RepoFlux SPA router, live FluxEvents SSE stream, theme toggle, mobile drawer & PWA hook */
(function (RF) {
  "use strict";

  const TITLES = {
    overview: "Overview", discover: "Live Discovery", repositories: "Repository Library",
    trending: "Trending Repositories", "hidden-gems": "Hidden Gems", watchlists: "Watchlists",
    favorites: "Favorites", screenshots: "Screenshot Gallery", capture: "Capture Manager",
    packages: "Folders & Packages", telegram: "Telegram Delivery", queue: "Delivery Queue",
    analytics: "Repository Analytics", scheduler: "Scheduler", system: "System Monitor",
    logs: "Live Application Logs", settings: "Settings Center", backups: "Backup & Recovery",
    updates: "Software Updates", docs: "Documentation", about: "About RepoFlux"
  };

  let currentSection = document.body.dataset.section || "overview";
  let eventSource = null;

  function setDrawer(open) {
    document.getElementById("sidebar").classList.toggle("open", open);
    document.getElementById("sidebar-backdrop").classList.toggle("open", open);
  }

  function highlightNav(sec) {
    document.querySelectorAll("[data-nav]").forEach((el) => {
      el.classList.toggle("active", el.dataset.nav === sec);
    });
    document.getElementById("page-title").textContent = TITLES[sec] || sec;
    document.title = `${TITLES[sec] || sec} — RepoFlux v${document.body.dataset.version || ""}`;
  }

  async function render(sec, push) {
    const target = TITLES[sec] ? sec : "overview";
    if (typeof RF.activeCleanup === "function") {
      try { RF.activeCleanup(); } catch (_) {}
      RF.activeCleanup = null;
    }
    currentSection = target;
    highlightNav(target);
    setDrawer(false);
    if (push) {
      const url = target === "overview" ? "/" : "/" + target;
      if (window.location.pathname !== url) window.history.pushState({ section: target }, "", url);
    }
    const root = document.getElementById("view-root");
    root.innerHTML = `<div class="empty">Loading ${RF.esc(TITLES[target])}…</div>`;
    const fn = RF.views[target];
    if (!fn) { root.innerHTML = `<div class="empty">View not found.</div>`; return; }
    try {
      await fn(root);
    } catch (err) {
      root.innerHTML = `<div class="err-box">${RF.esc(err.message || "Failed to load view.")}</div>`;
    }
  }

  RF.reload = () => render(currentSection, false);
  RF.navigate = (sec) => render(sec, true);

  function connectEvents() {
    if (document.body.dataset.live !== "1" || !window.EventSource) return;
    const dot = document.getElementById("live-dot");
    const lbl = document.getElementById("live-label");
    eventSource = new EventSource("/api/v1/events/stream");
    eventSource.onopen = () => { dot.className = "status-dot"; lbl.textContent = "Live"; };
    eventSource.onerror = () => { dot.className = "status-dot warn"; lbl.textContent = "Reconnecting"; };
    ["discovery.completed", "capture.completed", "capture.failed", "package.created", "queue.updated", "service.paused", "service.resumed"].forEach((evName) => {
      eventSource.addEventListener(evName, () => {
        if (["overview", "discover", "queue", "capture", "telegram"].includes(currentSection)) {
          RF.reload();
        }
      });
    });
  }

  async function init() {
    // Wire navigation links & chrome controls.
    document.addEventListener("click", (e) => {
      const link = e.target.closest("a[data-nav]");
      if (!link || e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      render(link.dataset.nav, true);
    });
    window.addEventListener("popstate", (e) => {
      const sec = (e.state && e.state.section) || window.location.pathname.replace(/^\/+/, "") || "overview";
      render(sec, false);
    });
    document.getElementById("menu-btn").onclick = () => setDrawer(!document.getElementById("sidebar").classList.contains("open"));
    document.getElementById("mobile-more-btn").onclick = () => setDrawer(true);
    document.getElementById("sidebar-backdrop").onclick = () => setDrawer(false);
    document.getElementById("refresh-btn").onclick = () => RF.reload();
    document.getElementById("theme-btn").onclick = () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("rf_theme", next); } catch (_) {}
    };
    try {
      const savedTheme = localStorage.getItem("rf_theme");
      if (savedTheme === "dark" || savedTheme === "light") document.documentElement.dataset.theme = savedTheme;
    } catch (_) {}

    document.getElementById("logout-btn").onclick = async () => {
      try {
        if (eventSource) eventSource.close();
        await RF.api("/api/v1/auth/logout", { method: "POST" });
      } catch (_) {}
      if ("serviceWorker" in navigator && navigator.serviceWorker.controller) {
        navigator.serviceWorker.controller.postMessage({ type: "CLEAR_CACHES" });
      }
      window.location.replace("/login");
    };

    const ok = await RF.ensureAuth();
    if (!ok) return;
    connectEvents();
    await render(currentSection, false);

    if (document.body.dataset.pwa === "1" && "serviceWorker" in navigator && window.isSecureContext) {
      navigator.serviceWorker.register("/service-worker.js", { scope: "/" }).catch(() => {});
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})(window.RF);
