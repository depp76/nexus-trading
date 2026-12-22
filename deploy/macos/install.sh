#!/bin/sh
# deploy/macos/install.sh — install / remove the Nexus Trading web server as a macOS
# LaunchDaemon (roadmap 4-1). Run it as your own user, from anywhere in the checkout:
#
#   deploy/macos/install.sh install     render the plist, install it, start the server
#   deploy/macos/install.sh uninstall   stop the server and remove the plist
#   deploy/macos/install.sh status      what launchd and the server say
#   deploy/macos/install.sh restart     stop and start (after a .env change)
#   deploy/macos/install.sh render      print the plist that would be installed
#
# The local LLM (Ollama, docs/dart_llm_plan.md 3) is a daemon of its own:
#
#   deploy/macos/install.sh llm-install     install and start it (127.0.0.1:11434 only)
#   deploy/macos/install.sh llm-uninstall   stop it and remove its plist (the models stay in ~/.ollama)
#   deploy/macos/install.sh llm-status      what launchd and Ollama say
#   deploy/macos/install.sh llm-render      print its plist
#
# It asks for the administrator password (sudo) only for the steps that need it.
# Nothing is edited by hand: the user, the home folder, the checkout and the log folder
# are worked out here. Safe to run again: an installed server is replaced.
set -eu

LABEL="com.nexus-trading.server"
PLIST="/Library/LaunchDaemons/${LABEL}.plist"
TARGET="system/${LABEL}"

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
REPO=$(cd "${SCRIPT_DIR}/../.." && pwd -P)
TEMPLATE="${SCRIPT_DIR}/${LABEL}.plist.template"
LLM_LABEL="com.nexus-trading.llm"
LLM_PLIST="/Library/LaunchDaemons/${LLM_LABEL}.plist"
LLM_TARGET="system/${LLM_LABEL}"
LLM_TEMPLATE="${SCRIPT_DIR}/${LLM_LABEL}.plist.template"
OLLAMA="/opt/homebrew/bin/ollama"
LLM_URL="http://127.0.0.1:11434"
PYTHON="${REPO}/.venv/bin/python"

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

# The account the server runs as: the one that called sudo, else the caller.
if [ "$(id -u)" -eq 0 ]; then
    RUN_USER="${SUDO_USER:-}"
    [ -n "${RUN_USER}" ] && [ "${RUN_USER}" != "root" ] || die "run it as your own user, not as root"
    SUDO=""
    AS_USER="sudo -u ${RUN_USER}"
else
    RUN_USER=$(id -un)
    SUDO="sudo"
    AS_USER=""
fi
case "${RUN_USER}" in
    ''|-*|*[!A-Za-z0-9._-]*) die "unexpected characters in the user name: ${RUN_USER}" ;;     # before eval reads it
esac
RUN_HOME=$(eval "printf '%s' ~${RUN_USER}")

need_macos() {
    [ "$(uname -s)" = "Darwin" ] || die "this is for macOS (launchd); found $(uname -s)"
}

# Characters that would break the sed substitution or the XML.
check_value() {
    case "$2" in
        *'|'*|*'&'*|*'<'*|*'>'*|*'\'*|*'"'*) die "$1 contains a character this script cannot put in the plist: $2" ;;
        '') die "$1 is empty" ;;
    esac
}

log_dir() {
    # The folder paths.py resolves (NEXUS_LOG_DIR from the environment or .env).
    (cd "${REPO}/src" && ${AS_USER} "${PYTHON}" -c "import paths; paths.ensure_runtime_dirs(); print(paths.LOG_DIR)")
}

port() {
    # NEXUS_WEB_PORT from .env when it is set there, else the default.
    p=""
    if [ -f "${REPO}/.env" ]; then
        p=$(sed -n 's/^[[:space:]]*NEXUS_WEB_PORT[[:space:]]*=[[:space:]]*\([0-9][0-9]*\).*$/\1/p' "${REPO}/.env" | tail -n 1)
    fi
    printf '%s' "${p:-8765}"
}

render() {
    [ -f "${TEMPLATE}" ] || die "template not found: ${TEMPLATE}"
    LOG_DIR=$(log_dir) || die "could not ask paths.py for the log folder"
    check_value "the user name" "${RUN_USER}"
    check_value "the home folder" "${RUN_HOME}"
    check_value "the checkout path" "${REPO}"
    check_value "the log folder" "${LOG_DIR}"
    sed -e "s|@LABEL@|${LABEL}|g" \
        -e "s|@USER@|${RUN_USER}|g" \
        -e "s|@HOME@|${RUN_HOME}|g" \
        -e "s|@REPO@|${REPO}|g" \
        -e "s|@LOG_DIR@|${LOG_DIR}|g" \
        "${TEMPLATE}"
}

