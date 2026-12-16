"""Module entrypoint for ``python -m repoflux``."""

from __future__ import annotations

import sys

from repoflux.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
