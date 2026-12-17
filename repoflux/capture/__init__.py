"""FluxCapture V3 — Full-page GitHub repository capture, slicing, validation, and resume."""

from __future__ import annotations

CAPTURE_MODES = ("full", "vertical", "combined", "readme", "extended")
DEFAULT_CAPTURE_MODE = "combined"
EXTRA_PAGE_KINDS = ("releases", "contributors", "license", "wiki", "docs")
DEFAULT_OVERLAP_PIXELS = 120
DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920

__all__ = [
    "CAPTURE_MODES",
    "DEFAULT_CAPTURE_MODE",
    "DEFAULT_HEIGHT",
    "DEFAULT_OVERLAP_PIXELS",
    "DEFAULT_WIDTH",
    "EXTRA_PAGE_KINDS",
]
