#!/bin/sh
# deploy/macos/deploy.sh — update the Mac mini server to the newest commit of its branch
# (roadmap 4-1). Run it as your own user:
#
#   deploy/macos/deploy.sh            pull, install requirements, build the web page, restart
#   deploy/macos/deploy.sh --test     the same, with the server's test run before the restart
#                                     (pytest, TESTING.md 1; needs requirements-dev.txt)
#
# It stops at the first step that fails and goes back to the version it started from: the
# checkout, the requirements and the page (code review/codex.md 2026-12-22 R07). Before the
# restart the running server is not touched; when the new server does not answer, the old
# version is started again. The exit code is the failed step's, never 0. Going back leaves
# the data folder (portfolio.db, dart.db, .env) as it is, and a file edited by hand in the
# checkout is never overwritten: git refuses, and the script says what to do.
# The page is built into web/dist.new and put in place only after the tests (with --test),
# just before the restart, so a failed build or test never leaves the running server with a
# new page (code review/codex.md 2026-12-18). The restart is install.sh restart: it waits
# for the new process to answer and fails otherwise. sudo is asked for the restart only.
set -eu

LABEL="com.nexus-trading.server"
TARGET="system/${LABEL}"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
REPO=$(cd "${SCRIPT_DIR}/../.." && pwd -P)
PYTHON="${REPO}/.venv/bin/python"
RUN_TESTS=0
STAGE=""            # how far it got: "" nothing changed, pulled, page (being swapped), restart, done

say() { printf '\n== %s\n' "$*"; }
die() { printf 'deploy.sh: %s\n' "$*" >&2; exit 1; }

restore_page() {
    # The page from before the swap; nothing when there was none.
    [ -d web/dist.old ] || return 0
    rm -rf web/dist.new
    if [ -d web/dist ]; then mv web/dist web/dist.new || return 1; fi
    mv web/dist.old web/dist
}

roll_back() {
    # The EXIT trap: after a failure at any step, or Ctrl+C.
    code=$?
    trap - EXIT
    trap '' INT TERM HUP          # not left half-way
    set +e
    if [ "${STAGE}" = "done" ] || [ -z "${STAGE}" ]; then exit "${code}"; fi
    [ "${code}" -ne 0 ] || code=1
    after=$(git rev-parse HEAD)
    if [ "${before}" = "${after}" ]; then
        # The same source: nothing older to start. Only a page lost between the two moves is put back.
        if [ ! -d web/dist ]; then restore_page; fi
        printf '\ndeploy.sh: failed. No new commit was taken, so there is no older version to go back to.\n' >&2
        [ "${STAGE}" != "restart" ] || printf 'See deploy/macos/install.sh status and server.stderr.log.\n' >&2
        exit "${code}"
    fi
    say "failed: going back to $(git rev-parse --short "${before}")" >&2
    # --keep: like --hard, but it refuses instead of overwriting a file edited by hand.
    if ! git reset --quiet --keep "${before}"; then
        if [ ! -d web/dist ]; then restore_page; fi
        printf 'deploy.sh: the checkout could not go back and stays at %s. Put the edited files aside, then:\n' \
            "$(git rev-parse --short "${after}")" >&2
        printf '  git reset --keep %s\n  .venv/bin/python -m pip install -r requirements.txt\n' "${before}" >&2
        case "${STAGE}" in
            page|restart) [ ! -d web/dist.old ] || printf '  rm -rf web/dist && mv web/dist.old web/dist\n' >&2 ;;
        esac
        [ "${STAGE}" != "restart" ] || printf '  deploy/macos/install.sh restart\n' >&2
        exit "${code}"
    fi
    whole=1
    if ! git diff --quiet "${before}" "${after}" -- requirements.txt; then
        "${PYTHON}" -m pip install --quiet --disable-pip-version-check -r requirements.txt || {
            whole=0
            printf 'deploy.sh: the old requirements could not be installed: .venv/bin/python -m pip install -r requirements.txt\n' >&2
        }
    fi
    case "${STAGE}" in
        page|restart) restore_page || { whole=0; printf 'deploy.sh: the old page is in web/dist.old; it could not be moved back\n' >&2; } ;;
    esac
    if [ "${STAGE}" = "restart" ] && ! "${SCRIPT_DIR}/install.sh" restart; then
        whole=0
        printf 'deploy.sh: the old version was put back but does not answer: deploy/macos/install.sh status, server.stderr.log\n' >&2
    fi
    if [ "${whole}" -eq 1 ]; then
        printf '\ndeploy.sh: NOT deployed. %s is back; %s was not kept.\n' \
            "$(git rev-parse --short "${before}")" "$(git rev-parse --short "${after}")" >&2
    fi
    exit "${code}"
}

case "${1:-}" in
    "") ;;
    --test) RUN_TESTS=1 ;;
    *) die "usage: deploy.sh [--test]" ;;
esac

[ "$(id -u)" -ne 0 ] || die "run it as your own user, not with sudo (files in the checkout would become root's)"
[ -x "${PYTHON}" ] || die "no virtualenv python at ${PYTHON}"
command -v npm >/dev/null 2>&1 || die "npm not found on PATH"

cd "${REPO}"
# A run killed between the two moves of the page left the old one aside: it is the page.
if [ ! -d web/dist ] && [ -d web/dist.old ]; then mv web/dist.old web/dist; fi
before=$(git rev-parse HEAD)
trap roll_back EXIT
trap 'exit 130' INT TERM HUP
STAGE="pulled"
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
STAGE="page"
if [ -d web/dist ]; then mv web/dist web/dist.old; fi
mv web/dist.new web/dist

say "restart"
if launchctl print "${TARGET}" >/dev/null 2>&1; then
    STAGE="restart"
    "${SCRIPT_DIR}/install.sh" restart     # exits non-zero when the new server does not answer
    STAGE="done"
    rm -rf web/dist.old
    printf '\nDeployed %s.\n' "$(git rev-parse --short HEAD)"
else
    STAGE="done"
    rm -rf web/dist.old
    printf '\nBuilt %s, but the service is not installed (deploy/macos/install.sh install): nothing restarted.\n' \
        "$(git rev-parse --short HEAD)"
    exit 2
fi