# Reading the system domain needs no sudo.
loaded() { launchctl print "${TARGET}" >/dev/null 2>&1; }

stop_service() {
    if loaded; then
        say "Stopping ${LABEL} ..."
        ${SUDO} launchctl bootout "${TARGET}" 2>/dev/null || true
        i=0
        while loaded; do                      # bootout returns before the process is gone
            i=$((i + 1))
            [ "${i}" -le 40 ] || die "the service did not stop within 40 seconds"
            sleep 1
        done
    fi
}

health() {
    curl -fsS --max-time 3 "http://127.0.0.1:$(port)/api/health" 2>/dev/null
}

wait_health() {
    i=0
    while [ "${i}" -lt 30 ]; do
        if out=$(health); then
            say "Server answers: ${out}"
            return 0
        fi
        i=$((i + 1))
        sleep 1
    done
    return 1
}

status() {
    need_macos
    if [ -f "${PLIST}" ]; then say "Plist: ${PLIST}"; else say "Plist: not installed"; fi
    if loaded; then
        launchctl print "${TARGET}" | grep -E '^[[:space:]]*(state|pid|last exit code|runs) =' || true
    else
        say "launchd: not loaded"
    fi
    if out=$(health); then say "Server answers: ${out}"; else say "Server: no answer on 127.0.0.1:$(port)"; fi
}

preflight() {
    [ -x "${PYTHON}" ] || die "no virtualenv python at ${PYTHON} (python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt)"
    (cd "${REPO}/src" && ${AS_USER} "${PYTHON}" -c "import fastapi, uvicorn, server.app") \
        || die "the server does not import with ${PYTHON}: install requirements.txt first"
    [ -f "${REPO}/.env" ] || say "Warning: ${REPO}/.env not found (no NEXUS_WEB_PASSWORD: nobody can log in)"
    [ -f "${REPO}/web/dist/index.html" ] || say "Warning: web/dist is not built (cd web && npm ci && npm run build)"
}

install() {
    need_macos
    preflight
    tmp=$(mktemp -t nexus-plist)
    trap 'rm -f "${tmp}"' EXIT
    render > "${tmp}"
    if grep -q '@[A-Z_]*@' "${tmp}"; then die "a placeholder was left in the rendered plist"; fi
    plutil -lint "${tmp}" >/dev/null || die "the rendered plist is not valid"

    stop_service
    # A server started by hand in a terminal holds the port: the daemon would fail and
    # be restarted every 30 seconds.
    if lsof -nP -iTCP:"$(port)" -sTCP:LISTEN >/dev/null 2>&1; then
        die "port $(port) is in use: stop the server running in a terminal (Ctrl+C) and run this again"
    fi

    say "Installing ${PLIST} (user ${RUN_USER}, checkout ${REPO}) ..."
    ${SUDO} install -o root -g wheel -m 644 "${tmp}" "${PLIST}"
    ${SUDO} launchctl enable "${TARGET}"
    ${SUDO} launchctl bootstrap system "${PLIST}"
    if wait_health; then
        say "Installed. It starts at every boot, with nobody logged in."
    else
        say "Installed, but the server has not answered in 30 seconds. Look at:"
        say "  $(log_dir)/server.stderr.log and server.log"
        status
        exit 1
    fi
}

uninstall() {
    need_macos
    stop_service
    if [ -f "${PLIST}" ]; then
        ${SUDO} rm -f "${PLIST}"
        say "Removed ${PLIST}. Data, logs and the checkout are untouched."
    else
        say "Not installed."
    fi
}

service_pid() {
    launchctl print "${TARGET}" 2>/dev/null | sed -n 's/^[[:space:]]*pid = \([0-9]*\).*/\1/p' | head -n 1
}

restart() {
    need_macos
    loaded || die "not installed: run 'install' first"
    old=$(service_pid)
    ${SUDO} launchctl kickstart -k "${TARGET}"
    # The old process may still answer for a moment: wait for a new pid before asking the
    # server, or the health check passed on the server being replaced (gemini.md 2026-12-18).
    i=0
    while [ -n "${old}" ] && [ "$(service_pid)" = "${old}" ] && [ "${i}" -lt 30 ]; do
        i=$((i + 1))
        sleep 1
    done
    wait_health || { say "The server has not answered in 30 seconds."; status; exit 1; }
}

# ---- the local LLM (Ollama) ----------------------------------------------------------------

