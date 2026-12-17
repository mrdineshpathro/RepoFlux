/* Views: Telegram, Delivery Queue, Analytics, Watchlists, Favorites, Scheduler */
(function (RF) {
  "use strict";
  const E = RF.esc;

  RF.views.telegram = async function (root) {
    const [st, hist] = await Promise.all([
      RF.api("/api/v1/telegram/status"),
      RF.api("/api/v1/telegram/history?limit=40")
    ]);
    root.innerHTML = `
      <div class="grid grid-kpi">
        <div class="card kpi-cyan"><div class="kpi-label">Bot</div><div class="kpi-value" style="font-size:18px;">@${E(st.bot_username || "PostRepo_bot")}</div><div class="kpi-sub">${st.bot_token_configured ? "Token: " + E(st.bot_token_masked) : "Token not set"}</div></div>
        <div class="card"><div class="kpi-label">Chat ID</div><div class="kpi-value" style="font-size:18px;">${st.chat_id_configured ? E(st.chat_id_masked) : "Not set"}</div><div class="kpi-sub">${st.paused ? "Delivery PAUSED" : "Delivery Active"}</div></div>
        <div class="card kpi-emerald"><div class="kpi-label">Delivered</div><div class="kpi-value">${RF.fmtNum(st.total_delivered)}</div><div class="kpi-sub">Today: ${st.delivered_today} / ${st.max_daily_deliveries}</div></div>
        <div class="card ${st.uncertain?"kpi-amber":""}"><div class="kpi-label">Pending / Uncertain</div><div class="kpi-value">${st.pending} / ${st.uncertain}</div><div class="kpi-sub">Failed: ${st.failed}</div></div>
      </div>

      <div class="card mt-16">
        <div class="card-header">
          <h2 class="card-title">Telegram Configuration</h2>
          <div class="flex flex-wrap">
            <button class="btn btn-sm" id="tg-test" type="button">Test Connection</button>
            <button class="btn btn-sm" id="tg-pause" type="button">${st.paused ? "Resume Delivery" : "Pause Delivery"}</button>
            <button class="btn btn-sm" id="tg-retry" type="button">Retry Failed</button>
          </div>
        </div>
        <form id="tg-form" class="form-row">
          <div class="field"><label>Delivery Mode</label><select class="select" name="delivery_mode">
            ${["folder","screenshots","full","complete","preview"].map((m) => `<option value="${m}" ${st.delivery_mode===m?"selected":""}>${m}</option>`).join("")}
          </select></div>
          <div class="field"><label>Daily Limit</label><input class="input" type="number" name="max_daily_deliveries" value="${E(st.max_daily_deliveries)}"></div>
          <div class="field"><label>New Bot Token (leave blank to keep)</label><input class="input" type="password" name="bot_token" autocomplete="new-password" placeholder="123456:ABC…"></div>
          <div class="field"><label>New Chat ID (leave blank to keep)</label><input class="input" type="text" name="chat_id" placeholder="-100… or user id"></div>
          <label class="check-field"><input type="checkbox" name="enabled" ${st.enabled?"checked":""}> Enabled</label>
          <label class="check-field"><input type="checkbox" name="send_link_separately" ${st.send_link_separately?"checked":""}> Msg 1: URL</label>
          <label class="check-field"><input type="checkbox" name="send_zip_archive" ${st.send_zip_archive?"checked":""}> Msg 2: ZIP</label>
          <label class="check-field"><input type="checkbox" name="send_individual_screenshots" ${st.send_individual_screenshots?"checked":""}> Optional media group</label>
          <button class="btn btn-primary btn-sm" type="submit">Save</button>
        </form>
      </div>

      <div class="card mt-16">
        <div class="card-header"><h2 class="card-title">Recent Delivery History</h2></div>
        <div class="table-wrap"><table><thead><tr><th>Repository</th><th>Outcome</th><th>Msg ID</th><th>Recorded</th></tr></thead><tbody>
          ${(hist.deliveries||[]).map((h) => `<tr><td>${E(h.full_name || h.github_id)}</td><td>${RF.badge(h.outcome)}</td><td class="mono">${E(h.telegram_message_id || "—")}</td><td class="muted">${RF.fmtDate(h.recorded_at)}</td></tr>`).join("") || `<tr><td colspan="4" class="empty">No deliveries recorded yet.</td></tr>`}
        </tbody></table></div>
      </div>`;

    document.getElementById("tg-test").onclick = async () => {
      try { const r = await RF.api("/api/v1/telegram/test", { method: "POST", body: { send_probe: false } }); RF.toast(r.ok !== false ? "Telegram connected." : "Test failed.", r.ok !== false ? "ok" : "err"); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("tg-pause").onclick = async () => {
      try { await RF.api(st.paused ? "/api/v1/telegram/resume" : "/api/v1/telegram/pause", { method: "POST" }); RF.toast("Updated.", "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("tg-retry").onclick = async () => {
      try { const r = await RF.api("/api/v1/telegram/retry-failed", { method: "POST", body: {} }); RF.toast(`Re-queued ${r.requeued} failed component(s).`, "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("tg-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const body = {
        delivery_mode: fd.get("delivery_mode"),
        max_daily_deliveries: Number(fd.get("max_daily_deliveries")),
        enabled: fd.get("enabled") === "on",
        send_link_separately: fd.get("send_link_separately") === "on",
        send_zip_archive: fd.get("send_zip_archive") === "on",
        send_individual_screenshots: fd.get("send_individual_screenshots") === "on"
      };
      if (String(fd.get("bot_token") || "").trim()) body.bot_token = String(fd.get("bot_token")).trim();
      if (String(fd.get("chat_id") || "").trim()) body.chat_id = String(fd.get("chat_id")).trim();
      try { await RF.api("/api/v1/telegram/config", { method: "PUT", body }); RF.toast("Telegram configuration saved.", "ok"); RF.reload(); }
      catch (err) { RF.toast(err.message, "err"); }
    };
  };

  RF.views.queue = async function (root) {
    const d = await RF.api("/api/v1/queue");
    const st = d.stages || {};
    root.innerHTML = `
      <div class="card mb-12">
        <div class="card-header">
          <h2 class="card-title">Pipeline Stages</h2>
          <div class="flex flex-wrap">
            <button class="btn btn-sm" id="q-pause" type="button">${d.paused ? "Resume Queue" : "Pause Queue"}</button>
            <button class="btn btn-sm btn-primary" id="q-retry" type="button">Retry Known Failed</button>
          </div>
        </div>
        <div class="flex flex-wrap">
          ${Object.entries(st).map(([k, v]) => RF.badge(`${k}: ${v}`)).join("") || `<span class="muted">No items tracked yet.</span>`}
        </div>
      </div>

      ${(d.uncertain||[]).length ? `
      <div class="card mb-12" style="border-color:var(--amber);">
        <div class="card-header"><h2 class="card-title" style="color:var(--amber);">Uncertain Deliveries (Manual Reconciliation Required)</h2></div>
        <p class="muted mb-12">RepoFlux never auto-retries uncertain Telegram uploads to avoid duplicates. Confirm in Telegram before resolving.</p>
        <div class="table-wrap"><table><thead><tr><th>Repository</th><th>Last Error</th><th>Resolve</th></tr></thead><tbody>
          ${d.uncertain.map((u) => `<tr><td>${E(u.full_name)}</td><td class="muted">${E(u.last_error || "—")}</td><td><div class="flex">
            <button class="btn btn-sm btn-success" data-res-id="${u.github_id}" data-res="delivered">Mark Delivered</button>
            <button class="btn btn-sm btn-danger" data-res-id="${u.github_id}" data-res="retry">Re-queue Retry</button>
          </div></td></tr>`).join("")}
        </tbody></table></div>
      </div>` : ""}

      <div class="card">
        <div class="card-header"><h2 class="card-title">Active &amp; Recent Queue Tasks (${(d.items||[]).length})</h2></div>
        <div class="table-wrap"><table><thead><tr><th>ID</th><th>Repository</th><th>Type</th><th>Status</th><th>Priority</th><th>Attempts</th><th>Last Error</th><th>Actions</th></tr></thead><tbody>
          ${(d.items||[]).map((t) => `<tr>
            <td class="mono">${t.id}</td>
            <td>${E(t.full_name || t.github_id)}</td>
            <td>${RF.badge(t.task_type, "purple")}</td>
            <td>${RF.badge(t.status)}</td>
            <td><input class="input" style="width:68px;padding:3px 6px;" type="number" data-prio-id="${t.id}" value="${t.priority || 0}"></td>
            <td class="mono">${t.attempts}/${t.max_attempts}</td>
            <td class="muted truncate">${E(t.last_error || "—")}</td>
            <td>${["pending","retry_scheduled"].includes(t.status) ? `<button class="btn btn-sm btn-danger" data-cancel="${t.id}">Cancel</button>` : "—"}</td>
          </tr>`).join("") || `<tr><td colspan="8" class="empty">Queue is empty.</td></tr>`}
        </tbody></table></div>
      </div>`;

    document.getElementById("q-pause").onclick = async () => {
      try { await RF.api(d.paused ? "/api/v1/queue/resume" : "/api/v1/queue/pause", { method: "POST" }); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    document.getElementById("q-retry").onclick = async () => {
      try { const r = await RF.api("/api/v1/queue/retry", { method: "POST", body: {} }); RF.toast(`Re-queued ${r.requeued} task(s).`, "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    root.querySelectorAll("[data-cancel]").forEach((b) => {
      b.onclick = async () => {
        try { await RF.api(`/api/v1/queue/tasks/${b.dataset.cancel}/cancel`, { method: "POST" }); RF.toast("Task cancelled.", "ok"); RF.reload(); }
        catch (e) { RF.toast(e.message, "err"); }
      };
    });
    root.querySelectorAll("[data-prio-id]").forEach((inp) => {
      inp.onchange = async () => {
        try { await RF.api(`/api/v1/queue/tasks/${inp.dataset.prioId}/priority`, { method: "PATCH", body: { priority: Number(inp.value) } }); RF.toast("Priority saved.", "ok"); }
        catch (e) { RF.toast(e.message, "err"); }
      };
    });
    root.querySelectorAll("[data-res-id]").forEach((b) => {
      b.onclick = async () => {
        const ok = await RF.confirm("Resolve Uncertain Delivery", `Mark repository ${b.dataset.resId} as "${b.dataset.res}"?`, "Confirm", true);
        if (!ok) return;
        try { await RF.api(`/api/v1/queue/uncertain/${b.dataset.resId}/resolve`, { method: "POST", body: { resolution: b.dataset.res } }); RF.toast("Resolved.", "ok"); RF.reload(); }
        catch (e) { RF.toast(e.message, "err"); }
      };
    });
  };

  let anaState = { mode: "30", since: "", until: "" };
  RF.views.analytics = async function (root) {
    const qs = anaState.mode === "custom" && anaState.since
      ? `since=${encodeURIComponent(anaState.since + "T00:00:00Z")}` + (anaState.until ? `&until=${encodeURIComponent(anaState.until + "T23:59:59Z")}` : "")
      : `days=${encodeURIComponent(anaState.mode)}`;
    const d = await RF.api(`/api/v1/analytics/summary?${qs}`);
    const r = d.rates || {};
    root.innerHTML = `
      <div class="card mb-12">
        <div class="flex-between flex-wrap">
          <div class="flex flex-wrap">
            ${[["1","Today"],["7","7 Days"],["30","30 Days"],["90","90 Days"],["custom","Custom"]].map(([m,lbl]) => `<button class="btn btn-sm ${anaState.mode===m?"btn-primary":""}" data-days="${m}">${lbl}</button>`).join("")}
          </div>
          <div class="flex">
            <a class="btn btn-sm" href="/api/v1/analytics/export?fmt=csv&${qs}" download>Export CSV</a>
            <a class="btn btn-sm" href="/api/v1/analytics/export?fmt=json&${qs}" download>Export JSON</a>
          </div>
        </div>
        ${anaState.mode === "custom" ? `
        <form id="an-custom" class="form-row mt-12">
          <div class="field"><label>From (UTC)</label><input class="input" type="date" name="since" required value="${E(anaState.since)}"></div>
          <div class="field"><label>To (UTC)</label><input class="input" type="date" name="until" value="${E(anaState.until)}"></div>
          <button class="btn btn-primary btn-sm" type="submit">Apply Range</button>
        </form>` : ""}
      </div>
      <div class="grid grid-kpi mb-12">
        <div class="card"><div class="kpi-label">Discovery Success</div><div class="kpi-value">${r.discovery_success_rate!=null?r.discovery_success_rate+"%":"—"}</div></div>
        <div class="card"><div class="kpi-label">Capture Success</div><div class="kpi-value">${r.capture_success_rate!=null?r.capture_success_rate+"%":"—"}</div></div>
        <div class="card"><div class="kpi-label">Delivery Success</div><div class="kpi-value">${r.delivery_success_rate!=null?r.delivery_success_rate+"%":"—"}</div></div>
        <div class="card"><div class="kpi-label">Avg Capture Time</div><div class="kpi-value">${r.avg_capture_duration_seconds!=null?r.avg_capture_duration_seconds+"s":"—"}</div></div>
      </div>
      <div class="grid grid-2">
        <div class="card"><div class="card-header"><h2 class="card-title">Daily Discoveries</h2></div><div class="chart-box" id="an-daily"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Weekly Discoveries</h2></div><div class="chart-box" id="an-week"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Monthly Discoveries</h2></div><div class="chart-box" id="an-month"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Category Distribution</h2></div><div class="chart-box" id="an-cat"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Languages</h2></div><div class="chart-box" id="an-lang"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Deliveries Over Time</h2></div><div class="chart-box" id="an-del"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Delivery Outcomes</h2></div><div class="chart-box" id="an-del-out"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Screenshot Activity</h2></div><div class="chart-box" id="an-shot"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Capture Modes</h2></div><div class="chart-box" id="an-cap-mode"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">ViralScore Distribution (Predicted)</h2></div><div class="chart-box" id="an-viral"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Star Distribution</h2></div><div class="chart-box" id="an-stars"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Measured Star &amp; Fork Growth</h2></div><div class="chart-box" id="an-growth"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Top Repository Owners</h2></div><div class="chart-box" id="an-owners"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Pipeline Stage Breakdown</h2></div><div class="chart-box" id="an-stages"></div></div>
        <div class="card"><div class="card-header"><h2 class="card-title">Package Storage Growth (KB)</h2></div><div class="chart-box" id="an-store"></div></div>
      </div>`;
    RF.renderBarChart(document.getElementById("an-daily"), d.daily_discoveries, { color: "#22d3ee" });
    RF.renderBarChart(document.getElementById("an-week"), d.weekly_discoveries, { color: "#38bdf8" });
    RF.renderBarChart(document.getElementById("an-month"), d.monthly_discoveries, { color: "#a855f7" });
    RF.renderDonutChart(document.getElementById("an-cat"), d.categories);
    RF.renderDonutChart(document.getElementById("an-lang"), d.languages);
    RF.renderLineChart(document.getElementById("an-del"), [
      { name: "Delivered", color: "#22c55e", data: (d.deliveries||[]).map((x) => ({ label: x.label, value: x.delivered })) },
      { name: "Failed", color: "#ef4444", data: (d.deliveries||[]).map((x) => ({ label: x.label, value: x.failed })) },
      { name: "Uncertain", color: "#f59e0b", data: (d.deliveries||[]).map((x) => ({ label: x.label, value: x.uncertain })) }
    ]);
    RF.renderDonutChart(document.getElementById("an-del-out"), d.delivery_outcomes);
    RF.renderBarChart(document.getElementById("an-shot"), d.screenshots, { color: "#22c55e" });
    RF.renderDonutChart(document.getElementById("an-cap-mode"), d.capture_modes);
    RF.renderBarChart(document.getElementById("an-viral"), d.viral_score_distribution, { multiColor: true });
    RF.renderBarChart(document.getElementById("an-stars"), d.star_distribution, { multiColor: true });
    RF.renderLineChart(document.getElementById("an-growth"), [
      { name: "Stars", color: "#22d3ee", data: (d.observed_growth||[]).map((x) => ({ label: x.label, value: x.stars })) },
      { name: "Forks", color: "#22c55e", data: (d.observed_growth||[]).map((x) => ({ label: x.label, value: x.forks })) }
    ]);
    RF.renderBarChart(document.getElementById("an-owners"), d.top_owners, { color: "#a855f7" });
    RF.renderBarChart(document.getElementById("an-stages"), d.pipeline_stages, { multiColor: true });
    RF.renderBarChart(document.getElementById("an-store"), (d.storage_growth||[]).map((x) => ({ label: x.label, value: Math.round((x.bytes||0)/1024) })), { color: "#f59e0b" });
    root.querySelectorAll("[data-days]").forEach((b) => { b.onclick = () => { anaState.mode = b.dataset.days; RF.views.analytics(root); }; });
    const cf = document.getElementById("an-custom");
    if (cf) {
      cf.onsubmit = (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        anaState.since = String(fd.get("since") || "");
        anaState.until = String(fd.get("until") || "");
        RF.views.analytics(root);
      };
    }
  };

  RF.views.watchlists = async function (root) {
    const d = await RF.api("/api/v1/watchlists");
    root.innerHTML = `
      <div class="card mb-12">
        <div class="card-header"><h2 class="card-title">Add Watchlist Target</h2></div>
        <form id="wl-form" class="form-row">
          <div class="field"><label>Type</label><select class="select" name="entry_type">
            <option value="developer">Developer</option><option value="organization">Organization</option>
            <option value="repository">Repository</option><option value="topic">Topic</option><option value="keyword">Keyword</option>
          </select></div>
          <div class="field"><label>Target</label><input class="input" name="target" required placeholder="owner or owner/repo"></div>
          <label class="check-field"><input type="checkbox" name="notify_new_repos" checked> New repos</label>
          <label class="check-field"><input type="checkbox" name="notify_releases"> Releases (opt-in)</label>
          <label class="check-field"><input type="checkbox" name="notify_star_growth"> Star growth</label>
          <button class="btn btn-primary btn-sm" type="submit">Add</button>
        </form>
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">Watchlist Entries (${(d.entries||[]).length})</h2></div>
        <div class="table-wrap"><table><thead><tr><th>Type</th><th>Target</th><th>Alerts</th><th>Last Checked</th><th></th></tr></thead><tbody>
          ${(d.entries||[]).map((w) => `<tr><td>${RF.badge(w.entry_type,"cyan")}</td><td class="mono">${E(w.target)}</td><td class="muted">${[w.notify_new_repos&&"new",w.notify_releases&&"releases",w.notify_star_growth&&"stars"].filter(Boolean).join(", ")||"—"}</td><td class="muted">${RF.fmtDate(w.last_checked_at)}</td><td><button class="btn btn-sm btn-danger" data-wl-del="${w.id}">Remove</button></td></tr>`).join("") || `<tr><td colspan="5" class="empty">No watchlist entries yet.</td></tr>`}
        </tbody></table></div>
      </div>`;
    document.getElementById("wl-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await RF.api("/api/v1/watchlists", { method: "POST", body: { entry_type: fd.get("entry_type"), target: fd.get("target"), notify_new_repos: fd.get("notify_new_repos")==="on", notify_releases: fd.get("notify_releases")==="on", notify_star_growth: fd.get("notify_star_growth")==="on" } });
        RF.toast("Added to watchlist.", "ok"); RF.reload();
      } catch (err) { RF.toast(err.message, "err"); }
    };
    root.querySelectorAll("[data-wl-del]").forEach((b) => {
      b.onclick = async () => { try { await RF.api(`/api/v1/watchlists/${b.dataset.wlDel}`, { method: "DELETE" }); RF.toast("Removed.", "ok"); RF.reload(); } catch (e) { RF.toast(e.message, "err"); } };
    });
  };

  RF.views.favorites = async function (root) {
    const d = await RF.api("/api/v1/favorites");
    root.innerHTML = `<div class="card"><div class="card-header"><h2 class="card-title">Favorite Repositories (${(d.items||[]).length})</h2></div>
      <div class="table-wrap"><table><thead><tr><th>Repository</th><th>Note</th><th>Added</th><th></th></tr></thead><tbody>
        ${(d.items||[]).map((f) => `<tr><td><a href="${RF.safeUrl(f.url)}" target="_blank" rel="noopener noreferrer"><strong>${E(f.full_name)}</strong></a></td><td>${E(f.note||"—")}</td><td class="muted">${RF.fmtDate(f.created_at)}</td><td><button class="btn btn-sm btn-danger" data-fav-del="${f.github_id}">Remove</button></td></tr>`).join("") || `<tr><td colspan="4" class="empty">No favorites saved yet.</td></tr>`}
      </tbody></table></div></div>`;
    root.querySelectorAll("[data-fav-del]").forEach((b) => {
      b.onclick = async () => { try { await RF.api(`/api/v1/favorites/${b.dataset.favDel}`, { method: "DELETE" }); RF.reload(); } catch (e) { RF.toast(e.message, "err"); } };
    });
  };

  RF.views.scheduler = async function (root) {
    const d = await RF.api("/api/v1/scheduler");
    root.innerHTML = `
      <div class="grid grid-kpi mb-12">
        <div class="card kpi-cyan"><div class="kpi-label">Mode</div><div class="kpi-value">${E(d.mode)}</div><div class="kpi-sub">Interval: ${d.scan_interval_seconds}s</div></div>
        <div class="card"><div class="kpi-label">Last Scan</div><div class="kpi-value" style="font-size:14px;">${RF.fmtDate(d.last_scan_at)}</div></div>
        <div class="card"><div class="kpi-label">Next Scan</div><div class="kpi-value" style="font-size:14px;">${RF.fmtDate(d.next_scan_at)}</div></div>
        <div class="card"><div class="kpi-label">Worker Service</div><div class="kpi-value" style="font-size:18px;">${d.service.running?"Running":"Stopped"}</div><div class="kpi-sub">Missed: ${d.missed_scans}</div></div>
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">Scheduler Configuration</h2></div>
        <form id="sch-form" class="form-row">
          <div class="field"><label>Mode</label><select class="select" name="mode">
            <option value="eco" ${d.mode==="eco"?"selected":""}>Eco (12h)</option>
            <option value="balanced" ${d.mode==="balanced"?"selected":""}>Balanced (6h)</option>
            <option value="active" ${d.mode==="active"?"selected":""}>Active (3h)</option>
            <option value="turbo" ${d.mode==="turbo"?"selected":""}>Turbo (1h)</option>
            <option value="custom" ${d.mode==="custom"?"selected":""}>Custom</option>
          </select></div>
          <div class="field"><label>Interval (sec)</label><input class="input" type="number" name="scan_interval_seconds" value="${E(d.scan_interval_seconds)}"></div>
          <div class="field"><label>Daily Delivery Limit</label><input class="input" type="number" name="max_daily_deliveries" value="${E(d.max_daily_deliveries)}"></div>
          <div class="field"><label>Timezone</label><input class="input" name="timezone" value="${E(d.timezone)}"></div>
          <div class="field"><label>Preferred Hours (0-23, comma)</label><input class="input" name="preferred_delivery_hours" value="${E((d.preferred_delivery_hours||[]).join(","))}"></div>
          <div class="field"><label>Active Days</label><input class="input" name="active_days" value="${E((d.active_days||[]).join(","))}"></div>
          <label class="check-field"><input type="checkbox" name="wifi_only_upload" ${d.wifi_only_upload?"checked":""}> Wi-Fi only upload</label>
          <label class="check-field"><input type="checkbox" name="charging_only_capture" ${d.charging_only_capture?"checked":""}> Charging only capture</label>
          <label class="check-field"><input type="checkbox" name="battery_aware" ${d.battery_aware?"checked":""}> Battery aware</label>
          <button class="btn btn-primary btn-sm" type="submit">Save Schedule</button>
        </form>
      </div>`;
    document.getElementById("sch-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const hrs = String(fd.get("preferred_delivery_hours")||"").split(",").map((x)=>x.trim()).filter(Boolean).map(Number);
      const days = String(fd.get("active_days")||"").split(",").map((x)=>x.trim()).filter(Boolean);
      try {
        await RF.api("/api/v1/scheduler", { method: "PUT", body: {
          mode: fd.get("mode"), scan_interval_seconds: Number(fd.get("scan_interval_seconds")),
          max_daily_deliveries: Number(fd.get("max_daily_deliveries")), timezone: fd.get("timezone"),
          preferred_delivery_hours: hrs, active_days: days,
          wifi_only_upload: fd.get("wifi_only_upload")==="on",
          charging_only_capture: fd.get("charging_only_capture")==="on",
          battery_aware: fd.get("battery_aware")==="on"
        }});
        RF.toast("Scheduler updated.", "ok"); RF.reload();
      } catch (err) { RF.toast(err.message, "err"); }
    };
  };
})(window.RF);
