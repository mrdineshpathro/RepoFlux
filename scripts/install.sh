#!/usr/bin/env bash
# RepoFlux idempotent installer for Android Termux (ARM64) and Kali/Debian Linux.
# Does not require root access on Termux and avoids full-system upgrades.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPOFLUX_HOME="${REPOFLUX_HOME:-${HOME}/.local/share/repoflux}"
VENV_DIR="${REPOFLUX_HOME}/venv"
MIN_DISK_MB=150
REC_DISK_MB=500

NON_INTERACTIVE=0
SKIP_BROWSER=0
SKIP_SETUP=0
SKIP_TESTS=0
INSTALL_WEB=0
SKIP_WEB=0

usage() {
    cat <<EOF
Usage: bash scripts/install.sh [options]

Options:
  --non-interactive   Accept safe defaults without prompting
  --with-web          Install optional web dashboard dependencies (repoflux[web])
  --skip-web          Skip installing/prompting for optional web dashboard dependencies
  --skip-browser      Skip installing/checking Chromium package
  --skip-setup        Skip running the interactive setup wizard
  --skip-tests        Skip post-install connectivity/screenshot tests
  -h, --help          Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --non-interactive) NON_INTERACTIVE=1; shift ;;
        --with-web) INSTALL_WEB=1; shift ;;
        --skip-web) SKIP_WEB=1; shift ;;
        --skip-browser) SKIP_BROWSER=1; shift ;;
        --skip-setup) SKIP_SETUP=1; shift ;;
        --skip-tests) SKIP_TESTS=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
    esac
done

