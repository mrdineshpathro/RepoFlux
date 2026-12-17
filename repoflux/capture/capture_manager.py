"""FluxCapture V3 — Full repository capture orchestrator (scroll, full-page, slice, validate)."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from repoflux.capture.auto_scroll import ScrollReport, auto_scroll_page
from repoflux.capture.browser import BrowserController, PageInspection
from repoflux.capture.capture_resume import CaptureResumeManager
from repoflux.capture.full_page import capture_full_page
from repoflux.capture.image_validator import (
    ImageQualityValidator,
    SequenceCheckResult,
)
from repoflux.capture.vertical_split import (
    SliceInfo,
    slice_image_to_vertical,
    slice_tiles_to_vertical,
)
from repoflux.config import VALID_CAPTURE_MODES, VALID_EXTRA_PAGES, RepoFluxConfig
from repoflux.database import Database
from repoflux.logger import get_logger
from repoflux.screenshot import ScreenshotError
from repoflux.security import (
    SecurityError,
    compute_sha256,
    ensure_private_dir,
    validate_capture_url,
    validate_github_public_page_url,
)

log = get_logger("capture.manager")

StageCallback = Callable[[str, dict[str, Any]], None]

EXTRA_PAGE_PATHS: dict[str, str] = {
    "releases": "releases",
    "contributors": "graphs/contributors",
    "license": "blob/HEAD/LICENSE",
    "wiki": "wiki",
    "docs": "tree/HEAD/docs",
}


@dataclass(frozen=True)
class CapturedPageSummary:
    """Artifacts recorded for one captured page (landing or optional extra page)."""

    page_kind: str
    url: str
    full_path: Path | None = None
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    method: str = ""
    scroll_steps: int = 0
    screenshot_count: int = 0
    incomplete: bool = False
    unavailable_reason: str | None = None


@dataclass
class CaptureBundleResult:
    """Complete result of capturing a GitHub repository via FluxCapture V3."""

    success: bool
    repo_url: str
    capture_mode: str
    repo_dir: Path
    full_screenshot_path: Path | None = None
    screenshots_dir: Path | None = None
    slices: list[SliceInfo] = field(default_factory=list)
    pages: list[CapturedPageSummary] = field(default_factory=list)
    scroll_report: ScrollReport | None = None
    sequence_validation: SequenceCheckResult | None = None
    validation_passed: bool = False
    incomplete: bool = False
    incomplete_reason: str | None = None
    full_image_unavailable_reason: str | None = None
    backend: str = ""
    attempts: int = 0
    resumed_tiles: int = 0
    elapsed_seconds: float = 0.0
    error: str | None = None
    retryable: bool = True
    job_id: int | None = None

    @property
    def screenshot_count(self) -> int:
        return len(self.slices)

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "repo_url": self.repo_url,
            "capture_mode": self.capture_mode,
            "repo_dir": str(self.repo_dir),
            "full_screenshot_path": str(self.full_screenshot_path)
            if self.full_screenshot_path
            else None,
            "screenshots_dir": str(self.screenshots_dir) if self.screenshots_dir else None,
            "screenshot_count": self.screenshot_count,
            "validation_passed": self.validation_passed,
            "incomplete": self.incomplete,
            "incomplete_reason": self.incomplete_reason,
            "full_image_unavailable_reason": self.full_image_unavailable_reason,
            "backend": self.backend,
            "attempts": self.attempts,
            "resumed_tiles": self.resumed_tiles,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "error": self.error,
            "job_id": self.job_id,
        }


def validate_rendered_page(
    inspection: PageInspection,
    *,
    owner: str = "",
    repo_name: str = "",
    allow_local_test_urls: bool = False,
    is_repository_landing: bool = True,
) -> tuple[bool, str, bool]:
    """Validate a rendered DOM snapshot against HTTP/error/login/CAPTCHA/missing-content checks."""
    if inspection.http_status is not None:
        code = int(inspection.http_status)
        if code == 429:
            return False, "HTTP 429 rate limited by server.", True
        if code == 404:
            return False, "HTTP 404 page not found.", False
        if code in {401, 403}:
            return False, f"HTTP {code} access restricted or login required.", False
        if code >= 500:
            return False, f"HTTP {code} server error.", True
    if allow_local_test_urls:
        if inspection.ready_state and inspection.ready_state.lower() not in {
            "complete",
            "interactive",
        }:
            return False, f"Incomplete page load (readyState={inspection.ready_state!r}).", True
        low = (inspection.title + "\n" + inspection.body_text[:1500]).lower()
        for marker, label, retryable in (
            ("verify you are human", "CAPTCHA/challenge detected", True),
            ("captcha", "CAPTCHA/challenge detected", True),
            ("sign in to github", "Login wall detected", False),
            ("whoa there!", "Rate limit page detected", True),
            ("this is not the web page you are looking for", "404 page detected", False),
            ("unicorn!", "500 error page detected", True),
            ("this site can't be reached", "Browser network error page detected", True),
        ):
            if marker in low:
                return False, label, retryable
        if is_repository_landing and not inspection.body_text.strip():
            return False, "Rendered page has no visible text content.", True
        return True, "ok", False
    return ImageQualityValidator.validate_page(
        final_url=inspection.href,
        title=inspection.title,
        body_text=inspection.body_text,
        http_status=inspection.http_status,
        repo_name=repo_name,
        owner=owner,
        ready_state=inspection.ready_state,
    )


class CaptureManager:
    """High-level coordinator for FluxCapture V3 with retry, validation, and DB telemetry."""

    def __init__(
        self,
        config: RepoFluxConfig,
        *,
        db: Database | None = None,
        controller: BrowserController | None = None,
        allow_local_test_urls: bool = False,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.config = config
        self.db = db
        self.allow_local_test_urls = allow_local_test_urls
        self.sleep = sleep_fn
        self.controller = controller or BrowserController(
            config, sleep_fn=sleep_fn, allow_local_test_urls=allow_local_test_urls
        )
        self.resume_manager = CaptureResumeManager(
            db,
            checkpoint_dir=config.paths.tmp_dir / "capture_checkpoints",
            min_tile_bytes=1000,
        )
        shot = config.screenshot
        self.validator = ImageQualityValidator(
            min_bytes=int(shot.get("min_file_bytes", 12_000)),
            duplicate_similarity_threshold=float(shot.get("duplicate_similarity_threshold", 0.995)),
            soft_similarity_warning=float(shot.get("soft_similarity_threshold", 0.95)),
        )

    def close(self) -> None:
        self.controller.close()

    def _emit(
        self,
        cb: StageCallback | None,
        stage: str,
        *,
        github_id: int | None = None,
        job_id: int | None = None,
        info: dict[str, Any] | None = None,
    ) -> None:
        if self.db is not None and github_id is not None and int(github_id) > 0:
            self.db.set_pipeline_stage(int(github_id), stage)
        if self.db is not None and job_id is not None:
            self.db.update_capture_job(job_id, stage=stage)
        if cb is not None:
            cb(stage, info or {})

    def _resolve_extra_pages(
        self, repo_url: str, requested: list[str] | None
    ) -> list[tuple[str, str]]:
        names = (
            requested
            if requested is not None
            else list(self.config.screenshot.get("extra_pages") or [])
        )
        base = repo_url.rstrip("/")
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for raw in names:
            name = str(raw or "").strip().lower()
            if name in seen or name not in VALID_EXTRA_PAGES:
                continue
            seen.add(name)
            sub = EXTRA_PAGE_PATHS[name]
            candidate = f"{base}/{sub}"
            try:
                safe_url = validate_github_public_page_url(candidate)
                out.append((name, safe_url))
            except SecurityError:
                log.warning("Skipping invalid extra page URL %s", candidate)
        return out

    def capture_repository(
        self,
        repo_url: str,
        repo_dir: Path | str,
        *,
        github_id: int = 0,
        owner: str = "",
        repo_name: str = "",
        capture_mode: str | None = None,
        theme: str | None = None,
        extra_pages: list[str] | None = None,
        max_retries: int | None = None,
        keep_tiles: bool = False,
        on_stage: StageCallback | None = None,
        on_scroll_progress: Any | None = None,
    ) -> CaptureBundleResult:
        """Execute the full FluxCapture V3 pipeline for one repository URL into ``repo_dir``."""
        started = time.monotonic()
        dest_dir = Path(repo_dir)
        shot = self.config.screenshot
        mode = str(capture_mode or shot.get("capture_mode", "combined")).strip().lower()
        if mode not in VALID_CAPTURE_MODES:
            return CaptureBundleResult(
                False,
                repo_url,
                mode,
                dest_dir,
                error=f"Unsupported capture mode: {mode}",
                retryable=False,
            )
        eff_theme = str(theme or shot.get("theme", "dark")).strip().lower()
        retries = int(max_retries if max_retries is not None else shot.get("max_retries", 2))

        try:
            clean_url, parsed_owner, parsed_repo = validate_capture_url(
                repo_url, allow_local_test_urls=self.allow_local_test_urls
            )
            owner = owner or parsed_owner
            repo_name = repo_name or parsed_repo
        except SecurityError as exc:
            return CaptureBundleResult(
                False,
                repo_url,
                mode,
                dest_dir,
                error=f"Invalid capture URL: {exc}",
                retryable=False,
            )

        ensure_private_dir(dest_dir, mode=0o700)
        screenshots_dir = dest_dir / "screenshots"
        ensure_private_dir(screenshots_dir, mode=0o700)
        full_path = dest_dir / "full_repository.png"
        tiles_root = self.config.paths.tmp_dir / f"tiles_{int(github_id)}_{dest_dir.name}"

        need_full = mode in {"full", "combined", "readme", "extended"}
        need_vertical = mode in {"vertical", "combined", "readme", "extended"}
        need_extra = mode == "extended"

        if not owner or not repo_name:
            parsed_url = urlsplit(clean_url)
            if (parsed_url.hostname or "").lower() == "github.com":
                parts = [p for p in parsed_url.path.split("/") if p]
                if len(parts) >= 2:
                    owner = owner or parts[0]
                    repo_name = repo_name or parts[1]
        full_name = f"{owner}/{repo_name}" if (owner and repo_name) else dest_dir.name

        target_w = int(shot.get("width", 1080))
        target_h = int(shot.get("height", 1920))
        job_id: int | None = None
        if self.db is not None and int(github_id) > 0:
            job_id = self.db.create_capture_job(
                github_id=int(github_id),
                full_name=full_name,
                url=clean_url,
                capture_mode=mode,
                theme=eff_theme,
                viewport_width=target_w,
                viewport_height=target_h,
                folder_path=str(dest_dir),
            )
            self.db.update_capture_job(job_id, status="in_progress", stage="awaiting_browser")

        last_error = "Capture failed."
        last_retryable = True

        for attempt in range(1, max(1, retries + 1) + 1):
            if self.db is not None and job_id is not None:
                self.db.update_capture_job(job_id, attempts=attempt)
            self._emit(on_stage, "awaiting_browser", github_id=github_id, job_id=job_id)

            try:
                with self.controller.open_session(theme=eff_theme) as session:
                    self._emit(
                        on_stage,
                        "page_loading",
                        github_id=github_id,
                        job_id=job_id,
                        info={"url": clean_url, "attempt": attempt},
                    )
                    http_status = session.navigate(
                        clean_url,
                        settle_seconds=float(shot.get("wait_seconds", 2)),
                        dismiss_cookies=bool(shot.get("dismiss_cookies", True)),
                    )

                    self._emit(on_stage, "auto_scrolling", github_id=github_id, job_id=job_id)
                    scroll = auto_scroll_page(
                        session,
                        url=clean_url,
                        http_status=http_status,
                        enabled=bool(shot.get("auto_scroll", True)),
                        scroll_delay_ms=int(shot.get("scroll_delay_ms", 500)),
                        wait_for_images=bool(shot.get("wait_for_images", True)),
                        image_wait_timeout_ms=int(shot.get("image_wait_timeout_ms", 5000)),
                        stabilize_wait_ms=int(shot.get("stabilize_wait_ms", 400)),
                        max_page_height_px=int(shot.get("max_page_height", 60_000)),
                        max_duration_seconds=float(shot.get("max_capture_duration_seconds", 180)),
                        on_progress=on_scroll_progress,
                        sleep_fn=self.sleep,
                    )

                    # Validate rendered DOM (404/500/429/login/CAPTCHA/redirect/missing repo).
                    if scroll.inspection is not None:
                        page_ok, page_reason, page_retryable = validate_rendered_page(
                            scroll.inspection,
                            owner=owner,
                            repo_name=repo_name,
                            allow_local_test_urls=self.allow_local_test_urls,
                            is_repository_landing=True,
                        )
                        if not page_ok:
                            raise ScreenshotError(page_reason, retryable=page_retryable)

                    if scroll.incomplete:
                        raise ScreenshotError(
                            scroll.incomplete_reason or "Auto-scroll did not reach end of page.",
                            retryable=False,
                        )

                    self._emit(
                        on_stage,
                        "full_page_capture",
                        github_id=github_id,
                        job_id=job_id,
                        info={"height_px": scroll.final_height_px},
                    )
                    clip_rect = (
                        scroll.inspection.readme_rect
                        if (
                            mode == "readme" and scroll.inspection and scroll.inspection.readme_rect
                        )
                        else None
                    )
                    landing_tiles_dir = tiles_root / "landing"
                    fp_res = capture_full_page(
                        session,
                        scroll,
                        output_path=full_path,
                        tiles_dir=landing_tiles_dir,
                        github_id=github_id,
                        url=clean_url,
                        page_kind="landing",
                        capture_mode=mode,
                        max_single_png_height=int(shot.get("max_single_png_height", 16_000)),
                        max_page_height=int(shot.get("max_page_height", 60_000)),
                        max_stitch_pixels=int(shot.get("max_stitch_pixels", 65_000_000)),
                        hide_sticky_elements=bool(shot.get("hide_sticky_elements", True)),
                        need_full_png=need_full,
                        clip_rect_css=clip_rect,
                        resume_manager=self.resume_manager if int(github_id) > 0 else None,
                        job_id=job_id,
                        max_duration_seconds=float(shot.get("max_capture_duration_seconds", 180)),
                    )
                    if not fp_res.success:
                        raise ScreenshotError(fp_res.error or "Full-page capture failed.")

                    # Optional extra public pages in extended mode (failures are non-fatal).
                    extra_summaries: list[CapturedPageSummary] = []
                    if need_extra and not self.allow_local_test_urls:
                        extra_dir = dest_dir / "pages"
                        for pkind, purl in self._resolve_extra_pages(clean_url, extra_pages):
                            try:
                                e_status = session.navigate(purl, settle_seconds=1.5)
                                e_scroll = auto_scroll_page(
                                    session,
                                    url=purl,
                                    http_status=e_status,
                                    enabled=bool(shot.get("auto_scroll", True)),
                                    scroll_delay_ms=int(shot.get("scroll_delay_ms", 500)),
                                    max_page_height_px=min(
                                        int(shot.get("max_page_height", 60_000)), 30_000
                                    ),
                                    max_duration_seconds=90.0,
                                    sleep_fn=self.sleep,
                                )
                                if e_scroll.inspection is not None:
                                    ok_e, reason_e, _ = validate_rendered_page(
                                        e_scroll.inspection, is_repository_landing=False
                                    )
                                    if not ok_e:
                                        log.info("Skipping extra page %s: %s", pkind, reason_e)
                                        continue
                                e_out = extra_dir / f"{pkind}.png"
                                e_fp = capture_full_page(
                                    session,
                                    e_scroll,
                                    output_path=e_out,
                                    tiles_dir=tiles_root / pkind,
                                    github_id=github_id,
                                    url=purl,
                                    page_kind=pkind,
                                    capture_mode="full",
                                    max_single_png_height=int(
                                        shot.get("max_single_png_height", 16_000)
                                    ),
                                    max_page_height=30_000,
                                    max_stitch_pixels=int(
                                        shot.get("max_stitch_pixels", 65_000_000)
                                    ),
                                    need_full_png=True,
                                    resume_manager=None,
                                )
                                if e_fp.success:
                                    extra_summaries.append(
                                        CapturedPageSummary(
                                            page_kind=pkind,
                                            url=purl,
                                            full_path=e_fp.full_path,
                                            width=e_fp.width,
                                            height=e_fp.height,
                                            size_bytes=e_fp.size_bytes,
                                            method=e_fp.method,
                                            scroll_steps=e_scroll.steps,
                                            incomplete=e_fp.incomplete,
                                            unavailable_reason=e_fp.full_image_unavailable_reason,
                                        )
                                    )
                            except Exception as exc:
                                log.info("Optional extra page %s failed: %s", pkind, exc)

                    backend_label = str(getattr(session, "backend_label", "cdp-v3"))

                # --- Offline post-capture phase (FluxSlice + FluxQuality) ---
                slices: list[SliceInfo] = []
                if need_vertical:
                    self._emit(
                        on_stage,
                        "vertical_screenshot_generation",
                        github_id=github_id,
                        job_id=job_id,
                    )
                    overlap = int(shot.get("overlap_pixels", 120))
                    smart = bool(shot.get("smart_boundary_adjustment", True))
                    max_shots = int(shot.get("max_screenshots", 80))
                    if fp_res.full_path is not None and fp_res.full_path.is_file():
                        sres = slice_image_to_vertical(
                            fp_res.full_path,
                            screenshots_dir,
                            target_width=target_w,
                            target_height=target_h,
                            overlap_pixels=overlap,
                            smart_boundary_adjustment=smart,
                            max_screenshots=max_shots,
                            theme=eff_theme,
                        )
                    else:
                        sres = slice_tiles_to_vertical(
                            list(fp_res.tiles),
                            screenshots_dir,
                            target_width=target_w,
                            target_height=target_h,
                            overlap_pixels=overlap,
                            max_screenshots=max_shots,
                            theme=eff_theme,
                        )
                    if not sres.success:
                        raise ScreenshotError(sres.reason, retryable=not sres.incomplete)
                    slices = list(sres.slices)

                # --- FluxQuality validation ---
                self._emit(
                    on_stage,
                    "screenshot_validation",
                    github_id=github_id,
                    job_id=job_id,
                )
                seq_val: SequenceCheckResult | None = None
                if need_full and fp_res.full_path is not None:
                    fchk = self.validator.validate_image(
                        fp_res.full_path,
                        expected_width=target_w,
                        min_height=min(400, target_h),
                        max_height=int(shot.get("max_page_height", 60_000)),
                    )
                    if self.db is not None and job_id is not None:
                        self.db.record_screenshot_validation(
                            github_id=int(github_id),
                            job_id=job_id,
                            file_path=str(fp_res.full_path),
                            valid=fchk.valid,
                            width=fchk.width,
                            height=fchk.height,
                            size_bytes=fchk.size_bytes,
                            stddev=fchk.stddev,
                            mean_luminance=fchk.mean_luminance,
                            unique_colors=fchk.unique_colors,
                            sha256=fchk.sha256,
                            dhash=fchk.dhash,
                            reason=fchk.reason,
                        )
                    if not fchk.valid:
                        raise ScreenshotError(f"Full-page PNG rejected: {fchk.reason}")

                if slices:
                    seq_val = self.validator.validate_sequence(
                        [s.path for s in slices],
                        expected_width=target_w,
                        expected_height=target_h,
                        expected_count=len(slices),
                    )
                    if self.db is not None and job_id is not None:
                        for s_info, chk in zip(slices, seq_val.checks, strict=False):
                            seg_id = self.db.record_screenshot_segment(
                                job_id=job_id,
                                github_id=int(github_id),
                                sequence_num=s_info.sequence_num,
                                file_path=str(s_info.path),
                                width=s_info.width,
                                height=s_info.height,
                                size_bytes=s_info.size_bytes,
                                y_offset=s_info.y_offset,
                                overlap_px=s_info.overlap_px,
                                sha256=chk.sha256 or compute_sha256(s_info.path),
                                dhash=chk.dhash,
                                page_kind="landing",
                                segment_kind="slice",
                                status="valid" if chk.valid else "invalid",
                            )
                            self.db.record_screenshot_validation(
                                github_id=int(github_id),
                                job_id=job_id,
                                segment_id=seg_id,
                                file_path=str(s_info.path),
                                valid=chk.valid,
                                width=chk.width,
                                height=chk.height,
                                size_bytes=chk.size_bytes,
                                stddev=chk.stddev,
                                mean_luminance=chk.mean_luminance,
                                unique_colors=chk.unique_colors,
                                sha256=chk.sha256,
                                dhash=chk.dhash,
                                similarity_prev=chk.similarity_prev,
                                reason=chk.reason,
                            )
                    if not seq_val.valid:
                        raise ScreenshotError(
                            "Screenshot sequence validation failed: "
                            + "; ".join(seq_val.errors[:3])
                        )

                # Clean up temporary tile directory after verified success.
                if not keep_tiles and tiles_root.exists():
                    shutil.rmtree(tiles_root, ignore_errors=True)
                if int(github_id) > 0:
                    self.resume_manager.clear(int(github_id))

                # Record DB telemetry.
                pages = [
                    CapturedPageSummary(
                        page_kind="landing",
                        url=clean_url,
                        full_path=fp_res.full_path if need_full else None,
                        width=fp_res.width,
                        height=fp_res.height,
                        size_bytes=fp_res.size_bytes,
                        method=fp_res.method,
                        scroll_steps=scroll.steps,
                        screenshot_count=len(slices),
                        incomplete=fp_res.incomplete,
                        unavailable_reason=fp_res.full_image_unavailable_reason,
                    ),
                    *extra_summaries,
                ]
                if self.db is not None and job_id is not None:
                    for p in pages:
                        self.db.record_capture_page(
                            job_id=job_id,
                            github_id=int(github_id),
                            page_kind=p.page_kind,
                            url=p.url,
                            page_height=p.height,
                            width=p.width,
                            full_page_path=str(p.full_path) if p.full_path else None,
                            full_page_available=bool(p.full_path and p.full_path.is_file()),
                            segment_count=p.screenshot_count,
                            status="captured" if not p.incomplete else "incomplete",
                            incomplete=p.incomplete,
                            error=p.unavailable_reason,
                        )
                    self.db.update_capture_job(
                        job_id,
                        status="completed" if not fp_res.incomplete else "incomplete",
                        stage="folder_creation",
                        page_height=fp_res.height,
                        expected_screenshots=len(slices),
                        captured_screenshots=len(slices),
                        full_page_path=str(fp_res.full_path) if fp_res.full_path else None,
                        full_page_available=bool(fp_res.full_path and fp_res.full_path.is_file()),
                        incomplete=fp_res.incomplete,
                        incomplete_reason=fp_res.full_image_unavailable_reason
                        if fp_res.incomplete
                        else None,
                        folder_path=str(dest_dir),
                        content_fingerprint=scroll.content_fingerprint,
                        finished=True,
                    )
                    if int(github_id) > 0:
                        self.db.set_pipeline_stage(
                            int(github_id),
                            "folder_creation",
                            capture_mode=mode,
                            folder_path=str(dest_dir),
                            full_screenshot_path=str(fp_res.full_path)
                            if fp_res.full_path
                            else None,
                            screenshot_count=len(slices),
                        )

                # If vertical-only mode left no full_repository.png, remove any stale one.
                if not need_full and full_path.exists():
                    full_path.unlink(missing_ok=True)

                return CaptureBundleResult(
                    success=True,
                    repo_url=clean_url,
                    capture_mode=mode,
                    repo_dir=dest_dir,
                    full_screenshot_path=fp_res.full_path if need_full else None,
                    screenshots_dir=screenshots_dir if slices else None,
                    slices=slices,
                    pages=pages,
                    scroll_report=scroll,
                    sequence_validation=seq_val,
                    validation_passed=True,
                    incomplete=fp_res.incomplete,
                    full_image_unavailable_reason=fp_res.full_image_unavailable_reason,
                    backend=backend_label,
                    attempts=attempt,
                    resumed_tiles=fp_res.resumed_tiles,
                    elapsed_seconds=time.monotonic() - started,
                    job_id=job_id,
                )

            except ScreenshotError as exc:
                last_error = str(exc)
                last_retryable = bool(exc.retryable)
                log.warning(
                    "FluxCapture attempt %d/%d failed for %s: %s (retryable=%s)",
                    attempt,
                    retries + 1,
                    clean_url,
                    last_error,
                    last_retryable,
                )
                if not last_retryable or attempt > retries:
                    break
                self.sleep(min(20.0, 2.0 * attempt))
            except Exception as exc:
                last_error = f"Unexpected capture error: {exc}"
                last_retryable = True
                log.warning(
                    "FluxCapture attempt %d/%d crashed for %s: %s",
                    attempt,
                    retries + 1,
                    clean_url,
                    last_error,
                )
                if attempt > retries:
                    break
                self.sleep(min(20.0, 2.0 * attempt))

        # Never keep invalid/half-baked final outputs while preserving resumable tiles/checkpoints.
        final_stage = "retry_scheduled" if last_retryable else "failed"
        if self.db is not None and job_id is not None:
            self.db.update_capture_job(
                job_id,
                status="failed" if not last_retryable else "interrupted",
                stage=final_stage,
                last_error=last_error,
                finished=True,
            )
        if self.db is not None and int(github_id) > 0:
            self.db.set_pipeline_stage(int(github_id), final_stage)

        return CaptureBundleResult(
            success=False,
            repo_url=clean_url,
            capture_mode=mode,
            repo_dir=dest_dir,
            validation_passed=False,
            incomplete=not last_retryable and "limit" in last_error.lower(),
            incomplete_reason=last_error if "limit" in last_error.lower() else None,
            attempts=min(attempt, retries + 1),
            elapsed_seconds=time.monotonic() - started,
            error=last_error,
            retryable=last_retryable,
            job_id=job_id,
        )
