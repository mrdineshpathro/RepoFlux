"""RepoFlux v1.3.0 — Professional Web Dashboard & Centralized Control.

Install optional web dependencies with::

    pip install 'repoflux[web]'
"""

from __future__ import annotations


def is_web_available() -> bool:
    """Return True if optional FastAPI/Uvicorn/Pydantic/Jinja2 dependencies are importable."""
    try:
        import fastapi  # noqa: F401
        import jinja2  # noqa: F401
        import pydantic  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        return False
    return True


__all__ = ["is_web_available"]
