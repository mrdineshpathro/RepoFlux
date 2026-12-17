/* Views: System Monitor, Live Logs, Settings, Backups, Updates, Documentation, About */
(function (RF) {
  "use strict";
  const E = RF.esc;

  RF.views.system = async function (root) {
    const [m, h] = await Promise.all([
      RF.api("/api/v1/system/metrics?force=true"),
      RF.api("/api/v1/system/health")
    ]);
    const mem = m.memory || {};
    const disk = (m.storage && m.storage.disk) || {};
    const bat = m.battery || {};
    const p = m.platform || {};
    root.innerHTML = `
      <div class="grid grid-kpi">
        <div class="card"><div class="kpi-label">OS / Arch</div><div class="kpi-value" style="font-size:15px;">${E(p.system)} ${E(p.machine)}</div><div class="kpi-sub">Python ${E(p.python_version)}${p.is_termux?" · Termux":""}</div></div>
        <div class="card kpi-cyan"><div class="kpi-label">CPU Usage</div><div class="kpi-value">${m.cpu.usage_percent!=null?m.cpu.usage_percent+"%":"Unavailable"}</div><div class="kpi-sub">Cores: ${p.cpu_count||"—"}</div></div>
        <div class="card kpi-purple"><div class="kpi-label">RAM Available</div><div class="kpi-value" style="font-size:18px;">${RF.fmtBytes(mem.available_bytes)}</div><div class="kpi-sub">Used: ${mem.used_percent!=null?mem.used_percent+"%":"—"} of ${RF.fmtBytes(mem.total_bytes)}</div></div>
        <div class="card"><div class="kpi-label">RepoFlux / Browser RSS</div><div class="kpi-value" style="font-size:16px;">${RF.fmtBytes(mem.repoflux_total_rss_bytes)}</div><div class="kpi-sub">Browser: ${RF.fmtBytes(mem.browser_rss_bytes)} (${mem.browser_process_count||0})</div></div>
        <div class="card"><div class="kpi-label">Disk Free</div><div class="kpi-value" style="font-size:18px;">${RF.fmtBytes(disk.free_bytes)}</div><div class="kpi-sub">Total: ${RF.fmtBytes(disk.total_bytes)}</div></div>
        <div class="card"><div class="kpi-label">Battery</div><div class="kpi-value" style="font-size:18px;">${bat.available?(bat.percentage+"%"):"Unavailable"}</div><div class="kpi-sub">${bat.available?E(bat.status):E(bat.source||"Termux:API optional")}</div></div>
        <div class="card"><div class="kpi-label">SQLite DB</div><div class="kpi-value" style="font-size:18px;">${m.database.healthy?"Healthy":"Error"}</div><div class="kpi-sub">v${m.database.schema_version} · ${RF.fmtBytes(m.database.size_bytes)}</div></div>
        <div class="card"><div class="kpi-label">Browser</div><div class="kpi-value" style="font-size:18px;">${m.browser.available?"Ready":"Missing"}</div><div class="kpi-sub">${m.browser.remote_configured?"Remote configured":E(m.browser.binary||"Not installed")}</div></div>
      </div>
      <div class="card mt-16">
        <div class="card-header"><h2 class="card-title">Health &amp; Doctor Checks</h2>${RF.badge(h.overall)}</div>
        <div class="table-wrap"><table><thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead><tbody>
          ${(h.checks||[]).concat(h.web_checks||[]).map((c) => `<tr><td class="mono">${E(c.name)}</td><td>${RF.badge(c.status)}</td><td class="muted">${E(c.detail || c.message || "")}</td></tr>`).join("")}
        </tbody></table></div>
      </div>`;
  };

  RF.views.logs = async function (root) {
    let paused = false;
    let level = "ALL", search = "", mod = "";
    root.innerHTML = `
      <div class="card mb-12">
        <form id="lg-filter" class="form-row">
          <div class="field" style="max-width:130px;"><label>Severity</label><select class="select" name="level">${["ALL","DEBUG","INFO","WARNING","ERROR","CRITICAL"].map((l) => `<option value="${l}">${l}</option>`).join("")}</select></div>
          <div class="field"><label>Module</label><input class="input" name="module" placeholder="scheduler, capture…"></div>
          <div class="field"><label>Search</label><input class="input" name="search" placeholder="keyword…"></div>
          <button class="btn btn-primary btn-sm" type="submit">Filter</button>
          <button class="btn btn-sm" id="lg-pause" type="button">Pause Live</button>
          <a class="btn btn-sm" href="/api/v1/logs/download?source=repoflux" download>Download Sanitized</a>
        </form>
      </div>
      <div class="log-box" id="lg-box">Loading logs…</div>`;
    const box = document.getElementById("lg-box");
    function append(e) {
      const div = document.createElement("div");
      div.className = "log-line log-" + (e.level || "INFO");
      div.textContent = `${e.timestamp || ""} | ${(e.level || "INFO").padEnd(7)} | ${e.logger || ""} | ${e.message || ""}`;
      box.appendChild(div);
      while (box.children.length > 800) box.removeChild(box.firstChild);
      if (!paused) box.scrollTop = box.scrollHeight;
    }
    async function load() {
      const p = new URLSearchParams({ limit: "300" });
      if (level !== "ALL") p.set("level", level);
      if (mod) p.set("module", mod);
      if (search) p.set("search", search);
      const d = await RF.api("/api/v1/logs?" + p.toString());
      box.innerHTML = "";
      if (!(d.items||[]).length) box.textContent = "No matching log entries.";
      else d.items.forEach(append);
    }
    await load();
    let es = null;
    if (window.EventSource) {
      es = new EventSource("/api/v1/logs/stream");
      es.addEventListener("log", (ev) => {
        if (paused) return;
        try {
          const e = JSON.parse(ev.data);
          if (level !== "ALL" && e.level !== level) return;
          if (mod && !String(e.logger||"").toLowerCase().includes(mod.toLowerCase())) return;
          if (search && !String(e.message||"").toLowerCase().includes(search.toLowerCase())) return;
          append(e);
        } catch (_) {}
      });
    }
    document.getElementById("lg-pause").onclick = (ev) => { paused = !paused; ev.target.textContent = paused ? "Resume Live" : "Pause Live"; };
    document.getElementById("lg-filter").onsubmit = (ev) => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      level = fd.get("level"); mod = fd.get("module"); search = fd.get("search");
      load();
    };
    RF.activeCleanup = () => { if (es) es.close(); };
  };

  RF.views.settings = async function (root) {
    const d = await RF.api("/api/v1/settings");
    const cfg = d.config || {};
    const rt = cfg._runtime || {};
    const editable = Object.assign({}, cfg);
    delete editable._runtime;
    root.innerHTML = `
      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Web &amp; Appearance</h2></div>
          <form id="st-web" class="form-row">
            <div class="field"><label>Theme</label><select class="select" name="theme"><option value="dark" ${cfg.web.theme==="dark"?"selected":""}>Dark</option><option value="light" ${cfg.web.theme==="light"?"selected":""}>Light</option></select></div>
            <div class="field"><label>Host (restart)</label><input class="input" name="host" value="${E(cfg.web.host)}"></div>
            <div class="field"><label>Port (restart)</label><input class="input" type="number" name="port" value="${E(cfg.web.port)}"></div>
            <div class="field"><label>Session Timeout (min)</label><input class="input" type="number" name="session_timeout_minutes" value="${E(cfg.web.session_timeout_minutes)}"></div>
            <label class="check-field"><input type="checkbox" name="allow_remote_access" ${cfg.web.allow_remote_access?"checked":""}> Allow LAN remote access</label>
            <label class="check-field"><input type="checkbox" name="live_updates" ${cfg.web.live_updates?"checked":""}> Live SSE updates</label>
            <label class="check-field"><input type="checkbox" name="pwa_enabled" ${cfg.web.pwa_enabled?"checked":""}> PWA manifest</label>
            <button class="btn btn-primary btn-sm" type="submit">Save Web Settings</button>
          </form>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Credentials &amp; Password</h2></div>
          <p class="muted mb-12">Stored secrets are never sent back to the browser. GitHub token: ${rt.github_token_configured ? E(rt.github_token_masked) : "not set"}.</p>
          <form id="st-creds" class="form-row mb-12">
            <div class="field"><label>Update GitHub Token</label><input class="input" type="password" name="github_token" autocomplete="new-password" placeholder="ghp_…"></div>
            <button class="btn btn-sm" type="submit">Save Token</button>
          </form>
          <form id="st-pw" class="form-row">
            <div class="field"><label>Current Password</label><input class="input" type="password" name="current_password" required></div>
            <div class="field"><label>New Password (≥8)</label><input class="input" type="password" name="new_password" required minlength="8"></div>
            <button class="btn btn-sm" type="submit">Change Password</button>
          </form>
        </div>
      </div>

      <div class="card mt-16">
        <div class="card-header"><h2 class="card-title">All Configuration Sections (Validated Atomic JSON)</h2></div>
        <p class="muted mb-12">Edit any section (application, github, discovery, ranking, screenshot, packaging, telegram, scheduler, storage, performance, updates, logging, monitoring, analytics).</p>
        <textarea class="textarea mono" id="st-json" rows="18">${E(JSON.stringify(editable, null, 2))}</textarea>
        <div class="mt-12"><button class="btn btn-primary" id="st-save-json" type="button">Validate &amp; Save Full Config</button></div>
      </div>`;

    document.getElementById("st-web").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        const r = await RF.api("/api/v1/settings", { method: "PUT", body: { sections: { web: {
          theme: fd.get("theme"), host: fd.get("host"), port: Number(fd.get("port")),
          session_timeout_minutes: Number(fd.get("session_timeout_minutes")),
          allow_remote_access: fd.get("allow_remote_access")==="on",
          live_updates: fd.get("live_updates")==="on", pwa_enabled: fd.get("pwa_enabled")==="on"
        }}}});
        document.documentElement.dataset.theme = fd.get("theme");
        RF.toast(r.restart_required ? `Saved. Restart required for: ${r.restart_fields.join(", ")}` : "Saved.", "ok");
      } catch (err) { RF.toast(err.message, "err"); }
    };
    document.getElementById("st-creds").onsubmit = async (e) => {
      e.preventDefault();
      const tok = String(new FormData(e.target).get("github_token")||"").trim();
      if (!tok) return;
      try { await RF.api("/api/v1/settings", { method: "PUT", body: { sections: {}, github_token: tok } }); RF.toast("GitHub token saved.", "ok"); RF.reload(); }
      catch (err) { RF.toast(err.message, "err"); }
    };
    document.getElementById("st-pw").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        const r = await RF.api("/api/v1/auth/password", { method: "POST", body: { current_password: fd.get("current_password"), new_password: fd.get("new_password") } });
        RF.csrfToken = r.csrf_token || RF.csrfToken;
        e.target.reset();
        RF.toast("Password changed and other sessions revoked.", "ok");
      } catch (err) { RF.toast(err.message, "err"); }
    };
    document.getElementById("st-save-json").onclick = async () => {
      let parsed;
      try { parsed = JSON.parse(document.getElementById("st-json").value); }
      catch (err) { return RF.toast("Invalid JSON: " + err.message, "err"); }
      delete parsed.config_version;
      try {
        const r = await RF.api("/api/v1/settings", { method: "PUT", body: { sections: parsed } });
        RF.toast(r.restart_required ? `Saved. Restart required for: ${r.restart_fields.join(", ")}` : "Configuration saved.", "ok");
      } catch (err) { RF.toast(err.message, "err"); }
    };
  };

  RF.views.backups = async function (root) {
    const d = await RF.api("/api/v1/backups");
    root.innerHTML = `
      <div class="card mb-12">
        <div class="card-header"><h2 class="card-title">Create Backup</h2></div>
        <form id="bk-form" class="form-row">
          <label class="check-field"><input type="checkbox" name="database_only"> Database only</label>
          <label class="check-field"><input type="checkbox" name="include_screenshots"> Include screenshots</label>
          <label class="check-field"><input type="checkbox" name="include_secrets" id="bk-sec"> Include encrypted .env</label>
          <div class="field"><label>Encryption Passphrase (if .env included)</label><input class="input" type="password" name="passphrase" placeholder="Minimum 8 chars"></div>
          <button class="btn btn-primary btn-sm" type="submit">Create Backup</button>
        </form>
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">Stored Backups (${(d.items||[]).length})</h2></div>
        <div class="table-wrap"><table><thead><tr><th>Archive</th><th>Size</th><th>Modified</th><th>Actions</th></tr></thead><tbody>
          ${(d.items||[]).map((b) => `<tr><td class="mono">${E(b.filename)}</td><td>${RF.fmtBytes(b.size_bytes)}</td><td class="muted">${b.modified_ts?RF.fmtDate(new Date(b.modified_ts*1000).toISOString()):"—"}</td><td><div class="flex">
            ${b.filename.endsWith(".tar.gz")?`<a class="btn btn-sm" href="${E(b.download_url)}" download>Download</a><button class="btn btn-sm" data-bk-ver="${E(b.filename)}">Verify</button><button class="btn btn-sm btn-danger" data-bk-res="${E(b.filename)}">Restore</button>`:`<span class="muted">SQLite snapshot</span>`}
          </div></td></tr>`).join("") || `<tr><td colspan="4" class="empty">No backups created yet.</td></tr>`}
        </tbody></table></div>
      </div>`;
    document.getElementById("bk-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await RF.api("/api/v1/backups", { method: "POST", body: {
          database_only: fd.get("database_only")==="on",
          include_screenshots: fd.get("include_screenshots")==="on",
          include_secrets: fd.get("include_secrets")==="on",
          passphrase: fd.get("passphrase") || null
        }});
        RF.toast("Backup created.", "ok"); RF.reload();
      } catch (err) { RF.toast(err.message, "err"); }
    };
    root.querySelectorAll("[data-bk-ver]").forEach((b) => {
      b.onclick = async () => {
        try { const r = await RF.api(`/api/v1/backups/verify/${encodeURIComponent(b.dataset.bkVer)}`, { method: "POST" }); RF.toast(r.valid ? "Backup integrity verified." : `Invalid: ${r.error}`, r.valid ? "ok" : "err"); }
        catch (e) { RF.toast(e.message, "err"); }
      };
    });
    root.querySelectorAll("[data-bk-res]").forEach((b) => {
      b.onclick = async () => {
        const ok = await RF.confirm("Restore Backup", `Restore ${b.dataset.bkRes}? A safety backup will be created automatically before replacing current state.`, "Restore", true);
        if (!ok) return;
        try { await RF.api("/api/v1/backups/restore", { method: "POST", body: { filename: b.dataset.bkRes, confirm: true } }); RF.toast("Backup restored.", "ok"); RF.reload(); }
        catch (e) { RF.toast(e.message, "err"); }
      };
    });
  };

  RF.views.updates = async function (root) {
    const d = await RF.api("/api/v1/updates/status");
    const lc = d.last_check || {};
    root.innerHTML = `
      <div class="card mb-12">
        <div class="card-header">
          <h2 class="card-title">Software Update Center</h2>
          <div class="flex flex-wrap">
            <button class="btn btn-primary btn-sm" id="up-check">Check for Updates</button>
            ${lc.update_available ? `<button class="btn btn-success btn-sm" id="up-apply">Install v${E(lc.latest_version)}</button>` : ""}
            <button class="btn btn-sm btn-danger" id="up-roll">Rollback</button>
          </div>
        </div>
        <div class="grid grid-kpi mt-12">
          <div class="card"><div class="kpi-label">Installed</div><div class="kpi-value">v${E(d.installed_version)}</div></div>
          <div class="card"><div class="kpi-label">Latest Checked</div><div class="kpi-value">${lc.latest_version?"v"+E(lc.latest_version):"—"}</div><div class="kpi-sub">${lc.update_available?"Update available":"No update pending"}</div></div>
          <div class="card"><div class="kpi-label">Channel</div><div class="kpi-value" style="font-size:18px;">${E(d.channel)}</div><div class="kpi-sub">Auto-install: ${d.automatic_install?"on":"off"}</div></div>
          <div class="card"><div class="kpi-label">Signature Required</div><div class="kpi-value" style="font-size:18px;">${d.require_signature?"Yes":"No"}</div></div>
        </div>
        <p class="muted mt-12">Official source: <a href="${RF.safeUrl(d.releases_url)}" target="_blank" rel="noopener noreferrer">${E(d.releases_url)}</a></p>
        ${lc.release_notes ? `<pre class="doc-pre mt-12" style="max-height:240px;">${E(lc.release_notes)}</pre>` : ""}
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">Update History</h2></div>
        <div class="table-wrap"><table><thead><tr><th>From → To</th><th>Channel</th><th>Status</th><th>Signed</th><th>Recorded</th></tr></thead><tbody>
          ${(d.history||[]).map((u) => `<tr><td class="mono">${E(u.from_version)} → ${E(u.to_version)}</td><td>${E(u.channel)}</td><td>${RF.badge(u.status)}</td><td>${u.signature_verified?"yes":"no"}</td><td class="muted">${RF.fmtDate(u.recorded_at)}</td></tr>`).join("") || `<tr><td colspan="5" class="empty">No updates recorded.</td></tr>`}
        </tbody></table></div>
      </div>`;
    document.getElementById("up-check").onclick = async () => {
      try { const r = await RF.api("/api/v1/updates/check", { method: "POST" }); RF.toast(r.update_available ? `Update v${r.latest_version} available.` : "Already up to date.", "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
    const appBtn = document.getElementById("up-apply");
    if (appBtn) {
      appBtn.onclick = async () => {
        const ok = await RF.confirm("Install Update", `Install RepoFlux v${lc.latest_version}? Checksums and signatures are verified and a backup is created first.`, "Install", false);
        if (!ok) return;
        try { await RF.api("/api/v1/updates/apply", { method: "POST", body: { confirm: true } }); RF.toast("Update installed. Restart service to activate.", "ok"); RF.reload(); }
        catch (e) { RF.toast(e.message, "err"); }
      };
    }
    document.getElementById("up-roll").onclick = async () => {
      const ok = await RF.confirm("Rollback Update", "Roll back to the previous verified release snapshot?", "Rollback", true);
      if (!ok) return;
      try { await RF.api("/api/v1/updates/rollback", { method: "POST", body: { confirm: true } }); RF.toast("Rollback complete.", "ok"); RF.reload(); }
      catch (e) { RF.toast(e.message, "err"); }
    };
  };

  RF.views.docs = async function (root) {
    const list = await RF.api("/api/v1/docs");
    const items = list.items || [];
    root.innerHTML = `
      <div class="card mb-12 flex flex-wrap" id="doc-tabs">
        ${items.map((x, i) => `<button class="btn btn-sm ${i===0?"btn-primary":""}" data-doc="${E(x.id)}">${E(x.title)}</button>`).join("") || `<span class="muted">No bundled docs found.</span>`}
      </div>
      <div class="card"><pre class="doc-pre" id="doc-body">Select a document above.</pre></div>`;
    async function loadDoc(id) {
      root.querySelectorAll("[data-doc]").forEach((b) => b.classList.toggle("btn-primary", b.dataset.doc === id));
      const d = await RF.api(`/api/v1/docs/${encodeURIComponent(id)}`);
      document.getElementById("doc-body").textContent = d.content || "";
    }
    root.querySelectorAll("[data-doc]").forEach((b) => { b.onclick = () => loadDoc(b.dataset.doc); });
    if (items.length) loadDoc(items[0].id);
  };

  RF.views.about = async function (root) {
    const a = await RF.api("/api/v1/status/about");
    root.innerHTML = `
      <div class="card" style="max-width:680px;">
        <img src="/static/images/logo.svg" alt="RepoFlux" style="width:100%;max-width:460px;display:block;margin-bottom:14px;">
        <h2 style="margin:0 0 4px;">${E(a.name)} v${E(a.version)}</h2>
        <p class="muted" style="margin:0 0 8px;">${E(a.edition)}</p>
        <p style="color:var(--cyan);font-weight:600;margin:0 0 16px;">${E(a.tagline)}</p>
        <p>Developed by <strong>${E(a.developer)}</strong> · License: ${E(a.license)}</p>
        <div class="flex flex-wrap mt-12">
          <a class="btn btn-sm" href="${RF.safeUrl(a.github_profile)}" target="_blank" rel="noopener noreferrer">GitHub Profile</a>
          <a class="btn btn-sm" href="${RF.safeUrl(a.github_repository)}" target="_blank" rel="noopener noreferrer">RepoFlux Repository</a>
          <a class="btn btn-sm" href="${RF.safeUrl(a.instagram)}" target="_blank" rel="noopener noreferrer">Instagram</a>
          <a class="btn btn-sm btn-primary" href="${RF.safeUrl(a.support)}" target="_blank" rel="noopener noreferrer">Buy Me a Coffee</a>
        </div>
      </div>`;
  };
})(window.RF);
