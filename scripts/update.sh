#!/usr/bin/env bash
# Verified RepoFlux update helper (delegates to the built-in cryptographic update manager).
set -euo pipefail

REPOFLUX_HOME="${REPOFLUX_HOME:-${HOME}/.local/share/repoflux}"
if command -v repoflux >/dev/null 2>&1; then
    exec repoflux update "$@"
elif [[ -x "${REPOFLUX_HOME}/venv/bin/python" ]]; then
    exec "${REPOFLUX_HOME}/venv/bin/python" -m repoflux update "$@"
else
    echo "Error: repoflux is not installed. Run 'bash scripts/install.sh' first." >&2
    exit 1
fi