llm_render() {
    [ -f "${LLM_TEMPLATE}" ] || die "template not found: ${LLM_TEMPLATE}"
    LOG_DIR=$(log_dir) || die "could not ask paths.py for the log folder"
    check_value "the user name" "${RUN_USER}"
    check_value "the home folder" "${RUN_HOME}"
    check_value "the log folder" "${LOG_DIR}"
    sed -e "s|@LABEL@|${LLM_LABEL}|g" \
        -e "s|@USER@|${RUN_USER}|g" \
        -e "s|@HOME@|${RUN_HOME}|g" \
        -e "s|@LOG_DIR@|${LOG_DIR}|g" \
        "${LLM_TEMPLATE}"
}

llm_loaded() { launchctl print "${LLM_TARGET}" >/dev/null 2>&1; }

llm_health() {
    curl -fsS --max-time 3 "${LLM_URL}/api/version" 2>/dev/null
}

llm_stop() {
    if llm_loaded; then
        say "Stopping ${LLM_LABEL} ..."
        ${SUDO} launchctl bootout "${LLM_TARGET}" 2>/dev/null || true
        i=0
        while llm_loaded; do
            i=$((i + 1))
            [ "${i}" -le 40 ] || die "the LLM service did not stop within 40 seconds"
            sleep 1
        done
    fi
}

# brew services starts Ollama at a login only, as a LaunchAgent of the user: the two would fight for the
# port. It is never stopped here -- the user does it, knowingly.
brew_ollama_running() {
    command -v brew >/dev/null 2>&1 || [ -x /opt/homebrew/bin/brew ] || return 1
    BREW=$(command -v brew 2>/dev/null || printf '%s' /opt/homebrew/bin/brew)
    ${AS_USER} "${BREW}" services list 2>/dev/null | awk '$1 == "ollama" && $2 == "started" {found=1} END {exit !found}'
}

llm_install() {
    need_macos
    [ -x "${OLLAMA}" ] || die "Ollama not found at ${OLLAMA} (brew install ollama)"
    if brew_ollama_running; then
        say "Ollama is running under brew services. Stop it first, then run this again:"
        say "  brew services stop ollama"
        exit 1
    fi
    tmp=$(mktemp -t nexus-llm-plist)
    trap 'rm -f "${tmp}"' EXIT
    llm_render > "${tmp}"
    if grep -q '@[A-Z_]*@' "${tmp}"; then die "a placeholder was left in the rendered plist"; fi
    plutil -lint "${tmp}" >/dev/null || die "the rendered plist is not valid"
    llm_stop
    if lsof -nP -iTCP:11434 -sTCP:LISTEN >/dev/null 2>&1; then
        die "port 11434 is in use: stop the Ollama running elsewhere (the menu bar app, 'ollama serve' in a terminal) and run this again"
    fi
    say "Installing ${LLM_PLIST} (user ${RUN_USER}) ..."
    ${SUDO} install -o root -g wheel -m 644 "${tmp}" "${LLM_PLIST}"
    ${SUDO} launchctl enable "${LLM_TARGET}"
    ${SUDO} launchctl bootstrap system "${LLM_PLIST}"
    i=0
    while [ "${i}" -lt 30 ]; do
        if out=$(llm_health); then
            say "Ollama answers: ${out}"
            say "Installed. It starts at every boot, with nobody logged in, on 127.0.0.1:11434 only."
            say "Next: .venv/bin/python tools/llm_check.py"
            return 0
        fi
        i=$((i + 1))
        sleep 1
    done
    say "Installed, but Ollama has not answered in 30 seconds. Look at $(log_dir)/llm.log"
    llm_status
    exit 1
}

llm_uninstall() {
    need_macos
    llm_stop
    if [ -f "${LLM_PLIST}" ]; then
        ${SUDO} rm -f "${LLM_PLIST}"
        say "Removed ${LLM_PLIST}. The models in ${RUN_HOME}/.ollama are untouched."
    else
        say "Not installed."
    fi
}

llm_status() {
    need_macos
    if [ -f "${LLM_PLIST}" ]; then say "Plist: ${LLM_PLIST}"; else say "Plist: not installed"; fi
    if llm_loaded; then
        launchctl print "${LLM_TARGET}" | grep -E '^[[:space:]]*(state|pid|last exit code|runs) =' || true
    else
        say "launchd: not loaded"
    fi
    if brew_ollama_running; then say "Warning: Ollama also runs under brew services (brew services stop ollama)"; fi
    if out=$(llm_health); then say "Ollama answers: ${out}"; else say "Ollama: no answer on 127.0.0.1:11434"; fi
}

case "${1:-}" in
    install) install ;;
    uninstall) uninstall ;;
    status) status ;;
    restart) restart ;;
    render) render ;;
    llm-install) llm_install ;;
    llm-uninstall) llm_uninstall ;;
    llm-status) llm_status ;;
    llm-render) llm_render ;;
    *) die "usage: install.sh install | uninstall | status | restart | render | llm-install | llm-uninstall | llm-status | llm-render" ;;
esac
