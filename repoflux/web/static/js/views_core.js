/* Views: Overview, Discover, Repositories, Trending, Hidden Gems */
(function (RF) {
  "use strict";
  const E = RF.esc;

  function kpi(label, value, sub, tone) {
    return `<div class="card ${tone ? "kpi-" + tone : ""}"><div class="kpi-label">${E(label)}</div><div class="kpi-value">${E(value)}</div>${sub ? `<div class="kpi-sub">${E(sub)}</div>` : ""}</div>`;
  }

  RF.views.overview = async function (root) {
    const d = await RF.api("/api/v1/status/overview");
    const c = d.counts || {};
    const q = d.github_quota || {};
    const quotaTxt = q.available && q.remaining !== undefined ? `${q.remaining} / ${q.limit}` : (q.authenticated ? "Cached (click refresh)" : "Unauthenticated");
    const cur = c.current_repository;
    const upd = d.update_info && d.update_info.update_available ? `v${d.update_info.latest_version} available` : `Up to date (v${d.app.version})`;
    root.innerHTML = `
      <div class="grid grid-kpi">
        ${kpi("Total Discovered", RF.fmtNum(c.total_repositories ?? c.total ?? 0), `Today: ${c.discovered_today || 0} · 7d: ${c.discovered_week || 0}`, "cyan")}
        ${kpi("Delivered", RF.fmtNum(c.delivered || 0), `Duplicates blocked: ${c.duplicates_prevented || 0}`, "emerald")}
        ${kpi("Screenshots", RF.fmtNum(c.total_screenshots || 0), `Pending captures: ${c.pending_captures || 0}`, "purple")}
        ${kpi("ZIP Packages", RF.fmtNum(c.total_packages || 0), `Verified: ${c.packages_verified || 0}`, "cyan")}
        ${kpi("Pending Uploads", RF.fmtNum(c.pending_uploads || 0), `Uncertain: ${c.uncertain_deliveries || 0}`, c.uncertain_deliveries ? "amber" : "")}
        ${kpi("Failed Ops", RF.fmtNum(c.failed_operations || 0), d.paused ? "Service paused" : `Mode: ${d.mode}`, c.failed_operations ? "red" : "emerald")}
        ${kpi("GitHub Quota", quotaTxt, q.authenticated ? "Token configured" : "No token set")}
        ${kpi("Web Uptime", RF.fmtDuration(d.app.web_uptime_seconds), d.service.running ? `Worker PID ${d.service.pid}` : "Worker stopped")}
      </div>

      <div class="card mt-16">
        <div class="flex-between">
          <div class="flex flex-wrap">
            ${RF.badge("Mode: " + d.mode, "cyan")}
            ${RF.badge("Capture: " + d.capture_mode, "purple")}
            ${RF.badge("Delivery: " + d.delivery_mode, "emerald")}
            ${RF.badge(d.paused ? "PAUSED" : "ACTIVE", d.paused ? "amber" : "emerald")}
            ${RF.badge(upd, d.update_info && d.update_info.update_available ? "amber" : "")}
          </div>
          <div class="flex">
            <button class="btn btn-sm" id="ov-quota-btn" type="button">Refresh Quota</button>
            <button class="btn btn-sm btn-primary" id="ov-scan-btn" type="button">${d.scan_state.running ? "Scan Running…" : "Run Scan Now"}</button>
          </div>
        </div>
        <div class="grid grid-3 mt-12 muted">
          <div><strong>Current:</strong> ${cur ? E(cur.full_name) + " (" + E(cur.pipeline_stage || cur.task_type) + ")" : "Idle"}</div>
          <div><strong>Last scan:</strong> ${RF.fmtDate(d.last_scan_at)}</div>
          <div><strong>Next scan:</strong> ${RF.fmtDate(d.next_scan_at)}</div>
        </div>
      </div>

      <div class="grid grid-2 mt-16">
        <div class="card"><div class="card-header"><h2 class="card-title">Daily Discoveries</h2></div><div class="chart-box" id="ch-daily"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Weekly Discoveries</h2></div><div class="chart-box" id="ch-weekly"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Deliveries (Success vs Failed)</h2></div><div class="chart-box" id="ch-del"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Screenshot Activity</h2></div><div class="chart-box" id="ch-shot"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Category Distribution</h2></div><div class="chart-box" id="ch-cat"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Storage Usage</h2></div><div class="chart-box" id="ch-store"></div></div>
      </div>
      <div class="card mt-16">
        <div class="card-header"><h2 class="card-title">Observed Star Growth Trend</h2><span class="muted">Measured SQLite snapshots only</span></div>
        <div class="chart-box" id="ch-growth"></div>
      </div>`;

    RF.renderBarChart(document.getElementById("ch-daily"), d.charts.daily_discoveries, { color: "#22d3ee" });
    RF.renderBarChart(document.getElementById("ch-weekly"), d.charts.weekly_discoveries, { color: "#a855f7" });
    RF.renderLineChart(document.getElementById("ch-del"), [
      { name: "Delivered", color: "#22c55e", data: (d.charts.deliveries || []).map((x) => ({ label: x.label, value: x.delivered })) },
      { name: "Failed", color: "#ef4444", data: (d.charts.deliveries || []).map((x) => ({ label: x.label, value: x.failed })) },
      { name: "Uncertain", color: "#f59e0b", data: (d.charts.deliveries || []).map((x) => ({ label: x.label, value: x.uncertain })) }
    ]);
    RF.renderBarChart(document.getElementById("ch-shot"), d.charts.screenshots, { color: "#22c55e" });
    RF.renderDonutChart(document.getElementById("ch-cat"), d.charts.categories);
    RF.renderDonutChart(document.getElementById("ch-store"), d.charts.storage_breakdown, { format: RF.fmtBytes });
    RF.renderLineChart(document.getElementById("ch-growth"), [
      { name: "Observed Stars", color: "#22d3ee", data: (d.charts.observed_growth || []).map((x) => ({ label: x.label, value: x.stars })) },
      { name: "Observed Forks", color: "#a855f7", data: (d.charts.observed_growth || []).map((x) => ({ label: x.label, value: x.forks })) }
    ]);

    const scanBtn = document.getElementById("ov-scan-btn");
    scanBtn.disabled = !!d.scan_state.running || !!d.paused;
    scanBtn.onclick = async () => {
      try {
        await RF.api("/api/v1/discovery/scan", { method: "POST", body: {} });
        RF.toast("Discovery scan started.", "ok");
        RF.reload();
      } catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("ov-quota-btn").onclick = async () => {
      try {
        await RF.api("/api/v1/status/overview?refresh_quota=true");
        RF.toast("GitHub quota refreshed.", "ok");
        RF.reload();
      } catch (e) { RF.toast(e.message, "err"); }
    };
  };

  RF.views.discover = async function (root) {
    const [st, rej] = await Promise.all([
      RF.api("/api/v1/discovery/state"),
      RF.api("/api/v1/discovery/rejections?limit=50")
    ]);
    const ss = st.scan_state || {};
    const cfg = st.config || {};
    const cats = st.categories || [];
    root.innerHTML = `
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Live Discovery Control</h2>
          <div class="flex flex-wrap">
            ${RF.badge(ss.running ? "SCANNING" : (st.paused ? "PAUSED" : "READY"), ss.running ? "cyan" : (st.paused ? "amber" : "emerald"))}
            <button class="btn btn-primary btn-sm" id="ds-start" type="button" ${ss.running || st.paused ? "disabled" : ""}>Start Scan</button>
            <button class="btn btn-sm" id="ds-dry" type="button" ${ss.running || st.paused ? "disabled" : ""}>Dry Run</button>
            <button class="btn btn-sm" id="ds-toggle-pause" type="button">${st.paused ? "Resume Discovery" : "Pause Discovery"}</button>
          </div>
        </div>
        <div class="grid grid-kpi mt-12">
          ${kpi("Discovered", RF.fmtNum(ss.discovered || 0), ss.current_category || "Last/active run", "cyan")}
          ${kpi("Duplicates Skipped", RF.fmtNum(ss.duplicates || 0))}
          ${kpi("Selected", RF.fmtNum(ss.selected || 0), "", "emerald")}
          ${kpi("Last Error", ss.last_error ? "See below" : "None", ss.last_error || "", ss.last_error ? "red" : "")}
        </div>
      </div>

      <div class="card mt-16">
        <div class="card-header"><h2 class="card-title">Discovery Parameters</h2></div>
        <form id="ds-cfg-form" class="form-row">
          <div class="field"><label>Operating Mode</label>
            <select class="select" name="mode">${["eco","balanced","active","turbo","custom"].map((m) => `<option value="${m}" ${cfg.mode===m?"selected":""}>${m}</option>`).join("")}</select>
          </div>
          <div class="field"><label>Max Repos / Scan</label><input class="input" type="number" name="max_repositories_per_scan" min="1" max="200" value="${E(cfg.max_repositories_per_scan)}"></div>
          <div class="field"><label>Minimum Stars</label><input class="input" type="number" name="minimum_stars" min="0" value="${E(cfg.minimum_stars)}"></div>
          <div class="field"><label>Min ViralScore</label><input class="input" type="number" name="minimum_viral_score" min="0" max="100" value="${E(cfg.minimum_viral_score)}"></div>
          <div class="field"><label>Windows (comma)</label><input class="input" type="text" name="windows" value="${E((cfg.windows||[]).join(","))}"></div>
          <div class="field"><label>Languages (comma)</label><input class="input" type="text" name="languages" placeholder="Python,Go,Rust" value="${E((cfg.languages||[]).join(","))}"></div>
          <div class="field"><label>Custom Keywords (comma)</label><input class="input" type="text" name="keywords" placeholder="recon,scanner" value="${E((cfg.keywords||[]).join(","))}"></div>
          <button class="btn btn-primary" type="submit">Save Settings</button>
        </form>
      </div>

      <div class="grid grid-2 mt-16">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Categories (${cats.length})</h2></div>
          <div class="table-wrap"><table><thead><tr><th>Category</th><th>Enabled</th></tr></thead><tbody>
            ${cats.map((c) => `<tr><td><strong>${E(c.name)}</strong><div class="muted">${E(c.id)}</div></td><td><label class="check-field"><input type="checkbox" data-cat-id="${E(c.id)}" ${c.enabled?"checked":""}> Active</label></td></tr>`).join("") || `<tr><td colspan="2" class="empty">No categories configured.</td></tr>`}
          </tbody></table></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Recent Rejected Repositories</h2></div>
          <div class="table-wrap"><table><thead><tr><th>Repository</th><th>Reason</th><th>When</th></tr></thead><tbody>
            ${(rej.items||[]).map((r) => `<tr><td class="mono">${E(r.full_name || r.github_id)}</td><td>${E(r.reason)}</td><td class="muted">${RF.fmtDate(r.rejected_at)}</td></tr>`).join("") || `<tr><td colspan="3" class="empty">No rejections recorded.</td></tr>`}
          </tbody></table></div>
        </div>
      </div>`;

    document.getElementById("ds-start").onclick = async () => {
      try { await RF.api("/api/v1/discovery/scan", { method: "POST", body: {} }); RF.toast("Scan started.", "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("ds-dry").onclick = async () => {
      try { await RF.api("/api/v1/discovery/scan", { method: "POST", body: { dry_run: true, capture: false, deliver: false } }); RF.toast("Dry-run scan started.", "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("ds-toggle-pause").onclick = async () => {
      try { await RF.api(st.paused ? "/api/v1/discovery/resume" : "/api/v1/discovery/pause", { method: "POST" }); RF.toast(st.paused ? "Resumed." : "Paused.", "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("ds-cfg-form").onsubmit = async (ev) => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      const split = (s) => String(s || "").split(",").map((x) => x.trim()).filter(Boolean);
      try {
        await RF.api("/api/v1/discovery/config", {
          method: "PUT",
          body: {
            mode: fd.get("mode"),
            max_repositories_per_scan: Number(fd.get("max_repositories_per_scan")),
            minimum_stars: Number(fd.get("minimum_stars")),
            minimum_viral_score: Number(fd.get("minimum_viral_score")),
            windows: split(fd.get("windows")),
            languages: split(fd.get("languages")),
            keywords: split(fd.get("keywords"))
          }
        });
        RF.toast("Discovery settings saved.", "ok");
      } catch (e) { RF.toast(e.message, "err"); }
    };
    root.querySelectorAll("input[data-cat-id]").forEach((cb) => {
      cb.onchange = async () => {
        try {
          await RF.api(`/api/v1/discovery/categories/${encodeURIComponent(cb.dataset.catId)}`, { method: "PATCH", body: { enabled: cb.checked } });
          RF.toast("Category updated.", "ok");
        } catch (e) { cb.checked = !cb.checked; RF.toast(e.message, "err"); }
      };
    });
  };

  let repoState = { page: 1, view: "table", q: "", category: "", language: "", min_stars: "", max_stars: "", delivery_status: "", screenshot_status: "", sort: "discovered_at", favorites_only: false, watchlist_only: false };

  RF.views.repositories = async function (root, preset) {
    if (preset === "hidden-gems") repoState.hidden_gems_only = true;
    else if (preset !== "keep") repoState.hidden_gems_only = false;

    const params = new URLSearchParams({ page: String(repoState.page), page_size: "24", sort: repoState.sort });
    ["q","category","language","min_stars","max_stars","delivery_status","screenshot_status"].forEach((k) => { if (repoState[k]) params.set(k, repoState[k]); });
    if (repoState.hidden_gems_only) params.set("hidden_gems_only", "true");
    if (repoState.favorites_only) params.set("favorites_only", "true");
    if (repoState.watchlist_only) params.set("watchlist_only", "true");

    const data = await RF.api("/api/v1/repositories?" + params.toString());
    const items = data.items || [];
    const langs = (data.filters && data.filters.languages) || [];
    const cats = (data.filters && data.filters.categories) || [];

    root.innerHTML = `
      <div class="card mb-12">
        <form id="rp-filter" class="form-row">
          <div class="field" style="min-width:190px;"><label>Search</label><input class="input" name="q" placeholder="name, description, topic…" value="${E(repoState.q)}"></div>
          <div class="field"><label>Category</label><select class="select" name="category"><option value="">All</option>${cats.map((c) => `<option value="${E(c.id)}" ${repoState.category===c.id?"selected":""}>${E(c.name)}</option>`).join("")}</select></div>
          <div class="field"><label>Language</label><select class="select" name="language"><option value="">All</option>${langs.map((l) => `<option value="${E(l)}" ${repoState.language===l?"selected":""}>${E(l)}</option>`).join("")}</select></div>
          <div class="field" style="max-width:110px;"><label>Min ★</label><input class="input" type="number" name="min_stars" value="${E(repoState.min_stars)}"></div>
          <div class="field"><label>Delivery</label><select class="select" name="delivery_status"><option value="">All</option>${["pending","delivered","failed","uncertain","in_progress"].map((s) => `<option value="${s}" ${repoState.delivery_status===s?"selected":""}>${s}</option>`).join("")}</select></div>
          <div class="field"><label>Sort By</label><select class="select" name="sort">
            <option value="discovered_at" ${repoState.sort==="discovered_at"?"selected":""}>Most Recent</option>
            <option value="stars" ${repoState.sort==="stars"?"selected":""}>Highest Stars</option>
            <option value="velocity" ${repoState.sort==="velocity"?"selected":""}>Measured Growth</option>
            <option value="viral_score" ${repoState.sort==="viral_score"?"selected":""}>ViralScore</option>
            <option value="repo_created_at" ${repoState.sort==="repo_created_at"?"selected":""}>Created Date</option>
            <option value="repo_updated_at" ${repoState.sort==="repo_updated_at"?"selected":""}>Latest Update</option>
          </select></div>
          <label class="check-field"><input type="checkbox" name="favorites_only" ${repoState.favorites_only?"checked":""}> Favorites</label>
          <button class="btn btn-primary btn-sm" type="submit">Apply</button>
          <button class="btn btn-sm" id="rp-view-toggle" type="button">${repoState.view==="table"?"Card View":"Table View"}</button>
        </form>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">${repoState.hidden_gems_only ? "Hidden Gems" : "Repository Library"} (${RF.fmtNum(data.total)})</h2>
          <div class="flex">
            <button class="btn btn-sm" id="rp-prev" ${data.page<=1?"disabled":""}>← Prev</button>
            <span class="muted">Page ${data.page} / ${data.pages}</span>
            <button class="btn btn-sm" id="rp-next" ${data.page>=data.pages?"disabled":""}>Next →</button>
          </div>
        </div>
        ${items.length === 0 ? `<div class="empty">No repositories match the current filters.</div>` : (
          repoState.view === "table" ? `
          <div class="table-wrap"><table><thead><tr>
            <th>Repository</th><th>Stars</th><th>Lang</th><th>Category</th><th>Viral</th><th>Screenshot</th><th>Package</th><th>Delivery</th><th>Actions</th>
          </tr></thead><tbody>
            ${items.map((r) => `<tr>
              <td><a href="${RF.safeUrl(r.url)}" target="_blank" rel="noopener noreferrer"><strong>${E(r.full_name)}</strong></a><div class="muted truncate">${E(r.description || "")}</div></td>
              <td class="mono">★ ${RF.fmtNum(r.stars)}</td>
              <td>${E(r.language || "—")}</td>
              <td>${RF.badge(r.discovery_category || "—", "purple")}</td>
              <td class="mono">${r.viral_score != null ? Number(r.viral_score).toFixed(0) : "—"}</td>
              <td>${RF.badge(r.screenshot_status || "pending")}</td>
              <td>${RF.badge(r.package_verified ? "verified" : (r.package_status || "none"), r.package_verified ? "emerald" : "")}</td>
              <td>${RF.badge(r.delivery_status || "pending")}</td>
              <td><div class="flex">
                <button class="btn btn-sm" data-act="copy" data-url="${E(r.url)}" title="Copy URL">Copy</button>
                <button class="btn btn-sm" data-act="fav" data-id="${r.github_id}" data-fav="${r.is_favorite?1:0}">${r.is_favorite?"★":"☆"}</button>
                <button class="btn btn-sm" data-act="recap" data-id="${r.github_id}">Recapture</button>
                <button class="btn btn-sm btn-primary" data-act="deliver" data-id="${r.github_id}" data-del="${E(r.delivery_status)}" data-name="${E(r.full_name)}">Send</button>
                <button class="btn btn-sm btn-danger" data-act="block" data-id="${r.github_id}" data-name="${E(r.full_name)}">Block</button>
              </div></td>
            </tr>`).join("")}
          </tbody></table></div>` : `
          <div class="grid grid-cards">
            ${items.map((r) => `<div class="card" style="background:var(--surface-2);">
              <div class="flex-between"><a href="${RF.safeUrl(r.url)}" target="_blank" rel="noopener noreferrer"><strong>${E(r.full_name)}</strong></a><span class="mono">★ ${RF.fmtNum(r.stars)}</span></div>
              <p class="muted" style="margin:6px 0 10px;">${E(r.description || "No description.")}</p>
              <div class="flex flex-wrap mb-12">
                ${RF.badge(r.language || "—")} ${RF.badge(r.discovery_category || "—", "purple")}
                ${RF.badge("V:" + (r.viral_score != null ? Number(r.viral_score).toFixed(0) : "—"), "cyan")}
                ${RF.badge(r.delivery_status || "pending")}
              </div>
              <div class="flex flex-wrap">
                <button class="btn btn-sm" data-act="copy" data-url="${E(r.url)}">Copy Link</button>
                <button class="btn btn-sm" data-act="fav" data-id="${r.github_id}" data-fav="${r.is_favorite?1:0}">${r.is_favorite?"Unfavorite":"Favorite"}</button>
                <button class="btn btn-sm btn-primary" data-act="deliver" data-id="${r.github_id}" data-del="${E(r.delivery_status)}" data-name="${E(r.full_name)}">Deliver</button>
              </div>
            </div>`).join("")}
          </div>`
        )}
      </div>`;

    document.getElementById("rp-filter").onsubmit = (ev) => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      repoState.page = 1;
      ["q","category","language","min_stars","delivery_status","sort"].forEach((k) => { repoState[k] = String(fd.get(k) || ""); });
      repoState.favorites_only = fd.get("favorites_only") === "on";
      RF.views.repositories(root, "keep");
    };
    document.getElementById("rp-view-toggle").onclick = () => {
      repoState.view = repoState.view === "table" ? "card" : "table";
      RF.views.repositories(root, "keep");
    };
    document.getElementById("rp-prev").onclick = () => { repoState.page = Math.max(1, repoState.page - 1); RF.views.repositories(root, "keep"); };
    document.getElementById("rp-next").onclick = () => { repoState.page += 1; RF.views.repositories(root, "keep"); };

    root.querySelectorAll("button[data-act]").forEach((btn) => {
      btn.onclick = async () => {
        const act = btn.dataset.act;
        const id = Number(btn.dataset.id);
        try {
          if (act === "copy") return RF.copy(btn.dataset.url);
          if (act === "fav") {
            if (btn.dataset.fav === "1") await RF.api(`/api/v1/favorites/${id}`, { method: "DELETE" });
            else await RF.api("/api/v1/favorites", { method: "POST", body: { github_id: id } });
            RF.toast("Favorites updated.", "ok");
          } else if (act === "recap") {
            await RF.api(`/api/v1/repositories/${id}/recapture`, { method: "POST", body: {} });
            RF.toast("Recapture queued.", "ok");
          } else if (act === "deliver") {
            let confirmResend = false;
            if (btn.dataset.del === "delivered" || btn.dataset.del === "uncertain") {
              confirmResend = await RF.confirm("Confirm Resend", `${btn.dataset.name} is already marked "${btn.dataset.del}". Resend anyway?`, "Resend", true);
              if (!confirmResend) return;
            }
            await RF.api(`/api/v1/repositories/${id}/deliver`, { method: "POST", body: { confirm_resend: confirmResend } });
            RF.toast("Delivery queued.", "ok");
          } else if (act === "block") {
            const ok = await RF.confirm("Block Repository", `Add ${btn.dataset.name} to the blocklist?`, "Block", true);
            if (!ok) return;
            await RF.api(`/api/v1/repositories/${id}/block`, { method: "POST", body: {} });
            RF.toast("Repository blocked.", "ok");
          }
          RF.views.repositories(root, "keep");
        } catch (e) { RF.toast(e.message, "err"); }
      };
    });
  };

  RF.views["hidden-gems"] = (root) => RF.views.repositories(root, "hidden-gems");

  RF.views.trending = async function (root) {
    const d = await RF.api("/api/v1/repositories/trending");
    const row = (r) => `<tr><td><a href="${RF.safeUrl(r.url)}" target="_blank" rel="noopener noreferrer"><strong>${E(r.full_name)}</strong></a></td><td class="mono">★ ${RF.fmtNum(r.stars)}</td><td class="mono">${r.viral_score!=null?Number(r.viral_score).toFixed(1):"—"}</td><td class="mono">${r.stars_per_day_measured!=null?Number(r.stars_per_day_measured).toFixed(1)+"/d":"—"}</td></tr>`;
    root.innerHTML = `
      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Top ViralScore (Predicted Potential)</h2></div>
          <div class="table-wrap"><table><thead><tr><th>Repo</th><th>Stars</th><th>Viral</th><th>Measured</th></tr></thead><tbody>${(d.top_viral||[]).map(row).join("") || `<tr><td colspan="4" class="empty">No ranked repositories yet.</td></tr>`}</tbody></table></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Fastest Measured Growth</h2></div>
          <div class="table-wrap"><table><thead><tr><th>Repo</th><th>Stars</th><th>Viral</th><th>Stars/Day</th></tr></thead><tbody>${(d.fastest_growing||[]).map(row).join("") || `<tr><td colspan="4" class="empty">Requires at least two historical star snapshots.</td></tr>`}</tbody></table></div>
        </div>
      </div>`;
  };
})(window.RF);