info() { printf '\033[1;36m[INFO]\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m[OK]\033[0m   %s\n' "$*"; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*"; }
err()  { printf '\033[1;31m[ERR]\033[0m  %s\n' "$*" >&2; }

ask_yes_no() {
    local prompt="$1"
    local default="$2" # y or n
    if [[ "${NON_INTERACTIVE}" -eq 1 ]]; then
        [[ "${default}" == "y" ]]
        return
    fi
    local hint="y/N"
    [[ "${default}" == "y" ]] && hint="Y/n"
    local ans=""
    read -r -p "${prompt} (${hint}): " ans || ans=""
    ans="${ans,,}"
    if [[ -z "${ans}" ]]; then
        [[ "${default}" == "y" ]]
        return
    fi
    [[ "${ans}" == "y" || "${ans}" == "yes" ]]
}

# 1. Detect OS, architecture, and Termux
IS_TERMUX=0
if [[ -n "${TERMUX_VERSION:-}" ]] || [[ "${PREFIX:-}" == *"com.termux"* ]]; then
    IS_TERMUX=1
fi
OS_NAME="$(uname -s)"
ARCH="$(uname -m)"
DISTRO="unknown"
if [[ "${IS_TERMUX}" -eq 1 ]]; then
    DISTRO="Android Termux (${TERMUX_VERSION:-unknown})"
elif [[ -f /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO="${PRETTY_NAME:-${ID:-linux}}"
else
    DISTRO="${OS_NAME}"
fi

info "Detected platform: ${DISTRO} | arch: ${ARCH}"
if [[ "${IS_TERMUX}" -eq 1 && "$(id -u)" -eq 0 ]]; then
    warn "Running Termux installer as root is discouraged and unnecessary."
fi

# 2. Check available disk space
mkdir -p "${HOME}"
AVAIL_KB="$(df -Pk "${HOME}" | awk 'NR==2 {print $4}')"
AVAIL_MB="$((AVAIL_KB / 1024))"
if [[ "${AVAIL_MB}" -lt "${MIN_DISK_MB}" ]]; then
    err "Insufficient disk space: ${AVAIL_MB} MiB available (minimum ${MIN_DISK_MB} MiB)."
    exit 1
elif [[ "${AVAIL_MB}" -lt "${REC_DISK_MB}" ]]; then
    warn "Low disk space: ${AVAIL_MB} MiB available (${REC_DISK_MB} MiB+ recommended when installing Chromium)."
else
    ok "Available disk space: ${AVAIL_MB} MiB"
fi

# 3. Verify internet connectivity
check_internet() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --connect-timeout 8 --max-time 15 -o /dev/null "https://pypi.org/simple/" \
            || curl -fsS --connect-timeout 8 --max-time 15 -o /dev/null "https://api.github.com/rate_limit"
        return $?
    fi
    if command -v python3 >/dev/null 2>&1; then
        python3 -c "import socket; socket.create_connection(('pypi.org', 443), timeout=8).close()" 2>/dev/null
        return $?
    fi
    return 0
}

if check_internet; then
    ok "Internet connectivity verified."
else
    err "No internet connectivity detected (cannot reach pypi.org or api.github.com)."
    exit 1
fi

# 4. Install compatible base dependencies & Chromium (avoiding full-system upgrades)
USE_SYSTEM_SITE_PACKAGES=0
if [[ "${IS_TERMUX}" -eq 1 ]]; then
    info "Updating Termux package index (without full-system upgrade)..."
    pkg update -y || true
    BASE_PKGS=(python git openssl)
    MISSING_PKGS=()
    for p in "${BASE_PKGS[@]}"; do
        if ! dpkg -s "$p" >/dev/null 2>&1; then
            MISSING_PKGS+=("$p")
        fi
    done
    if [[ "${#MISSING_PKGS[@]}" -gt 0 ]]; then
        info "Installing Termux packages: ${MISSING_PKGS[*]}"
        pkg install -y "${MISSING_PKGS[@]}"
    fi
    # Optional prebuilt Pillow avoids compiling from source on ARM64.
    if apt-cache show python-pillow >/dev/null 2>&1; then
        if ! dpkg -s python-pillow >/dev/null 2>&1; then
            info "Installing optional prebuilt python-pillow..."
            pkg install -y python-pillow || warn "Could not install python-pillow; pure-Python PNG validation will be used."
        fi
        USE_SYSTEM_SITE_PACKAGES=1
    fi

    if [[ "${SKIP_BROWSER}" -eq 0 ]]; then
        if [[ "${ARCH}" == "i686" || "${ARCH}" == "i386" ]]; then
            warn "Termux Chromium is not supported on ${ARCH}. Configure screenshot.remote_url after install."
        elif command -v chromium >/dev/null 2>&1; then
            ok "Native Termux Chromium already installed: $(chromium --version 2>/dev/null || echo present)"
        else
            info "Checking Termux x11-repo availability for native Chromium..."
            if ! dpkg -s x11-repo >/dev/null 2>&1; then
                pkg install -y x11-repo || warn "Could not install x11-repo."
            fi
            pkg update -y || true
            if apt-cache show chromium >/dev/null 2>&1; then
                if ask_yes_no "Install native Termux Chromium for 9:16 repository screenshots?" "y"; then
                    pkg install -y chromium || warn "Chromium installation failed; configure screenshot.remote_url or retry later."
                fi
            else
                warn "Package 'chromium' was not found in Termux repositories. Configure screenshot.remote_url or install manually."
            fi
        fi
    fi
elif command -v apt-get >/dev/null 2>&1; then
    SUDO=""
    if [[ "$(id -u)" -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    fi
    MISSING_APT=()
    for cmd_pkg in "python3:python3" "git:git" "openssl:openssl"; do
        cmd="${cmd_pkg%%:*}"
        pkg_name="${cmd_pkg##*:}"
        command -v "${cmd}" >/dev/null 2>&1 || MISSING_APT+=("${pkg_name}")
    done
    if ! python3 -m venv --help >/dev/null 2>&1; then
        MISSING_APT+=("python3-venv")
    fi
    if [[ "${#MISSING_APT[@]}" -gt 0 ]]; then
        info "Installing missing packages: ${MISSING_APT[*]}"
        ${SUDO} apt-get update -qq
        ${SUDO} apt-get install -y --no-install-recommends "${MISSING_APT[@]}"
    fi
    if [[ "${SKIP_BROWSER}" -eq 0 ]]; then
        if command -v chromium >/dev/null 2>&1 || command -v chromium-browser >/dev/null 2>&1 || command -v google-chrome >/dev/null 2>&1; then
            ok "Compatible Chromium/Chrome binary already detected."
        else
            if ! apt-cache show chromium >/dev/null 2>&1 && ! apt-cache show chromium-browser >/dev/null 2>&1; then
                ${SUDO} apt-get update -qq || true
            fi
            if apt-cache show chromium >/dev/null 2>&1; then
                if ask_yes_no "Install Chromium via apt for 9:16 repository screenshots?" "y"; then
                    ${SUDO} apt-get update -qq
                    ${SUDO} apt-get install -y --no-install-recommends chromium || warn "Chromium install failed."
                fi
            elif apt-cache show chromium-browser >/dev/null 2>&1; then
                if ask_yes_no "Install chromium-browser via apt for screenshots?" "y"; then
                    ${SUDO} apt-get update -qq
                    ${SUDO} apt-get install -y --no-install-recommends chromium-browser || warn "chromium-browser install failed."
                fi
            else
                warn "No chromium apt package found; configure screenshot.browser_executable or screenshot.remote_url."
            fi
        fi
    fi
else
    warn "Non-APT Linux detected (${DISTRO}). Ensure Python 3.10+, pip/venv, git, openssl, and Chromium are installed."
fi

# 5. Verify Python version >= 3.10
PYTHON_BIN="$(command -v python3 || command -v python || true)"
if [[ -z "${PYTHON_BIN}" ]]; then
    err "Python 3.10+ is required but was not found."
    exit 1
fi
"${PYTHON_BIN}" -c "import sys; assert sys.version_info >= (3, 10), sys.version" || {
    err "Python 3.10 or newer is required (found $("${PYTHON_BIN}" --version))."
    exit 1
}
ok "Using Python: $("${PYTHON_BIN}" --version)"

# 6. Create private runtime directories
info "Preparing private runtime directory: ${REPOFLUX_HOME}"
mkdir -p \
    "${REPOFLUX_HOME}" \
    "${REPOFLUX_HOME}/config" \
    "${REPOFLUX_HOME}/config/trusted-keys" \
    "${REPOFLUX_HOME}/data" \
    "${REPOFLUX_HOME}/repositories" \
    "${REPOFLUX_HOME}/packages" \
    "${REPOFLUX_HOME}/logs" \
    "${REPOFLUX_HOME}/backups" \
    "${REPOFLUX_HOME}/tmp" \
    "${REPOFLUX_HOME}/tmp/previews" \
    "${REPOFLUX_HOME}/run" \
    "${REPOFLUX_HOME}/releases"
chmod 700 "${REPOFLUX_HOME}" "${REPOFLUX_HOME}/config" "${REPOFLUX_HOME}/data" "${REPOFLUX_HOME}/repositories" "${REPOFLUX_HOME}/packages" "${REPOFLUX_HOME}/backups" 2>/dev/null || true

if [[ ! -f "${REPOFLUX_HOME}/config/config.yaml" && -f "${REPO_DIR}/config.example.yaml" ]]; then
    cp "${REPO_DIR}/config.example.yaml" "${REPOFLUX_HOME}/config/config.yaml"
    chmod 600 "${REPOFLUX_HOME}/config/config.yaml" 2>/dev/null || true
    ok "Created default config.yaml"
fi
if [[ ! -f "${REPOFLUX_HOME}/config/.env" && -f "${REPO_DIR}/.env.example" ]]; then
    cp "${REPO_DIR}/.env.example" "${REPOFLUX_HOME}/config/.env"
    chmod 600 "${REPOFLUX_HOME}/config/.env" 2>/dev/null || true
    ok "Created private .env template (mode 0600)"
fi

# 7. Create isolated Python virtual environment & install RepoFlux
if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    info "Creating isolated Python virtual environment at ${VENV_DIR}..."
    if [[ "${USE_SYSTEM_SITE_PACKAGES}" -eq 1 ]]; then
        "${PYTHON_BIN}" -m venv --system-site-packages "${VENV_DIR}"
    else
        "${PYTHON_BIN}" -m venv "${VENV_DIR}"
    fi
fi

info "Installing RepoFlux and lightweight dependencies..."
"${VENV_DIR}/bin/pip" install --upgrade pip setuptools wheel >/dev/null
"${VENV_DIR}/bin/pip" install --upgrade "${REPO_DIR}"
ok "RepoFlux installed into ${VENV_DIR}"

if [[ "${SKIP_WEB}" -eq 0 ]]; then
    if [[ "${INSTALL_WEB}" -eq 0 && "${NON_INTERACTIVE}" -eq 0 ]]; then
        if ask_yes_no "Install optional Web Dashboard dependencies (FastAPI, Uvicorn, Pydantic, Jinja2)?" "n"; then
            INSTALL_WEB=1
        fi
    fi
    if [[ "${INSTALL_WEB}" -eq 1 ]]; then
        info "Installing optional web dashboard extra (repoflux[web])..."
        if "${VENV_DIR}/bin/pip" install --upgrade "${REPO_DIR}[web]"; then
            ok "Web dashboard dependencies installed."
        else
            warn "Could not install repoflux[web] automatically."
            if [[ "${IS_TERMUX}" -eq 1 ]]; then
                warn "On Android Termux, pydantic-core has no official termux-packages package and requires a Rust toolchain (pkg install rust) or a compatible TUR PyPI wheel index. See docs/WEB_DASHBOARD.md."
            fi
            warn "Core RepoFlux CLI remains installed and usable without the web dashboard."
        fi
    fi
fi

# 8. Install version-aware CLI wrapper on PATH
if [[ "${IS_TERMUX}" -eq 1 && -n "${PREFIX:-}" ]]; then
    BIN_DIR="${PREFIX}/bin"
else
    BIN_DIR="${HOME}/.local/bin"
    mkdir -p "${BIN_DIR}"
fi

WRAPPER="${BIN_DIR}/repoflux"
cat > "${WRAPPER}" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export REPOFLUX_HOME="\${REPOFLUX_HOME:-${REPOFLUX_HOME}}"
CURRENT_SITE="\${REPOFLUX_HOME}/releases/current/site"
if [[ -d "\${CURRENT_SITE}" ]]; then
    export PYTHONPATH="\${CURRENT_SITE}\${PYTHONPATH:+:\${PYTHONPATH}}"
fi
exec "${VENV_DIR}/bin/python" -m repoflux "\$@"
EOF
chmod 755 "${WRAPPER}"
ok "Installed CLI command: ${WRAPPER}"

if ! command -v repoflux >/dev/null 2>&1; then
    warn "${BIN_DIR} is not currently in your PATH. Add: export PATH=\"${BIN_DIR}:\$PATH\""
fi

# Initialize database & default categories quietly
"${WRAPPER}" --quiet config validate >/dev/null 2>&1 || true

# 9. Offer interactive setup wizard
if [[ "${SKIP_SETUP}" -eq 0 && "${NON_INTERACTIVE}" -eq 0 ]]; then
    if ask_yes_no "Run the RepoFlux setup wizard now?" "y"; then
        "${WRAPPER}" setup || warn "Setup wizard exited early; re-run with 'repoflux setup'."
    fi
fi

# 10. Optional post-install checks
if [[ "${SKIP_TESTS}" -eq 0 && "${NON_INTERACTIVE}" -eq 0 ]]; then
    if ask_yes_no "Test GitHub API connectivity?" "y"; then
        "${WRAPPER}" --no-banner test-github || warn "GitHub API test failed."
    fi
    if ask_yes_no "Test Telegram bot connectivity?" "n"; then
        "${WRAPPER}" --no-banner test-telegram || warn "Telegram test failed."
    fi
    if ask_yes_no "Test screenshot capture?" "n"; then
        "${WRAPPER}" --no-banner test-screenshot || warn "Screenshot test failed."
    fi
    if ask_yes_no "Enable automatic startup on device boot?" "n"; then
        if [[ "${IS_TERMUX}" -eq 1 ]]; then
            "${WRAPPER}" --no-banner enable-boot || warn "Could not enable Termux:Boot."
        else
            "${WRAPPER}" --no-banner enable-boot --systemd || warn "Could not enable user systemd service."
        fi
    fi
fi

echo ""
ok "RepoFlux installation complete!"
echo "  Run: repoflux setup"
echo "  Run: repoflux doctor"
echo "  Run: repoflux start"
echo "  Run: repoflux web start   (optional; requires repoflux[web], binds http://127.0.0.1:8080)"
echo "  Optional (encrypted credential backups): pkg install python-cryptography (Termux) or pip install 'repoflux[security]'"
