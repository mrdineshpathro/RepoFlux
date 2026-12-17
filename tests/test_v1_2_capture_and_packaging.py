"""Comprehensive v1.2.0 tests for FluxCapture V3, FluxSlice, FluxQuality, FluxPack, and security."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from repoflux.capture._png import (
    compute_dhash_from_file,
    decode_png_rgb,
    dhash_similarity,
    encode_png_rgb_atomic,
    has_pillow,
    read_png_dimensions,
    theme_padding_color,
)
from repoflux.capture.auto_scroll import auto_scroll_page
from repoflux.capture.browser import PageInspection, PageMetrics, diagnose_browser
from repoflux.capture.capture_manager import CaptureManager, validate_rendered_page
from repoflux.capture.capture_resume import CaptureResumeManager
from repoflux.capture.full_page import capture_full_page
from repoflux.capture.image_validator import ImageQualityValidator
from repoflux.capture.stitch import TileSpec, compute_overlap_trims, stitch_vertical_tiles
from repoflux.capture.vertical_split import (
    estimate_slice_count,
    slice_image_to_vertical,
    slice_tiles_to_vertical,
)
from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.packaging.archive_splitter import split_directory_into_zips
from repoflux.packaging.archive_validator import (
    is_excluded_archive_path,
    safe_extract_zip,
    verify_zip_archive,
)
from repoflux.packaging.folder_manager import FolderManager
from repoflux.packaging.zip_builder import ZipBuilder
from repoflux.security import (
    SecurityError,
    is_private_or_local_host,
    validate_capture_url,
    validate_github_public_page_url,
    validate_redirect_target,
)


def _make_varied_png_bytes(width: int, height: int, *, seed: int = 0) -> bytes:
    """Create a deterministic high-variance valid PNG (passes blank/uniform checks)."""
    try:
        from PIL import Image, ImageDraw

        im = Image.new("RGB", (width, height), (18 + (seed * 7) % 30, 22, 30))
        draw = ImageDraw.Draw(im)
        for y in range(0, height, max(8, height // 40)):
            band = (y // max(8, height // 40)) + seed
            color = (
                40 + (band * 53) % 200,
                50 + (band * 97) % 190,
                60 + (band * 131) % 180,
            )
            draw.rectangle([10, y, max(12, width - 10), min(height - 1, y + 6)], fill=color)
            x0 = (band * 73) % max(1, width - 40)
            draw.line(
                [(x0, y), (min(width - 1, x0 + 120), min(height - 1, y + 18))],
                fill=(240, 240, 220),
                width=2,
            )
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()
    except ImportError:
        buf = bytearray(width * height * 3)
        for y in range(height):
            for x in range(width):
                i = (y * width + x) * 3
                buf[i] = (x * 13 + y * 7 + seed * 41) % 256
                buf[i + 1] = (x * 5 + y * 19 + seed * 29) % 256
                buf[i + 2] = (x * 17 + y * 3 + seed * 67) % 256
        tmp = Path("/tmp/_rf_test_tmp.png")
        encode_png_rgb_atomic(tmp, width, height, buf)
        data = tmp.read_bytes()
        tmp.unlink(missing_ok=True)
        return data


def _write_varied_png(path: Path, width: int, height: int, *, seed: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_make_varied_png_bytes(width, height, seed=seed))
    return path


def _write_solid_png(path: Path, width: int, height: int, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    encode_png_rgb_atomic(path, width, height, bytes(color) * (width * height))
    return path


def test_png_codec_stdlib_fallback_and_dhash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "pattern.png"
    w, h = 64, 48
    raw = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            i = (y * w + x) * 3
            raw[i : i + 3] = bytes(((x * 4) % 256, (y * 5) % 256, ((x + y) * 3) % 256))
    encode_png_rgb_atomic(p, w, h, raw)
    assert read_png_dimensions(p) == (w, h)

    # Force pure-Python stdlib decode path.
    import repoflux.capture._png as png_mod

    monkeypatch.setattr(png_mod, "_pil_image_mod", lambda: None)
    decoded = decode_png_rgb(p)
    assert (decoded.width, decoded.height) == (w, h)
    assert bytes(decoded.data) == bytes(raw)
    dh = compute_dhash_from_file(p)
    assert dh is not None and dhash_similarity(dh, dh) == 1.0
    assert theme_padding_color("dark") != theme_padding_color("light")
    assert isinstance(has_pillow(), bool)


def test_security_ssrf_private_hosts_and_url_validation() -> None:
    for bad_host in (
        "127.0.0.1",
        "localhost",
        "10.0.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "::1",
        "foo.local",
    ):
        assert is_private_or_local_host(bad_host) is True
    assert is_private_or_local_host("github.com") is False

    assert (
        validate_github_public_page_url("https://github.com/owner/repo")
        == "https://github.com/owner/repo"
    )
    assert validate_github_public_page_url("https://github.com/owner/repo/releases").endswith(
        "/releases"
    )
    with pytest.raises(SecurityError):
        validate_github_public_page_url("https://github.com/owner/repo/settings")
    with pytest.raises(SecurityError):
        validate_capture_url("http://127.0.0.1:8080/repo")
    local_url, local_owner, local_repo = validate_capture_url(
        "http://127.0.0.1:8080/alice/repo", allow_local_test_urls=True
    )
    assert local_url.startswith("http://127.0.0.1") and (local_owner, local_repo) == (
        "alice",
        "repo",
    )
    with pytest.raises(SecurityError):
        validate_redirect_target("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(SecurityError):
        validate_redirect_target("https://evil.example.com/phish")
    assert (
        validate_redirect_target("https://github.com/owner/new-repo")
        == "https://github.com/owner/new-repo"
    )


class _FakeSession:
    """In-memory deterministic browser session simulating scroll, lazy images, and PNG tiles."""

    def __init__(
        self,
        *,
        css_w: int = 200,
        css_h: int = 300,
        dsf: int = 1,
        heights: list[int] | None = None,
        infinite_growth: bool = False,
        fail_native: bool = False,
        http_status: int | None = 200,
        title: str = "GitHub - alice/tool",
        body_text: str = "alice/tool README repository description installation usage",
        fail_after_captures: int | None = None,
        href: str = "https://github.com/alice/tool",
    ) -> None:
        self.css_width = css_w
        self.css_height = css_h
        self.device_scale_factor = dsf
        self.theme = "dark"
        self.backend_label = "fake-cdp"
        self.sleep = lambda _s: None
        self._heights = list(heights or [900])
        self._h_idx = 0
        self._infinite = infinite_growth
        self._fail_native = fail_native
        self._http_status = http_status
        self._title = title
        self._body = body_text
        self._href = href
        self._fail_after = fail_after_captures
        self._capture_calls = 0
        self.scroll_y = 0
        self.scroll_history: list[int] = []
        self.sticky_hidden_events: list[bool] = []
        self._img_loaded = 0

    def _cur_h(self) -> int:
        if self._infinite:
            return self._heights[0] + len(self.scroll_history) * 500
        return self._heights[min(self._h_idx, len(self._heights) - 1)]

    def navigate(self, url: str, **_kw: Any) -> int | None:
        self._href = url
        self.scroll_y = 0
        return self._http_status

    def get_metrics(self) -> PageMetrics:
        return PageMetrics(
            scroll_width=self.css_width,
            scroll_height=self._cur_h(),
            viewport_width=self.css_width,
            viewport_height=self.css_height,
            scroll_x=0,
            scroll_y=self.scroll_y,
            device_scale_factor=float(self.device_scale_factor),
        )

    def scroll_to(self, y_css: int) -> int:
        max_y = max(0, self._cur_h() - self.css_height)
        self.scroll_y = max(0, min(int(y_css), max_y))
        self.scroll_history.append(self.scroll_y)
        if self._h_idx + 1 < len(self._heights):
            self._h_idx += 1
        return self.scroll_y

    def trigger_and_check_images(self) -> tuple[int, int, int]:
        self._img_loaded = min(3, self._img_loaded + 1)
        return 3, self._img_loaded, 0

    def set_sticky_elements_hidden(self, hidden: bool) -> None:
        self.sticky_hidden_events.append(hidden)

    def inspect_page(self, *, http_status: int | None = None) -> PageInspection:
        return PageInspection(
            href=self._href,
            title=self._title,
            ready_state="complete",
            http_status=http_status if http_status is not None else self._http_status,
            has_readme=True,
            has_header=True,
            has_star_count=True,
            has_files=True,
            body_text=self._body,
            headings=("alice/tool", "Installation", "Usage"),
            scroll_height=self._cur_h(),
            total_images=3,
            loaded_images=3,
            broken_images=0,
        )

    def capture_png(
        self,
        *,
        clip: dict[str, float] | None = None,
        capture_beyond_viewport: bool = False,
        **_kw: Any,
    ) -> bytes:
        from repoflux.screenshot import ScreenshotError

        self._capture_calls += 1
        if capture_beyond_viewport and self._fail_native:
            raise ScreenshotError("Texture too large")
        if self._fail_after is not None and self._capture_calls > self._fail_after:
            raise ScreenshotError("Simulated Termux browser crash mid-capture")
        w = int((clip or {}).get("width", self.css_width)) * self.device_scale_factor
        h = int((clip or {}).get("height", self.css_height)) * self.device_scale_factor
        seed = (self.scroll_y // 10) + (1 if capture_beyond_viewport else self._capture_calls * 3)
        return _make_varied_png_bytes(w, h, seed=seed)

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def test_auto_scroll_dynamic_growth_lazy_images_and_endless_guard() -> None:
    sess = _FakeSession(css_w=200, css_h=300, heights=[600, 900, 1200, 1200])
    rep = auto_scroll_page(
        sess, url="https://github.com/alice/tool", scroll_delay_ms=0, stabilize_wait_ms=0
    )
    assert rep.reached_bottom is True
    assert rep.incomplete is False
    assert rep.height_changes == 2
    assert rep.final_height_px == 1200
    assert rep.loaded_images == 3
    assert sess.scroll_y == 0  # returned to top

    # Endless-scroll / max_page_height guard must NOT silently truncate.
    inf = _FakeSession(css_w=200, css_h=300, heights=[1000], infinite_growth=True)
    rep_inf = auto_scroll_page(
        inf,
        url="https://github.com/alice/infinite",
        scroll_delay_ms=0,
        stabilize_wait_ms=0,
        max_page_height_px=2500,
    )
    assert rep_inf.incomplete is True
    assert rep_inf.reached_bottom is False
    assert "max_page_height" in (rep_inf.incomplete_reason or "")


def test_fluxslice_overlap_padding_smart_boundary_and_stream_tiles(tmp_path: Path) -> None:
    assert estimate_slice_count(1920, 1920, 120) == 1
    assert estimate_slice_count(3720, 1920, 120) == 2

    src = _write_varied_png(tmp_path / "full.png", 200, 750, seed=5)
    out = tmp_path / "slices"
    res = slice_image_to_vertical(
        src,
        out,
        target_width=200,
        target_height=300,
        overlap_pixels=40,
        smart_boundary_adjustment=True,
        theme="dark",
    )
    assert res.success is True
    assert len(res.slices) == 3
    for i, sl in enumerate(res.slices, start=1):
        assert sl.path.name == f"screenshot_{i:03d}.png"
        assert read_png_dimensions(sl.path) == (200, 300)
    # Final slice must be bottom-padded (not stretched).
    assert res.slices[-1].padded_bottom_px > 0
    # Coverage invariant: no skipped vertical rows.
    for a, b in zip(res.slices, res.slices[1:], strict=False):
        assert b.y_offset <= a.y_offset + a.source_height

    # Stream-slicing directly from tiles without stitching.
    t1 = _write_varied_png(tmp_path / "t1.png", 200, 300, seed=1)
    t2 = _write_varied_png(tmp_path / "t2.png", 200, 300, seed=2)
    tiles = [TileSpec(t1, 0, 300, trim_top=0), TileSpec(t2, 250, 300, trim_top=50)]
    st_res = slice_tiles_to_vertical(
        tiles, tmp_path / "tile_slices", target_width=200, target_height=300, overlap_pixels=30
    )
    assert st_res.success is True
    assert len(st_res.slices) == 2

    # Max screenshots cap marks incomplete explicitly instead of silently truncating.
    capped = slice_image_to_vertical(
        src,
        tmp_path / "capped",
        target_width=200,
        target_height=300,
        overlap_pixels=0,
        max_screenshots=1,
    )
    assert capped.success is False
    assert capped.incomplete is True


def test_stitch_vertical_tiles_and_memory_cap_degradation(tmp_path: Path) -> None:
    t1 = _write_varied_png(tmp_path / "t1.png", 120, 200, seed=1)
    t2 = _write_varied_png(tmp_path / "t2.png", 120, 200, seed=2)
    assert compute_overlap_trims([0, 150], [200, 200]) == [0, 50]
    tiles = [TileSpec(t1, 0, 200, 0), TileSpec(t2, 150, 200, 50)]
    out = tmp_path / "stitched.png"
    res = stitch_vertical_tiles(tiles, out, max_height=5000, max_pixels=1_000_000)
    assert res.success is True
    assert (res.width, res.height) == (120, 350)

    # Exceeding max_pixels preserves tiles and returns clear reason.
    too_big = stitch_vertical_tiles(tiles, tmp_path / "big.png", max_pixels=1000)
    assert too_big.success is False
    assert "max_pixels" in too_big.reason


def test_fluxquality_validator_blank_corrupt_duplicate_and_page_errors(tmp_path: Path) -> None:
    val = ImageQualityValidator(min_bytes=100)
    good1 = _write_varied_png(tmp_path / "screenshot_001.png", 200, 300, seed=10)
    good2 = _write_varied_png(tmp_path / "screenshot_002.png", 200, 300, seed=40)
    assert val.validate_image(good1, expected_width=200, expected_height=300).valid is True

    blank_black = _write_solid_png(tmp_path / "black.png", 200, 300, (0, 0, 0))
    blank_white = _write_solid_png(tmp_path / "white.png", 200, 300, (255, 255, 255))
    assert val.validate_image(blank_black, expected_width=200, expected_height=300).valid is False
    assert val.validate_image(blank_white, expected_width=200, expected_height=300).valid is False

    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"\x89PNG\r\n\x1a\n" + b"broken" * 50)
    assert val.validate_image(corrupt).valid is False

    # Sequence check catches exact consecutive duplicate & missing sequence count.
    dup = tmp_path / "screenshot_003.png"
    dup.write_bytes(good2.read_bytes())
    seq_dup = val.validate_sequence([good1, good2, dup], expected_width=200, expected_height=300)
    assert seq_dup.valid is False

    seq_ok = val.validate_sequence(
        [good1, good2], expected_width=200, expected_height=300, expected_count=2
    )
    assert seq_ok.valid is True
    seq_gap = val.validate_sequence(
        [good1, good2], expected_width=200, expected_height=300, expected_count=3
    )
    assert seq_gap.valid is False

    # Page DOM error detection (404, 429, login wall, CAPTCHA).
    ok_404, _, retry_404 = validate_rendered_page(
        PageInspection(
            "https://github.com/a/b",
            "Page not found",
            "complete",
            404,
            False,
            False,
            False,
            False,
            "not found",
        )
    )
    assert ok_404 is False and retry_404 is False
    ok_429, _, retry_429 = validate_rendered_page(
        PageInspection(
            "https://github.com/a/b",
            "Rate limit",
            "complete",
            429,
            False,
            False,
            False,
            False,
            "Whoa there!",
        )
    )
    assert ok_429 is False and retry_429 is True
    ok_cap, _, _ = validate_rendered_page(
        PageInspection(
            "http://127.0.0.1:9/a/b",
            "Check",
            "complete",
            200,
            False,
            False,
            False,
            False,
            "Verify you are human CAPTCHA",
        ),
        allow_local_test_urls=True,
    )
    assert ok_cap is False


def test_capture_resume_checkpoint_and_layout_change_invalidation(
    tmp_path: Path, db: Database
) -> None:
    ckpt_mgr = CaptureResumeManager(db, checkpoint_dir=tmp_path / "ckpts", min_tile_bytes=100)
    tiles_dir = tmp_path / "tiles"

    # First run crashes after 2 tiles (with native disabled to force tiled mode).
    sess1 = _FakeSession(
        css_w=160, css_h=200, heights=[600], fail_native=True, fail_after_captures=2
    )
    scroll1 = auto_scroll_page(
        sess1, url="https://github.com/alice/long", scroll_delay_ms=0, stabilize_wait_ms=0
    )
    with pytest.raises(Exception, match="Simulated Termux browser crash"):
        capture_full_page(
            sess1,
            scroll1,
            output_path=tmp_path / "full.png",
            tiles_dir=tiles_dir,
            github_id=777,
            url="https://github.com/alice/long",
            max_single_png_height=100,
            resume_manager=ckpt_mgr,
        )
    # 1 tile captured + 1 native fail = 2 calls -> tile_0001 saved.
    saved = ckpt_mgr.load_raw(777, "landing")
    assert saved is not None

    # Resume with identical fingerprint reuses saved tile(s) and completes.
    sess2 = _FakeSession(css_w=160, css_h=200, heights=[600], fail_native=True)
    scroll2 = auto_scroll_page(
        sess2, url="https://github.com/alice/long", scroll_delay_ms=0, stabilize_wait_ms=0
    )
    res2 = capture_full_page(
        sess2,
        scroll2,
        output_path=tmp_path / "full.png",
        tiles_dir=tiles_dir,
        github_id=777,
        url="https://github.com/alice/long",
        max_single_png_height=100,
        resume_manager=ckpt_mgr,
    )
    assert res2.success is True
    assert res2.resumed_tiles >= 1
    assert res2.full_path is not None and res2.full_path.is_file()

    # If page content/fingerprint changes, resume refuses to mix old tiles.
    t_path = _write_varied_png(tmp_path / "old_tile.png", 160, 200, seed=3)
    ckpt_mgr.save(
        github_id=778,
        page_kind="landing",
        url="https://github.com/alice/changed",
        content_fingerprint="old-fp",
        last_y_offset=0,
        last_segment_num=1,
        page_height=600,
        viewport_width=160,
        viewport_height=200,
        theme="dark",
        capture_mode="combined",
        tile_records=[
            {
                "seq": 1,
                "path": str(t_path),
                "y_offset": 0,
                "sha256": hashlib.sha256(t_path.read_bytes()).hexdigest(),
            }
        ],
    )
    rstate = ckpt_mgr.try_resume(
        github_id=778,
        page_kind="landing",
        url="https://github.com/alice/changed",
        content_fingerprint="new-fp",
        page_height=600,
        viewport_width=160,
        viewport_height=200,
        theme="dark",
        capture_mode="combined",
    )
    assert rstate.resumed is False
    assert "changed" in rstate.reason


def test_capture_manager_end_to_end_combined_and_browser_diagnostics(
    config: RepoFluxConfig, db: Database, tmp_path: Path
) -> None:
    config.screenshot["width"] = 200
    config.screenshot["height"] = 300
    config.screenshot["device_scale_factor"] = 1
    config.screenshot["overlap_pixels"] = 30
    config.screenshot["min_file_bytes"] = 100
    config.screenshot["scroll_delay_ms"] = 0
    config.screenshot["stabilize_wait_ms"] = 0

    class _FakeController:
        def open_session(self, **_kw: Any) -> _FakeSession:
            return _FakeSession(css_w=200, css_h=300, dsf=1, heights=[750])

        def close(self) -> None:
            return None

    stages: list[str] = []
    mgr = CaptureManager(config, db=db, controller=_FakeController(), sleep_fn=lambda _s: None)  # type: ignore[arg-type]
    repo_dir = tmp_path / "repo"
    res = mgr.capture_repository(
        "https://github.com/alice/tool",
        repo_dir,
        github_id=0,
        owner="alice",
        repo_name="tool",
        capture_mode="combined",
        on_stage=lambda st, _info: stages.append(st),
    )
    assert res.success is True
    assert res.full_screenshot_path is not None and res.full_screenshot_path.is_file()
    assert res.screenshot_count >= 2
    assert "auto_scrolling" in stages and "screenshot_validation" in stages

    diag = diagnose_browser(config, probe_remote=False)
    assert "capture_mode" in diag and "pillow_installed" in diag


def test_folder_manager_date_wise_and_legacy_flat_lookup(tmp_path: Path) -> None:
    fm = FolderManager(tmp_path / "repositories", date_wise=True)
    # Seed a legacy flat v1.1.0 folder.
    legacy = tmp_path / "repositories" / "oldorg_oldrepo_99"
    legacy.mkdir(parents=True)
    found_legacy = fm.find_existing_folder("oldorg", "oldrepo", 99)
    assert found_legacy is not None and found_legacy.date_str is None

    # Create new date-wise folder.
    rf = fm.resolve_folder("alice", "new-tool", 123, create=True)
    assert rf.date_str is not None and rf.folder_name == "alice_new-tool_123"
    fm.write_github_link(rf, "https://github.com/alice/new-tool")
    assert rf.github_link_file.read_text().strip() == "https://github.com/alice/new-tool"
    assert len(fm.list_folders()) == 2


def test_fluxpack_zip_isolation_exclusions_zipslip_and_splitting(
    config: RepoFluxConfig, tmp_path: Path
) -> None:
    fm = FolderManager(config.paths.repositories_dir, date_wise=True)
    rf = fm.resolve_folder("alice", "pack-demo", 501, create=True)
    fm.write_github_link(rf, "https://github.com/alice/pack-demo")
    _write_varied_png(rf.full_screenshot_file, 200, 300, seed=1)
    for i in range(1, 5):
        _write_varied_png(rf.screenshots_dir / f"screenshot_{i:03d}.png", 200, 300, seed=i + 10)
    # Plant sensitive/forbidden files inside repo folder — MUST be excluded!
    (rf.root / ".env").write_text("TELEGRAM_BOT_TOKEN=secret")
    (rf.root / "repoflux.db").write_bytes(b"SQLite")
    (rf.root / "debug.log").write_text("log")

    assert is_excluded_archive_path(".env") is True
    assert is_excluded_archive_path("config.yaml") is True
    assert (
        is_excluded_archive_path("screenshots/screenshot_001.png", strict_deliverables=True)
        is False
    )

    zb = ZipBuilder(config)
    pkg = zb.build_package(rf, github_id=0, full_name="alice/pack-demo")
    assert pkg.success is True and pkg.primary_path is not None
    assert len(pkg.parts) == 1
    chk = verify_zip_archive(
        pkg.primary_path, expected_top_folder=rf.folder_name, expected_sha256=pkg.sha256
    )
    assert chk.valid is True
    assert all(not m.endswith((".env", ".db", ".log")) for m in chk.members)
    assert pkg.checksum_file is not None and pkg.checksum_file.is_file()

    # Corrupt ZIP detection (truncated).
    corrupt_zip = tmp_path / "truncated.zip"
    corrupt_zip.write_bytes(pkg.primary_path.read_bytes()[:-50])
    assert verify_zip_archive(corrupt_zip).valid is False

    # ZipSlip & multi-repo mixing blocked.
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    assert verify_zip_archive(evil_zip).valid is False
    with pytest.raises(SecurityError):
        safe_extract_zip(evil_zip, tmp_path / "extract")

    mixed_zip = tmp_path / "mixed.zip"
    with zipfile.ZipFile(mixed_zip, "w") as zf:
        zf.writestr("repoA_1/github_link.txt", "https://github.com/a/a\n")
        zf.writestr("repoB_2/github_link.txt", "https://github.com/b/b\n")
    mixed_chk = verify_zip_archive(mixed_zip, require_single_top_folder=True)
    assert mixed_chk.valid is False

    # Oversized splitting into independently valid numbered parts.
    big_dir = tmp_path / "big_repo" / "alice_big_77"
    (big_dir / "screenshots").mkdir(parents=True)
    (big_dir / "github_link.txt").write_text("https://github.com/alice/big\n")
    for i in range(1, 7):
        (big_dir / "screenshots" / f"screenshot_{i:03d}.png").write_bytes(
            bytes([(i * 37 + j) % 256 for j in range(12_000)])
        )
    split_res = split_directory_into_zips(
        big_dir,
        tmp_path / "split_out",
        base_name="alice_big_77",
        top_folder="alice_big_77",
        max_archive_bytes=30_000,
        store_png_uncompressed=True,
    )
    assert split_res.success is True
    assert split_res.is_split is True
    assert len(split_res.parts) >= 3
    for idx, part in enumerate(split_res.parts, start=1):
        assert part.path.name == f"alice_big_77_part_{idx:03d}.zip"
        assert part.size_bytes <= 30_000
        assert verify_zip_archive(part.path, expected_top_folder="alice_big_77").valid is True

    # Oversized single file refuses to silently reduce quality or drop content.
    huge_dir = tmp_path / "huge_repo" / "alice_huge_88"
    huge_dir.mkdir(parents=True)
    _write_varied_png(huge_dir / "full_repository.png", 600, 600, seed=99)
    orig_bytes = (huge_dir / "full_repository.png").stat().st_size
    fail_res = split_directory_into_zips(
        huge_dir,
        tmp_path / "huge_out",
        base_name="alice_huge_88",
        top_folder="alice_huge_88",
        max_archive_bytes=max(16_384, orig_bytes // 3),
        max_single_file_bytes=4096,
        oversized_strategy="lossless_then_fail",
    )
    assert fail_res.success is False
    assert "exceeds" in (fail_res.error or "").lower()
