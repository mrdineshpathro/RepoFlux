#!/usr/bin/env bash
# Disable automatic RepoFlux startup.
set -euo pipefail

REPOFLUX_HOME="${REPOFLUX_HOME:-${HOME}/.local/share/repoflux}"
if command -v repoflux >/dev/null 2>&1; then
    exec repoflux disable-boot "$@"
elif [[ -x "${REPOFLUX_HOME}/venv/bin/python" ]]; then
    exec "${REPOFLUX_HOME}/venv/bin/python" -m repoflux disable-boot "$@"
else
    rm -f "${HOME}/.termux/boot/repoflux" "${HOME}/.config/systemd/user/repoflux.service"
    echo "Removed boot scripts."
fi
