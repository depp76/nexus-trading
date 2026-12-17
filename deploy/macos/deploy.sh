#!/bin/sh
# deploy/macos/deploy.sh — update the Mac mini server to the newest commit of its branch
# (roadmap 4-1). Run it as your own user:
#
#   deploy/macos/deploy.sh            pull, install requirements, build the web page, restart
#   deploy/macos/deploy.sh --test     the same, with the server's test run before the restart
#                                     (pytest -m "not ui", TESTING.md 1; needs requirements-dev.txt)
#
# It stops at the first step that fails, before the restart: the running server keeps
# serving the old Python code. A failed web build can leave web/dist half-made -- run
# the script again. sudo is asked for the restart only.
set -eu

LABEL="com.nexus-trading.server"
TARGET="system/${LABEL}"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
REPO=$(cd "${SCRIPT_DIR}/../.." && pwd -P)
PYTHON="${REPO}/.venv/bin/python"
RUN_TESTS=0

say() { printf '\n== %s\n' "$*"; }
die() { printf 'deploy.sh: %s\n' "$*" >&2; exit 1; }

case "${1:-}" in
    "") ;;
    --test) RUN_TESTS=1 ;;
    *) die "usage: deploy.sh [--test]" ;;
esac

[ "$(id -u)" -ne 0 ] || die "run it as your own user, not with sudo (files in the checkout would become root's)"
[ -x "${PYTHON}" ] || die "no virtualenv python at ${PYTHON}"
command -v npm >/dev/null 2>&1 || die "npm not found on PATH"

cd "${REPO}"
before=$(git rev-parse HEAD)
say "git pull --ff-only ($(git rev-parse --abbrev-ref HEAD))"
git pull --ff-only
after=$(git rev-parse HEAD)
if [ "${before}" = "${after}" ]; then
    printf 'Already up to date (%s); rebuilding and restarting anyway.\n' "$(git rev-parse --short HEAD)"
else
    git --no-pager log --oneline "${before}..${after}"
fi

say "pip install -r requirements.txt"
"${PYTHON}" -m pip install --quiet --disable-pip-version-check -r requirements.txt

say "npm ci && npm run build (web/)"
(cd web && npm ci && npm run build)

if [ "${RUN_TESTS}" -eq 1 ]; then
    say "pytest -m \"not ui\""
    "${PYTHON}" -m pytest src/tests -q -m "not ui"
fi

say "restart"
if launchctl print "${TARGET}" >/dev/null 2>&1; then
    sudo launchctl kickstart -k "${TARGET}"
    "${SCRIPT_DIR}/install.sh" status
else
    printf 'The service is not installed (deploy/macos/install.sh install); nothing restarted.\n'
fi
printf '\nDeployed %s.\n' "$(git rev-parse --short HEAD)"
