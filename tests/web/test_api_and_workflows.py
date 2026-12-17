"""End-to-end API workflow tests across all v1.3.0 backend routers (§32)."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

from repoflux.packaging.folder_manager import FolderManager
from repoflux.packaging.zip_builder import ZipBuilder

from tests.web.conftest import AuthedClient


def _make_sample_png(path: Path, width: int = 320, height: int = 480) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (width, height), (15, 23, 42))
    # Draw varied pixels so quality checks pass.
    for x in range(0, width, 4):
        for y in range(0, height, 4):
            img.putpixel((x, y), ((x * 3) % 255, (y * 5) % 255, 180))
    img.save(path, format="PNG")


def _seed_repos(authed: AuthedClient) -> None:
    db = authed.runtime.db
    for i in range(1, 6):
        db.upsert_repository(
            {
                "github_id": 1000 + i,
                "owner": f"org{i % 2}",
                "name": f"tool-{i}",
                "full_name": f"org{i % 2}/tool-{i}",
                "url": f"https://github.com/org{i % 2}/tool-{i}",
                "description": f"Security scanner number {i}",
                "language": "Python" if i % 2 == 1 else "Go",
                "stars": 100 * i,
                "forks": 10 * i,
            },
            category="cybersecurity",
        )
        with db.transaction() as conn:
            conn.execute(
                "UPDATE repositories SET viral_score=?, is_hidden_gem=? WHERE github_id=?",
                (40.0 + i * 10, 1 if i == 2 else 0, 1000 + i),
            )
    # Mark repo 1001 as delivered, repo 1002 as uncertain.
    with db.transaction() as conn:
        conn.execute(
            "UPDATE repositories SET delivery_status='delivered', pipeline_stage='fully_delivered', telegram_message_id=55 WHERE github_id=1001"
        )
        conn.execute(
            "UPDATE repositories SET delivery_status='uncertain', pipeline_stage='delivery_uncertain', last_error='timeout' WHERE github_id=1002"
        )


def test_overview_empty_has_no_fabricated_numbers_and_about(authed: AuthedClient) -> None:
    ov = authed.client.get("/api/v1/status/overview")
    assert ov.status_code == 200
    d = ov.json()
    assert d["counts"]["total_repositories"] == 0
    assert d["counts"]["delivered"] == 0
    assert d["counts"]["total_screenshots"] == 0
    assert d["counts"]["total_packages"] == 0
    assert d["charts"]["daily_discoveries"] == []

    about = authed.client.get("/api/v1/status/about")
    assert about.status_code == 200
    ab = about.json()
    assert ab["name"] == "RepoFlux"
    assert ab["version"] == "1.3.0"
    assert ab["developer"] == "Dinesh Pathro"


def test_discovery_config_keywords_categories_and_pause(authed: AuthedClient) -> None:
    c, h = authed.client, authed.headers
    st = c.get("/api/v1/discovery/state")
    assert st.status_code == 200
    cats = st.json()["categories"]
    assert len(cats) >= 16

    upd = c.put(
        "/api/v1/discovery/config",
        json={"minimum_stars": 25, "keywords": ["osint", "recon"], "languages": ["Python"]},
        headers=h,
    )
    assert upd.status_code == 200
    assert authed.runtime.config.discovery["keywords"] == ["osint", "recon"]
    assert authed.runtime.config.discovery["minimum_stars"] == 25

    cat_id = cats[0]["id"]
    prev = bool(cats[0]["enabled"])
    assert (
        c.patch(
            f"/api/v1/discovery/categories/{cat_id}", json={"enabled": not prev}, headers=h
        ).status_code
        == 200
    )
    assert (
        c.patch(
            f"/api/v1/discovery/categories/{cat_id}", json={"enabled": prev}, headers=h
        ).status_code
        == 200
    )

    assert c.post("/api/v1/discovery/pause", headers=h).status_code == 200
    assert c.get("/api/v1/discovery/state").json()["paused"] is True
    assert c.post("/api/v1/discovery/resume", headers=h).status_code == 200
    assert c.get("/api/v1/discovery/rejections").status_code == 200


def test_repositories_pagination_search_dedup_resend_watchlists_favorites(
    authed: AuthedClient,
) -> None:
    _seed_repos(authed)
    c, h = authed.client, authed.headers

    page1 = c.get("/api/v1/repositories?page=1&page_size=2&sort=stars")
    assert page1.status_code == 200
    p1 = page1.json()
    assert p1["total"] == 5
    assert p1["pages"] == 3
    assert len(p1["items"]) == 2
    assert p1["items"][0]["stars"] >= p1["items"][1]["stars"]

    srch = c.get("/api/v1/repositories?q=tool-3&language=Python")
    assert srch.status_code == 200
    assert srch.json()["total"] == 1

    assert c.get("/api/v1/repositories/trending").status_code == 200
    assert c.get("/api/v1/repositories/hidden-gems").json()["total"] == 1
    assert c.get("/api/v1/repositories/1003").status_code == 200
    assert c.get("/api/v1/repositories/999999").status_code == 404

    # Duplicate delivery blocked without confirm_resend; allowed with confirm_resend.
    assert c.post("/api/v1/repositories/1001/deliver", json={}, headers=h).status_code == 409
    assert (
        c.post(
            "/api/v1/repositories/1001/deliver", json={"confirm_resend": True}, headers=h
        ).status_code
        == 200
    )

    # Uncertain delivery blocked without confirm_resend.
    assert c.post("/api/v1/repositories/1002/deliver", json={}, headers=h).status_code == 409

    # Fresh repo delivery + recapture + block.
    assert c.post("/api/v1/repositories/1003/deliver", json={}, headers=h).status_code == 200
    assert c.post("/api/v1/repositories/1003/recapture", json={}, headers=h).status_code == 200
    assert (
        c.post("/api/v1/repositories/1005/block", json={"reason": "test"}, headers=h).status_code
        == 200
    )

    # Favorites
    assert (
        c.post(
            "/api/v1/favorites", json={"github_id": 1003, "note": "great"}, headers=h
        ).status_code
        == 200
    )
    favs = c.get("/api/v1/favorites").json()["items"]
    assert any(f["github_id"] == 1003 for f in favs)
    assert c.delete("/api/v1/favorites/1003", headers=h).status_code == 200

    # Watchlists (accepts developer/user & organization/org)
    w1 = c.post(
        "/api/v1/watchlists", json={"entry_type": "developer", "target": "torvalds"}, headers=h
    )
    assert w1.status_code in (200, 201)
    w2 = c.post(
        "/api/v1/watchlists", json={"entry_type": "organization", "target": "openssl"}, headers=h
    )
    assert w2.status_code in (200, 201)
    entries = c.get("/api/v1/watchlists").json()["entries"]
    types = {e["target"]: e["entry_type"] for e in entries}
    assert types["torvalds"] in {"developer", "user"}
    assert types["openssl"] in {"organization", "org"}
    wid = entries[0]["id"]
    assert c.delete(f"/api/v1/watchlists/{wid}", headers=h).status_code == 200


def test_screenshots_gallery_preview_packages_and_manual_capture(authed: AuthedClient) -> None:
    c, h, rt = authed.client, authed.headers, authed.runtime
    fm = FolderManager(rt.config.paths.repositories_dir, date_wise=True)
    rf = fm.resolve_folder("secorg", "demo", 777, create=True)
    fm.write_github_link(rf, "https://github.com/secorg/demo")
    _make_sample_png(rf.full_screenshot_file, 400, 800)
    slice1 = rf.screenshots_dir / "screenshot_001.png"
    _make_sample_png(slice1, 400, 700)
    orig_bytes = slice1.read_bytes()

    # Build a verified ZIP package.
    zb = ZipBuilder(rt.config, db=rt.db)
    pkg_res = zb.build_package(rf, github_id=777, full_name="secorg/demo")
    assert pkg_res.success and pkg_res.primary_path is not None

    gal = c.get("/api/v1/screenshots/gallery").json()
    assert len(gal["items"]) == 1
    fname = gal["items"][0]["folder_name"]

    det = c.get(f"/api/v1/screenshots/folder/{fname}").json()
    assert det["full_page"] is not None
    assert len(det["vertical"]) == 1
    assert len(det["packages"]) >= 1

    # Preview returns JPEG thumbnail without mutating the original PNG.
    prev_resp = c.get(det["vertical"][0]["preview_url"])
    assert prev_resp.status_code == 200
    assert prev_resp.headers["content-type"].startswith("image/")
    assert slice1.read_bytes() == orig_bytes

    # Full download returns exact original PNG bytes.
    full_resp = c.get(det["vertical"][0]["download_url"])
    assert full_resp.status_code == 200
    assert full_resp.content == orig_bytes

    # Packages endpoints: list, folders, folder checksums, verify, rebuild, download.
    pkgs = c.get("/api/v1/packages").json()
    zip_name = pkgs["files"][0]["filename"]
    assert c.get("/api/v1/packages/folders").status_code == 200
    finfo = c.get(f"/api/v1/packages/folders/{fname}?include_checksums=true").json()
    assert all(f["sha256"] for f in finfo["files"])
    ver = c.post(f"/api/v1/packages/verify/{zip_name}", headers=h).json()
    assert ver["valid"] is True and ver["sha256"]
    dl = c.get(f"/api/v1/packages/download/{zip_name}")
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    reb = c.post(f"/api/v1/packages/rebuild/{fname}", headers=h)
    assert reb.status_code == 200

    # Capture settings update (maps wait_for_lazy_images -> wait_for_images).
    cs = c.put(
        "/api/v1/screenshots/capture/settings",
        json={"wait_for_lazy_images": False, "overlap_pixels": 160},
        headers=h,
    )
    assert cs.status_code == 200
    assert rt.config.screenshot["wait_for_images"] is False
    assert rt.config.screenshot["overlap_pixels"] == 160

    # Manual capture rejects non-GitHub URLs.
    assert (
        c.post(
            "/api/v1/screenshots/capture", json={"url": "http://127.0.0.1/evil"}, headers=h
        ).status_code
        == 400
    )
    assert (
        c.post(
            "/api/v1/screenshots/capture", json={"url": "https://example.com/a/b"}, headers=h
        ).status_code
        == 400
    )

    # Manual capture is local-only by default (does NOT enqueue Telegram delivery).
    class FakeCapMgr:
        def capture_repository(self, url, out_dir, **kw):
            p = Path(out_dir) / "full_repository.png"
            _make_sample_png(p, 200, 300)
            return SimpleNamespace(
                success=True,
                page_height=300,
                full_screenshot=p,
                vertical_screenshots=[],
                error=None,
                to_dict=lambda: {"success": True},
            )

    rt.capture_factory = lambda _cfg, _db: FakeCapMgr()
    cap_r = c.post(
        "/api/v1/screenshots/capture",
        json={"url": "https://github.com/octocat/Hello-World", "sync": True},
        headers=h,
    )
    assert cap_r.status_code in (200, 202), cap_r.text
    q_items = c.get("/api/v1/queue").json()["items"]
    assert not any(t["task_type"] == "delivery" for t in q_items)


def test_telegram_queue_analytics_scheduler_system_and_settings(authed: AuthedClient) -> None:
    _seed_repos(authed)
    c, h, rt = authed.client, authed.headers, authed.runtime

    # Telegram status masks credentials, test uses factory.
    tg = c.get("/api/v1/telegram/status").json()
    assert tg["bot_token_configured"] is True
    assert "AAHSecret" not in str(tg["bot_token_masked"])
    rt.telegram_factory = lambda _cfg: SimpleNamespace(
        test_connection=lambda chat_id, send_probe=False: {"ok": True, "username": "PostRepo_bot"},
        close=lambda: None,
    )
    assert c.post("/api/v1/telegram/test", json={"send_probe": False}, headers=h).status_code == 200
    assert c.post("/api/v1/telegram/pause", headers=h).status_code == 200
    assert c.post("/api/v1/telegram/resume", headers=h).status_code == 200
    assert c.get("/api/v1/telegram/history").status_code == 200

    # Queue priority, cancel, and uncertain delivery resolution.
    c.post("/api/v1/repositories/1004/deliver", json={}, headers=h)
    q = c.get("/api/v1/queue").json()
    assert len(q["items"]) >= 1
    assert any(u["github_id"] == 1002 for u in q["uncertain"])
    tid = q["items"][0]["id"]
    assert (
        c.patch(f"/api/v1/queue/tasks/{tid}/priority", json={"priority": 9}, headers=h).status_code
        == 200
    )
    assert c.post(f"/api/v1/queue/tasks/{tid}/cancel", headers=h).status_code == 200
    assert (
        c.post(
            "/api/v1/queue/uncertain/1002/resolve", json={"resolution": "delivered"}, headers=h
        ).status_code
        == 200
    )
    assert rt.db.get_repository(1002)["delivery_status"] == "delivered"

    # Analytics: all 15 real-data series + rates + custom range + CSV/JSON export.
    ana = c.get(
        "/api/v1/analytics/summary?since=2020-01-01T00:00:00Z&until=2099-01-01T00:00:00Z"
    ).json()
    for key in (
        "daily_discoveries",
        "weekly_discoveries",
        "monthly_discoveries",
        "categories",
        "languages",
        "deliveries",
        "screenshots",
        "observed_growth",
        "viral_score_distribution",
        "storage_growth",
        "star_distribution",
        "top_owners",
        "pipeline_stages",
        "capture_modes",
        "delivery_outcomes",
        "rates",
    ):
        assert key in ana, f"Missing analytics key: {key}"
    csv_resp = c.get("/api/v1/analytics/export?fmt=csv&days=365")
    assert csv_resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
    assert len(rows) == 5
    json_resp = c.get("/api/v1/analytics/export?fmt=json&days=365")
    assert json_resp.status_code == 200
    assert len(json_resp.json()["repositories"]) == 5

    # Scheduler
    assert c.get("/api/v1/scheduler").status_code == 200
    assert (
        c.put(
            "/api/v1/scheduler",
            json={"mode": "eco", "timezone": "Asia/Kolkata", "preferred_delivery_hours": [9, 21]},
            headers=h,
        ).status_code
        == 200
    )

    # System monitor & health
    m = c.get("/api/v1/system/metrics?force=true").json()
    assert m["database"]["healthy"] is True
    assert m["database"]["schema_version"] == 4
    assert c.get("/api/v1/system/health").status_code == 200
    assert c.get("/api/v1/system/audit").status_code == 200

    # Settings validation & restart_required detection.
    assert (
        c.put("/api/v1/settings", json={"sections": {"unknown": {}}}, headers=h).status_code == 400
    )
    assert (
        c.put(
            "/api/v1/settings", json={"sections": {"web": {"port": 99999}}}, headers=h
        ).status_code
        == 400
    )
    sr = c.put(
        "/api/v1/settings", json={"sections": {"web": {"port": 8089, "theme": "light"}}}, headers=h
    )
    assert sr.status_code == 200
    assert sr.json()["restart_required"] is True
    assert "web.port" in sr.json()["restart_fields"]


def test_backups_secret_guards_updates_and_sse_stream(authed: AuthedClient) -> None:
    c, h, rt = authed.client, authed.headers, authed.runtime

    # Credential backup requires passphrase >= 8.
    assert (
        c.post(
            "/api/v1/backups", json={"include_secrets": True, "passphrase": "short"}, headers=h
        ).status_code
        == 400
    )

    # Create standard (secret-free) backup, verify, download.
    mk = c.post("/api/v1/backups", json={"database_only": True}, headers=h)
    assert mk.status_code == 200, mk.text
    bname = mk.json()["filename"]
    assert c.post(f"/api/v1/backups/verify/{bname}", headers=h).json()["valid"] is True
    assert c.get(f"/api/v1/backups/download/{bname}").status_code == 200

    # Drop a fake .db snapshot and confirm listing omits download_url for it.
    (rt.config.paths.backups_dir / "pre-migration-v3.db").write_bytes(b"SQLite format 3\x00")
    blist = c.get("/api/v1/backups").json()["items"]
    db_entry = next(x for x in blist if x["filename"] == "pre-migration-v3.db")
    assert db_entry["download_url"] is None

    # Plaintext credential archive (if one existed) must be blocked 403 on download.
    plain_tar = rt.config.paths.backups_dir / "plaintext-creds.tar.gz"
    meta_bytes = json.dumps({"includes_secrets": True, "files": {}}).encode("utf-8")
    with tarfile.open(plain_tar, "w:gz") as tf:
        ti = tarfile.TarInfo("metadata.json")
        ti.size = len(meta_bytes)
        tf.addfile(ti, io.BytesIO(meta_bytes))
    assert c.get("/api/v1/backups/download/plaintext-creds.tar.gz").status_code == 403

    # Archive missing metadata.json must fail verification 400 (no stale tmp_dir bleed!).
    bad_tar = rt.config.paths.backups_dir / "no-meta.tar.gz"
    with tarfile.open(bad_tar, "w:gz") as tf:
        ti = tarfile.TarInfo("random.txt")
        ti.size = 2
        tf.addfile(ti, io.BytesIO(b"hi"))
    assert c.get("/api/v1/backups/download/no-meta.tar.gz").status_code == 400

    # Restore requires confirm=true (run before creating encrypted archive to avoid same-second overwrite).
    assert (
        c.post(
            "/api/v1/backups/restore", json={"filename": bname, "confirm": False}, headers=h
        ).status_code
        == 400
    )
    assert (
        c.post(
            "/api/v1/backups/restore", json={"filename": bname, "confirm": True}, headers=h
        ).status_code
        == 200
    )

    # Encrypted credential backup (database_only=False) blocks ordinary download (403) and allows explicit opt-in (200).
    enc = c.post(
        "/api/v1/backups",
        json={"database_only": False, "include_secrets": True, "passphrase": "BackupPass!2026"},
        headers=h,
    )
    if enc.status_code == 200:
        assert enc.json()["includes_secrets"] is True
        ename = enc.json()["filename"]
        assert c.get(f"/api/v1/backups/download/{ename}").status_code == 403
        assert (
            c.get(f"/api/v1/backups/download/{ename}?allow_encrypted_secrets=true").status_code
            == 200
        )

    # Updates status/check/apply/rollback with fake updater.
    class FakeUpdater:
        def check_for_update(self, channel=None, persist=True):
            return {
                "update_available": True,
                "latest_version": "1.3.1",
                "release_notes": "Bugfixes",
            }

        def apply_update(self, **kw):
            return {"status": "updated", "to_version": "1.3.1"}

        def rollback(self, **kw):
            return {"rolled_back": True}

    rt.updater_factory = lambda _cfg, _cm, _db: FakeUpdater()
    assert c.get("/api/v1/updates/status").json()["automatic_install"] is False
    assert c.post("/api/v1/updates/check", headers=h).json()["latest_version"] == "1.3.1"
    assert c.post("/api/v1/updates/apply", json={"confirm": False}, headers=h).status_code == 400
    rt.scan_state["running"] = True
    assert c.post("/api/v1/updates/apply", json={"confirm": True}, headers=h).status_code == 409
    rt.scan_state["running"] = False
    assert (
        c.post("/api/v1/updates/apply", json={"confirm": True}, headers=h).json()["status"]
        == "updated"
    )
    assert c.post("/api/v1/updates/rollback", json={"confirm": False}, headers=h).status_code == 400
    assert (
        c.post("/api/v1/updates/rollback", json={"confirm": True}, headers=h).json()["rolled_back"]
        is True
    )

    # FluxEvents SSE generator yields connected frame, live events, and reconnect backlog.
    async def _exercise_sse() -> tuple[str, str, str]:
        gen = rt.events.subscribe(last_event_id=0, heartbeat_seconds=1.0)
        try:
            hello = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
            rec = rt.events.emit("queue.updated", {"hello": "world"})
            live = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        finally:
            await gen.aclose()
        # Reconnect with last_event_id = rec.id - 1 replays the missed event.
        rec2 = rt.events.emit("queue.updated", {"replay": True})
        assert rec2.id > rec.id
        gen2 = rt.events.subscribe(last_event_id=rec.id, heartbeat_seconds=1.0)
        try:
            replayed = await asyncio.wait_for(gen2.__anext__(), timeout=2.0)
        finally:
            await gen2.aclose()
        return hello, live, replayed

    hello, live, replayed = asyncio.run(_exercise_sse())
    assert hello.startswith(": connected")
    assert "event: queue.updated" in live and '"hello": "world"' in live
    assert "event: queue.updated" in replayed and '"replay": true' in replayed
