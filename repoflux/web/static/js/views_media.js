/* Views: Screenshots Gallery (w/ lightbox, zoom, swipe, keyboard), Capture Manager, Packages */
(function (RF) {
  "use strict";
  const E = RF.esc;

  function openLightbox(images, startIdx) {
    if (!images || !images.length) return;
    let idx = Math.max(0, Math.min(images.length - 1, startIdx || 0));
    let zoom = 1;
    let touchStartX = null;
    const root = document.getElementById("lightbox-root");

    function render() {
      const im = images[idx];
      root.innerHTML = `
        <div class="lightbox" id="rf-lb">
          <div class="lightbox-bar">
            <strong>${E(im.name)}</strong>
            <span class="muted">${idx + 1} / ${images.length} · ${im.width}×${im.height} · ${RF.fmtBytes(im.size_bytes)}</span>
            <div class="topbar-right">
              <button class="btn btn-sm" id="lb-prev" type="button">←</button>
              <button class="btn btn-sm" id="lb-next" type="button">→</button>
              <button class="btn btn-sm" id="lb-zout" type="button">−</button>
              <button class="btn btn-sm" id="lb-zin" type="button">+</button>
              <a class="btn btn-sm btn-primary" href="${E(im.download_url)}" download>Download</a>
              <button class="btn btn-sm" id="lb-close" type="button">✕</button>
            </div>
          </div>
          <div class="lightbox-stage" id="lb-stage">
            <img src="${E(im.full_url)}" alt="${E(im.name)}" style="transform:scale(${zoom});">
          </div>
        </div>`;
      document.getElementById("lb-prev").onclick = () => { idx = (idx - 1 + images.length) % images.length; zoom = 1; render(); };
      document.getElementById("lb-next").onclick = () => { idx = (idx + 1) % images.length; zoom = 1; render(); };
      document.getElementById("lb-zout").onclick = () => { zoom = Math.max(0.5, +(zoom - 0.25).toFixed(2)); render(); };
      document.getElementById("lb-zin").onclick = () => { zoom = Math.min(3, +(zoom + 0.25).toFixed(2)); render(); };
      document.getElementById("lb-close").onclick = close;
      const stage = document.getElementById("lb-stage");
      stage.ontouchstart = (e) => { touchStartX = e.changedTouches[0].clientX; };
      stage.ontouchend = (e) => {
        if (touchStartX === null) return;
        const dx = e.changedTouches[0].clientX - touchStartX;
        touchStartX = null;
        if (Math.abs(dx) > 50) {
          idx = dx < 0 ? (idx + 1) % images.length : (idx - 1 + images.length) % images.length;
          zoom = 1; render();
        }
      };
    }

    function onKey(e) {
      if (e.key === "Escape") close();
      else if (e.key === "ArrowRight") { idx = (idx + 1) % images.length; zoom = 1; render(); }
      else if (e.key === "ArrowLeft") { idx = (idx - 1 + images.length) % images.length; zoom = 1; render(); }
    }
    function close() { window.removeEventListener("keydown", onKey); root.innerHTML = ""; }
    window.addEventListener("keydown", onKey);
    render();
  }

  async function renderFolderGallery(root, folderName) {
    const d = await RF.api(`/api/v1/screenshots/folder/${encodeURIComponent(folderName)}`);
    const verticals = d.vertical || [];
    const extras = d.extras || [];
    const allImgs = verticals.concat(extras);
    root.innerHTML = `
      <div class="card mb-12">
        <div class="flex-between">
          <div>
            <button class="btn btn-sm" id="gal-back" type="button">← Back to Gallery</button>
            <strong style="margin-left:8px;">${E(d.folder_name)}</strong>
            ${d.repo_url ? `<a style="margin-left:8px;" href="${RF.safeUrl(d.repo_url)}" target="_blank" rel="noopener noreferrer">Open GitHub ↗</a>` : ""}
          </div>
          <div class="flex flex-wrap">
            ${d.full_page ? `<a class="btn btn-sm" href="${E(d.full_page.download_url)}" download>Download Full PNG</a>` : ""}
            ${(d.packages||[]).map((p) => `<a class="btn btn-sm btn-primary" href="${E(p.download_url)}" download>ZIP: ${E(p.name)} (${RF.fmtBytes(p.size_bytes)})</a>`).join("")}
          </div>
        </div>
      </div>

      <div class="tabs">
        <button class="tab-btn active" data-tab="vertical" type="button">Vertical 9:16 (${verticals.length})</button>
        <button class="tab-btn" data-tab="full" type="button">Full-Page Scrollable</button>
        ${extras.length ? `<button class="tab-btn" data-tab="extra" type="button">Extra Pages (${extras.length})</button>` : ""}
      </div>
      <div id="gal-tab-body"></div>`;

    const body = document.getElementById("gal-tab-body");
    function showTab(tab) {
      root.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
      if (tab === "full") {
        if (!d.full_page) { body.innerHTML = `<div class="empty">No full-page screenshot available for this repository.</div>`; return; }
        body.innerHTML = `<div class="muted mb-12">${E(d.full_page.name)} · ${d.full_page.width}×${d.full_page.height} · ${RF.fmtBytes(d.full_page.size_bytes)} · Captured ${RF.fmtDate(d.full_page.modified_at)}</div>
          <div class="full-scroll-viewer"><img src="${E(d.full_page.full_url)}" loading="lazy" alt="Full page"></div>`;
      } else {
        const list = tab === "extra" ? extras : verticals;
        if (!list.length) { body.innerHTML = `<div class="empty">No screenshots in this tab.</div>`; return; }
        body.innerHTML = `<div class="gallery-grid">${list.map((im, i) => `
          <div class="shot-card" data-idx="${i}">
            <img src="${E(im.preview_url)}" loading="lazy" alt="${E(im.name)}">
            <div class="shot-meta"><span>#${im.sequence || i + 1}</span><span>${im.width}×${im.height} · ${RF.fmtBytes(im.size_bytes)}</span></div>
          </div>`).join("")}</div>`;
        body.querySelectorAll(".shot-card").forEach((card) => {
          card.onclick = () => openLightbox(list, Number(card.dataset.idx));
        });
      }
    }
    document.getElementById("gal-back").onclick = () => RF.views.screenshots(root);
    root.querySelectorAll(".tab-btn").forEach((b) => { b.onclick = () => showTab(b.dataset.tab); });
    showTab(verticals.length ? "vertical" : "full");
  }

  RF.views.screenshots = async function (root, q) {
    const qs = q ? "?q=" + encodeURIComponent(q) : "";
    const d = await RF.api("/api/v1/screenshots/gallery" + qs);
    root.innerHTML = `
      <div class="card mb-12">
        <form id="gal-search" class="form-row">
          <div class="field"><label>Filter Folders</label><input class="input" name="q" placeholder="owner_repo_id…" value="${E(q || "")}"></div>
          <button class="btn btn-primary btn-sm" type="submit">Search</button>
          <a class="btn btn-sm" href="/capture" data-nav="capture">New Manual Capture</a>
        </form>
      </div>
      <div class="gallery-grid">
        ${(d.items||[]).map((it) => `
          <div class="shot-card" data-folder="${E(it.folder_name)}">
            ${it.cover ? `<img src="${E(it.cover.preview_url)}" loading="lazy" alt="${E(it.folder_name)}">` : `<div class="empty">No preview</div>`}
            <div class="shot-meta" style="flex-direction:column;">
              <strong style="color:var(--text);" class="truncate">${E(it.folder_name)}</strong>
              <span>${it.vertical_count} slices · ${it.has_full_page ? "full + " : ""}${RF.fmtBytes(it.total_bytes)}</span>
            </div>
          </div>`).join("") || `<div class="empty card" style="grid-column:1/-1;">No captured screenshots yet.</div>`}
      </div>`;
    document.getElementById("gal-search").onsubmit = (e) => { e.preventDefault(); RF.views.screenshots(root, new FormData(e.target).get("q")); };
    root.querySelectorAll("[data-folder]").forEach((el) => { el.onclick = () => renderFolderGallery(root, el.dataset.folder); });
  };

  RF.views.capture = async function (root) {
    const d = await RF.api("/api/v1/screenshots/capture/state");
    const cs = d.capture_state || {};
    const s = d.settings || {};
    root.innerHTML = `
      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Manual Repository Capture</h2>${RF.badge(cs.running ? cs.stage : "idle", cs.running ? "cyan" : "")}</div>
          <form id="cap-form">
            <div class="field mb-12"><label>Public GitHub Repository URL</label><input class="input" name="url" type="url" required placeholder="https://github.com/owner/repository"></div>
            <div class="form-row mb-12">
              <div class="field"><label>Capture Mode</label><select class="select" name="capture_mode">
                ${["combined","full","vertical","readme","extended"].map((m) => `<option value="${m}" ${s.capture_mode===m?"selected":""}>${m}</option>`).join("")}
              </select></div>
              <div class="field"><label>Theme</label><select class="select" name="theme">
                <option value="dark" ${s.theme==="dark"?"selected":""}>Dark</option>
                <option value="light" ${s.theme==="light"?"selected":""}>Light</option>
              </select></div>
            </div>
            <label class="check-field mb-12"><input type="checkbox" name="send_to_telegram"> Also queue for Telegram delivery (local-only by default)</label>
            <div><button class="btn btn-primary" type="submit" ${cs.running?"disabled":""}>${cs.running?"Capture In Progress…":"Start Capture"}</button></div>
          </form>
          ${cs.url ? `<div class="muted mt-12">Last: <span class="mono">${E(cs.url)}</span> · Stage: ${E(cs.stage)} · Height: ${cs.page_height || 0}px · Slices: ${cs.screenshots || 0}${cs.last_error ? ` · <span style="color:var(--red);">${E(cs.last_error)}</span>` : ""}</div>` : ""}
        </div>

        <div class="card">
          <div class="card-header"><h2 class="card-title">Capture Settings (Default 1080×1920 PNG)</h2></div>
          <form id="cap-set-form" class="form-row">
            <div class="field"><label>Width</label><input class="input" type="number" name="width" value="${E(s.width || 1080)}"></div>
            <div class="field"><label>Height</label><input class="input" type="number" name="height" value="${E(s.height || 1920)}"></div>
            <div class="field"><label>Overlap (px)</label><input class="input" type="number" name="overlap_pixels" value="${E(s.overlap_pixels ?? 120)}"></div>
            <div class="field"><label>Page Zoom</label><input class="input" type="number" step="0.1" name="page_zoom" value="${E(s.page_zoom ?? 1.0)}"></div>
            <div class="field"><label>Timeout (s)</label><input class="input" type="number" name="timeout_seconds" value="${E(s.timeout_seconds ?? 45)}"></div>
            <div class="field"><label>Max Page Height</label><input class="input" type="number" name="max_page_height" value="${E(s.max_page_height ?? 60000)}"></div>
            <div class="field"><label>Max Screenshots</label><input class="input" type="number" name="max_screenshots" value="${E(s.max_screenshots ?? 80)}"></div>
            <div class="field"><label>Concurrency</label><input class="input" type="number" name="concurrency" min="1" max="4" value="${E(s.concurrency ?? 1)}"></div>
            <label class="check-field"><input type="checkbox" name="auto_scroll" ${s.auto_scroll!==false?"checked":""}> Auto-scroll</label>
            <label class="check-field"><input type="checkbox" name="wait_for_images" ${s.wait_for_images!==false?"checked":""}> Lazy images</label>
            <button class="btn btn-primary btn-sm" type="submit">Save</button>
          </form>
        </div>
      </div>

      <div class="card mt-16">
        <div class="card-header"><h2 class="card-title">Recent Capture Jobs</h2></div>
        <div class="table-wrap"><table><thead><tr><th>Repo</th><th>Mode</th><th>Stage</th><th>Status</th><th>Height</th><th>Slices</th><th>Started</th></tr></thead><tbody>
          ${(d.recent_jobs||[]).map((j) => `<tr><td>${E(j.full_name || j.url)}</td><td>${E(j.capture_mode)}</td><td>${E(j.stage)}</td><td>${RF.badge(j.status)}</td><td class="mono">${j.page_height||0}px</td><td class="mono">${j.captured_screenshots||0}</td><td class="muted">${RF.fmtDate(j.started_at)}</td></tr>`).join("") || `<tr><td colspan="7" class="empty">No capture jobs recorded yet.</td></tr>`}
        </tbody></table></div>
      </div>`;

    document.getElementById("cap-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await RF.api("/api/v1/screenshots/capture", {
          method: "POST",
          body: {
            url: fd.get("url"),
            capture_mode: fd.get("capture_mode"),
            theme: fd.get("theme"),
            send_to_telegram: fd.get("send_to_telegram") === "on"
          }
        });
        RF.toast("Capture queued.", "ok");
        RF.reload();
      } catch (err) { RF.toast(err.message, "err"); }
    };
    document.getElementById("cap-set-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await RF.api("/api/v1/screenshots/capture/settings", {
          method: "PUT",
          body: {
            width: Number(fd.get("width")),
            height: Number(fd.get("height")),
            overlap_pixels: Number(fd.get("overlap_pixels")),
            page_zoom: Number(fd.get("page_zoom")),
            timeout_seconds: Number(fd.get("timeout_seconds")),
            max_page_height: Number(fd.get("max_page_height")),
            max_screenshots: Number(fd.get("max_screenshots")),
            concurrency: Number(fd.get("concurrency")),
            auto_scroll: fd.get("auto_scroll") === "on",
            wait_for_images: fd.get("wait_for_images") === "on",
          }
        });
        RF.toast("Capture settings saved.", "ok");
      } catch (err) { RF.toast(err.message, "err"); }
    };
  };

  RF.views.packages = async function (root, q) {
    const qs = q ? "?q=" + encodeURIComponent(q) : "";
    const [pkgs, folders] = await Promise.all([
      RF.api("/api/v1/packages" + qs),
      RF.api("/api/v1/packages/folders" + qs)
    ]);
    root.innerHTML = `
      <div class="card mb-12">
        <form id="pk-search" class="form-row">
          <div class="field"><label>Search Folders &amp; Archives</label><input class="input" name="q" value="${E(q || "")}" placeholder="owner_repo_id…"></div>
          <button class="btn btn-primary btn-sm" type="submit">Filter</button>
        </form>
      </div>
      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">ZIP Packages (${(pkgs.files||[]).length})</h2></div>
          <div class="table-wrap"><table><thead><tr><th>Archive</th><th>Size</th><th>Actions</th></tr></thead><tbody>
            ${(pkgs.files||[]).map((f) => `<tr><td class="mono truncate">${E(f.filename)}</td><td class="mono">${RF.fmtBytes(f.size_bytes)}</td><td><div class="flex">
              <a class="btn btn-sm btn-primary" href="${E(f.download_url)}" download>Download</a>
              <button class="btn btn-sm" data-verify="${E(f.filename)}" type="button">Verify</button>
            </div></td></tr>`).join("") || `<tr><td colspan="3" class="empty">No ZIP archives built yet.</td></tr>`}
          </tbody></table></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Repository Folders (${(folders.items||[]).length})</h2></div>
          <div class="table-wrap"><table><thead><tr><th>Folder</th><th>Date</th><th>Slices</th><th>Size</th><th>Actions</th></tr></thead><tbody>
            ${(folders.items||[]).map((f) => `<tr><td class="mono truncate">${E(f.folder_name)}</td><td>${E(f.date_bucket)}</td><td class="mono">${f.screenshot_count}</td><td class="mono">${RF.fmtBytes(f.total_bytes)}</td><td><div class="flex">
              <button class="btn btn-sm" data-inspect="${E(f.folder_name)}" type="button">Files</button>
              <button class="btn btn-sm" data-rebuild="${E(f.folder_name)}" type="button">Rebuild ZIP</button>
            </div></td></tr>`).join("") || `<tr><td colspan="5" class="empty">No repository folders stored yet.</td></tr>`}
          </tbody></table></div>
        </div>
      </div>`;

    document.getElementById("pk-search").onsubmit = (e) => { e.preventDefault(); RF.views.packages(root, new FormData(e.target).get("q")); };
    root.querySelectorAll("[data-verify]").forEach((b) => {
      b.onclick = async () => {
        try {
          const r = await RF.api(`/api/v1/packages/verify/${encodeURIComponent(b.dataset.verify)}`, { method: "POST" });
          RF.toast(r.valid ? `Valid (${r.file_count} files, SHA-256 ${String(r.sha256||"").slice(0,12)}…)` : `Invalid: ${r.error || "corrupt"}`, r.valid ? "ok" : "err");
        } catch (e) { RF.toast(e.message, "err"); }
      };
    });
    root.querySelectorAll("[data-rebuild]").forEach((b) => {
      b.onclick = async () => {
        try {
          await RF.api(`/api/v1/packages/rebuild/${encodeURIComponent(b.dataset.rebuild)}`, { method: "POST" });
          RF.toast("Package rebuilt and verified.", "ok");
          RF.views.packages(root, q);
        } catch (e) { RF.toast(e.message, "err"); }
      };
    });
    root.querySelectorAll("[data-inspect]").forEach((b) => {
      b.onclick = async () => {
        try {
          const d = await RF.api(`/api/v1/packages/folders/${encodeURIComponent(b.dataset.inspect)}?include_checksums=true`);
          RF.modal(`Folder: ${d.folder_name}`, `<div class="table-wrap"><table><thead><tr><th>File</th><th>Size</th><th>SHA-256</th><th></th></tr></thead><tbody>
            ${(d.files||[]).map((f) => `<tr><td class="mono">${E(f.name)}</td><td>${RF.fmtBytes(f.size_bytes)}</td><td class="mono" style="font-size:10.5px;">${E(String(f.sha256||"").slice(0,16))}…</td><td><a class="btn btn-sm" href="${E(f.download_url)}" download>Get</a></td></tr>`).join("")}
          </tbody></table></div>`);
        } catch (e) { RF.toast(e.message, "err"); }
      };
    });
  };
})(window.RF);
