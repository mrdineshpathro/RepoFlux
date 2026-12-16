#!/usr/bin/env bash
# RepoFlux safe uninstaller. Preserves user runtime data unless --purge is explicitly passed.
set -euo pipefail

REPOFLUX_HOME="${REPOFLUX_HOME:-${HOME}/.local/share/repoflux}"
PURGE=0
YES=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --purge|--purge-data) PURGE=1; shift ;;
        -y|--yes) YES=1; shift ;;
        -h|--help)
            echo "Usage: bash scripts/uninstall.sh [--purge-data] [--yes]"
            exit 0
            ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

confirm() {
    local prompt="$1"
    if [[ "${YES}" -eq 1 ]]; then
        return 0
    fi
    local ans=""
    read -r -p "${prompt} [y/N]: " ans || ans=""
    [[ "${ans,,}" == "y" || "${ans,,}" == "yes" ]]
}

if [[ "${PURGE}" -eq 1 ]]; then
    confirm "Uninstall RepoFlux AND permanently delete ALL data in ${REPOFLUX_HOME}?" || exit 0
else
    confirm "Uninstall RepoFlux CLI and stop its service? (Runtime data will be preserved.)" || exit 0
fi

if command -v repoflux >/dev/null 2>&1; then
    repoflux --quiet stop || true
    repoflux --quiet disable-boot || true
    repoflux --quiet disable-boot --systemd || true
fi

rm -f "${HOME}/.local/bin/repoflux"
if [[ -n "${PREFIX:-}" && -f "${PREFIX}/bin/repoflux" ]]; then
    rm -f "${PREFIX}/bin/repoflux"
fi
rm -f "${HOME}/.termux/boot/repoflux"
rm -f "${HOME}/.config/systemd/user/repoflux.service"
rm -rf "${REPOFLUX_HOME}/venv"

if [[ "${PURGE}" -eq 1 ]]; then
    rm -rf "${REPOFLUX_HOME}"
    echo "RepoFlux uninstalled and ${REPOFLUX_HOME} removed."
else
    echo "RepoFlux uninstalled. User data preserved at: ${REPOFLUX_HOME}"
fi
