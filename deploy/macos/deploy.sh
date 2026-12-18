#!/bin/sh
# deploy/macos/deploy.sh — update the Mac mini server to the newest commit of its branch
# (roadmap 4-1). Run it as your own user:
#
#   deploy/macos/deploy.sh            pull, install requirements, build the web page, restart
#   deploy/macos/deploy.sh --test     the same, with the server's test run before the restart
#                                     (pytest, TESTING.md 1; needs requirements-dev.txt)
#
# It stops at the first step that fails, before the restart: the running server keeps
# serving the old code and the old page. The page is built into web/dist.new and put in
# place only after the tests (with --test), just before the restart, so a failed build or
# test never leaves the running server with a new page (code review/codex.md 2026-12-18).
# The restart is install.sh restart: it waits for the new process to answer and fails
# otherwise. sudo is asked for the restart only.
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

say "npm ci && npm run build (web/ -> web/dist.new)"
rm -rf web/dist.new
(cd web && npm ci && npm run build -- --outDir dist.new --emptyOutDir)

if [ "${RUN_TESTS}" -eq 1 ]; then
    say "pytest"
    "${PYTHON}" -m pytest src/tests -q
fi

say "web/dist.new -> web/dist"
rm -rf web/dist.old
if [ -d web/dist ]; then mv web/dist web/dist.old; fi
mv web/dist.new web/dist

say "restart"
if launchctl print "${TARGET}" >/dev/null 2>&1; then
    "${SCRIPT_DIR}/install.sh" restart     # exits non-zero when the new server does not answer
    rm -rf web/dist.old
    printf '\nDeployed %s.\n' "$(git rev-parse --short HEAD)"
else
    rm -rf web/dist.old
    printf '\nBuilt %s, but the service is not installed (deploy/macos/install.sh install): nothing restarted.\n' \
        "$(git rev-parse --short HEAD)"
    exit 2
fi
