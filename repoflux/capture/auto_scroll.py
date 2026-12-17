"""Intelligent automatic scrolling with lazy-image loading and stabilization checks."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from repoflux.capture.browser import PageInspection

ScrollProgressCallback = Callable[[int, int, int, int, int], None]


@dataclass(frozen=True)
class ScrollReport:
    """Outcome of scrolling a rendered repository webpage from top to bottom."""

    reached_bottom: bool
    initial_height_css: int
    final_height_css: int
    final_height_px: int
    steps: int
    height_changes: int
    total_images: int
    loaded_images: int
    broken_images: int
    incomplete: bool = False
    incomplete_reason: str | None = None
    elapsed_seconds: float = 0.0
    content_fingerprint: str = ""
    inspection: PageInspection | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "reached_bottom": self.reached_bottom,
            "initial_height_css": self.initial_height_css,
            "final_height_css": self.final_height_css,
            "final_height_px": self.final_height_px,
            "steps": self.steps,
            "height_changes": self.height_changes,
            "total_images": self.total_images,
            "loaded_images": self.loaded_images,
            "broken_images": self.broken_images,
            "incomplete": self.incomplete,
            "incomplete_reason": self.incomplete_reason,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "content_fingerprint": self.content_fingerprint,
        }


def compute_content_fingerprint(url: str, inspection: PageInspection | None, height_px: int) -> str:
    """Compute a deterministic fingerprint used to detect layout/content changes on resume."""
    h = hashlib.sha256()
    h.update(str(url).encode("utf-8", errors="replace"))
    h.update(b"\n")
    h.update(str(int(height_px)).encode("ascii"))
    if inspection is not None:
        h.update(b"\n")
        h.update(inspection.title.encode("utf-8", errors="replace"))
        h.update(b"\n")
        h.update("|".join(inspection.headings).encode("utf-8", errors="replace"))
        h.update(b"\n")
        h.update(inspection.body_text[:1500].encode("utf-8", errors="replace"))
    return h.hexdigest()[:32]


def _wait_for_images(
    session: Any,
    *,
    timeout_ms: int,
    sleep_fn: Any,
    monotonic_fn: Any,
) -> tuple[int, int, int]:
    total, loaded, broken = session.trigger_and_check_images()
    if timeout_ms <= 0 or total == 0 or (loaded + broken) >= total:
        return total, loaded, broken
    deadline = monotonic_fn() + (timeout_ms / 1000.0)
    while monotonic_fn() < deadline:
        sleep_fn(0.15)
        total, loaded, broken = session.trigger_and_check_images()
        if total == 0 or (loaded + broken) >= total:
            break
    return total, loaded, broken


def auto_scroll_page(
    session: Any,
    *,
    url: str,
    http_status: int | None = None,
    enabled: bool = True,
    step_pixels_css: int = 0,
    scroll_delay_ms: int = 500,
    wait_for_images: bool = True,
    image_wait_timeout_ms: int = 5000,
    stabilize_wait_ms: int = 400,
    max_page_height_px: int = 60_000,
    max_duration_seconds: float = 180.0,
    max_steps: int = 400,
    on_progress: ScrollProgressCallback | None = None,
    sleep_fn: Any | None = None,
    monotonic_fn: Any = time.monotonic,
) -> ScrollReport:
    """Gradually scroll from top to bottom, load lazy images, detect stabilization, and return to top.

    Never silently truncates a page: if ``max_page_height_px`` or ``max_duration_seconds`` is
    reached before the actual bottom, sets ``incomplete=True`` with a clear ``incomplete_reason``.
    """
    sleep = sleep_fn if sleep_fn is not None else getattr(session, "sleep", time.sleep)
    start_ts = monotonic_fn()
    dsf = max(1, int(getattr(session, "device_scale_factor", 1)))
    max_height_css = max(100, int(max_page_height_px) // dsf)
    delay_s = max(0.0, int(scroll_delay_ms) / 1000.0)
    stab_s = max(0.0, int(stabilize_wait_ms) / 1000.0)

    metrics = session.get_metrics()
    initial_h = max(1, metrics.scroll_height)
    current_h = initial_h
    vh = max(1, metrics.viewport_height)
    step = int(step_pixels_css) if int(step_pixels_css) > 0 else max(100, int(vh * 0.85))

    if not enabled:
        total_i, loaded_i, broken_i = (
            _wait_for_images(
                session,
                timeout_ms=image_wait_timeout_ms,
                sleep_fn=sleep,
                monotonic_fn=monotonic_fn,
            )
            if wait_for_images
            else session.trigger_and_check_images()
        )
        metrics = session.get_metrics()
        final_px = metrics.scroll_height * dsf
        insp = session.inspect_page(http_status=http_status)
        incomplete = final_px > int(max_page_height_px)
        reason = (
            f"Page height {final_px}px exceeds max_page_height ({max_page_height_px}px)."
            if incomplete
            else None
        )
        return ScrollReport(
            reached_bottom=(not incomplete and metrics.scroll_height <= vh),
            initial_height_css=initial_h,
            final_height_css=metrics.scroll_height,
            final_height_px=final_px,
            steps=0,
            height_changes=0,
            total_images=total_i,
            loaded_images=loaded_i,
            broken_images=broken_i,
            incomplete=incomplete,
            incomplete_reason=reason,
            elapsed_seconds=max(0.0, monotonic_fn() - start_ts),
            content_fingerprint=compute_content_fingerprint(url, insp, final_px),
            inspection=insp,
        )

    y = 0
    steps = 0
    height_changes = 0
    stable_bottom_ticks = 0
    stalled_ticks = 0
    last_actual_y = -1
    incomplete = False
    incomplete_reason: str | None = None
    reached_bottom = False
    total_i = loaded_i = broken_i = 0

    if wait_for_images:
        total_i, loaded_i, broken_i = _wait_for_images(
            session,
            timeout_ms=min(image_wait_timeout_ms, 1500),
            sleep_fn=sleep,
            monotonic_fn=monotonic_fn,
        )

    while steps < int(max_steps):
        elapsed = monotonic_fn() - start_ts
        if elapsed >= float(max_duration_seconds):
            incomplete = True
            incomplete_reason = (
                f"Reached max_capture_duration_seconds ({max_duration_seconds:.0f}s) "
                f"while scrolling at y={y * dsf}px/{current_h * dsf}px."
            )
            break

        if current_h > max_height_css:
            incomplete = True
            incomplete_reason = (
                f"Page height {current_h * dsf}px exceeds max_page_height ({max_page_height_px}px)."
            )
            break

        target_y = min(max(0, current_h - vh), y + step)
        actual_y = session.scroll_to(target_y)
        steps += 1
        if delay_s > 0:
            sleep(delay_s)

        if wait_for_images:
            total_i, loaded_i, broken_i = _wait_for_images(
                session,
                timeout_ms=min(image_wait_timeout_ms, 1200),
                sleep_fn=sleep,
                monotonic_fn=monotonic_fn,
            )

        new_metrics = session.get_metrics()
        new_h = max(1, new_metrics.scroll_height)
        if new_h != current_h:
            height_changes += 1
            current_h = new_h
            stable_bottom_ticks = 0

        if on_progress is not None:
            on_progress(actual_y * dsf, current_h * dsf, steps, loaded_i, total_i)

        at_bottom = (actual_y + vh) >= (current_h - 4)
        if at_bottom:
            stable_bottom_ticks += 1
            if stable_bottom_ticks >= 2:
                reached_bottom = True
                break
        elif actual_y == last_actual_y:
            stalled_ticks += 1
            if stalled_ticks >= 3:
                # Some pages clamp scrollY slightly above scrollHeight - innerHeight.
                reached_bottom = (actual_y + vh) >= (current_h - 32)
                if not reached_bottom:
                    incomplete = True
                    incomplete_reason = (
                        f"Scroll position stalled at y={actual_y * dsf}px/{current_h * dsf}px."
                    )
                break
        else:
            stalled_ticks = 0

        last_actual_y = actual_y
        y = actual_y
    else:
        if not reached_bottom:
            incomplete = True
            incomplete_reason = f"Reached maximum scroll step guard ({max_steps})."

    # Wait for final images & layout stabilization, then return to top before capture.
    if wait_for_images and not incomplete:
        total_i, loaded_i, broken_i = _wait_for_images(
            session,
            timeout_ms=image_wait_timeout_ms,
            sleep_fn=sleep,
            monotonic_fn=monotonic_fn,
        )
    if stab_s > 0:
        sleep(stab_s)

    session.scroll_to(0)
    if stab_s > 0:
        sleep(min(stab_s, 0.35))

    final_metrics = session.get_metrics()
    final_h_css = max(1, final_metrics.scroll_height)
    final_h_px = final_h_css * dsf
    if not incomplete and final_h_px > int(max_page_height_px):
        incomplete = True
        incomplete_reason = (
            f"Final page height {final_h_px}px exceeds max_page_height ({max_page_height_px}px)."
        )
    insp = session.inspect_page(http_status=http_status)
    fp = compute_content_fingerprint(url, insp, final_h_px)
    return ScrollReport(
        reached_bottom=reached_bottom and not incomplete,
        initial_height_css=initial_h,
        final_height_css=final_h_css,
        final_height_px=final_h_px,
        steps=steps,
        height_changes=height_changes,
        total_images=max(total_i, insp.total_images),
        loaded_images=max(loaded_i, insp.loaded_images),
        broken_images=max(broken_i, insp.broken_images),
        incomplete=incomplete,
        incomplete_reason=incomplete_reason,
        elapsed_seconds=max(0.0, monotonic_fn() - start_ts),
        content_fingerprint=fp,
        inspection=insp,
    )
