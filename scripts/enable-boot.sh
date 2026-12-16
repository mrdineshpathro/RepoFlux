#!/usr/bin/env bash
# Enable automatic RepoFlux startup (Termux:Boot on Android, or --systemd on Linux).
set -euo pipefail

REPOFLUX_HOME="${REPOFLUX_HOME:-${HOME}/.local/share/repoflux}"
if command -v repoflux >/dev/null 2>&1; then
    exec repoflux enable-boot "$@"
elif [[ -x "${REPOFLUX_HOME}/venv/bin/python" ]]; then
    exec "${REPOFLUX_HOME}/venv/bin/python" -m repoflux enable-boot "$@"
else
    echo "Error: repoflux is not installed. Run 'bash scripts/install.sh' first." >&2
    exit 1
fi
