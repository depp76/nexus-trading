"""ui/thread_owner.py — QThread lifecycle helpers: ThreadOwnerMixin (every tab registers its workers
with it), retire_thread, cancel_thread and the retire-when-idle poll of a replaced window.
Re-exported by ui.common, where they used to live."""
import logging

from PyQt6.QtCore import QTimer, QThread


logger = logging.getLogger(__name__)


def cancel_thread(thread) -> None:
    """Ask a worker to stop at its next check: its own cancel() when it has
    one (TrendFollowingResearchThread, SignalPicksThread) and Qt's
    interruption request, which the loops of KisCashThread and
    AssetTrendThread read (review 2026-12-02: nothing ever requested it). A
    no-op for a worker that checks neither."""
    if isinstance(thread, QThread):
        try:
            thread.requestInterruption()
        except RuntimeError:          # the C++ object is gone
            pass
    cancel = getattr(thread, "cancel", None)
    if callable(cancel):
        try:
            cancel()
        except Exception:  # boundary: an arbitrary thread's cancel()
            logger.debug("thread cancel() failed", exc_info=True)


# How often a window replaced by a language switch checks whether its last
# worker has finished (then it is destroyed).
RETIRE_POLL_MS = 100


def _thread_running(thread) -> bool:
    try:
        return bool(thread.isRunning())
    except RuntimeError:          # the C++ object is gone
        return False


def retire_when_idle(app, old, threads: list) -> None:
    """Hide window `old` now and call its retire() once every thread in
    `threads` has finished (main.switch_language; review_codex.md 2026-11-18
    #2). The window keeps the thread references alive meanwhile and nothing
    waits on the UI thread: a timer polls. `app._nexus_retiring` lists the
    windows still waiting, so quitting the app can stop their workers too
    (MainWindow.closeEvent)."""
    old.hide()
    old._pending_threads = list(threads)
    retiring = getattr(app, "_nexus_retiring", None)
    if retiring is None:
        retiring = app._nexus_retiring = []
    retiring.append(old)
    timer = QTimer(app)

    def check():
        if any(_thread_running(t) for t in old._pending_threads):
            return
        timer.stop()
        timer.deleteLater()
        if old in retiring:
            retiring.remove(old)
        old._pending_threads = []
        old.retire()

    timer.setInterval(RETIRE_POLL_MS)
    timer.timeout.connect(check)
    old._retire_timer = timer
    timer.start()
    check()                       # nothing running: retire at once


def retire_thread(owner, attr_name: str) -> None:
    """Abandon the QThread stored at ``owner.<attr_name>`` so a replacement can
    be started, without letting a still-running one be garbage-collected.

    If the thread is still running, its signals are blocked (so a late result
    cannot touch widgets the caller has moved on from) and the thread object
    is parked in ``owner._zombie_threads``, which collect_threads_to_stop()
    drains at shutdown. The attribute is then cleared. Replaces three
    hand-copied versions of this dance in the Universe and Trading History
    tabs (roadmap 6-2e).

    Uses blockSignals() rather than disconnect(): a wildcard disconnect()
    trips a benign but noisy "QObject::disconnect: wildcard call disconnects
    from destroyed signal" Qt warning when the connection's Python-slot side
    has no named C++ slot; blockSignals() gets the same "no late emissions
    reach the UI" effect without touching the connection list.
    """
    thread = getattr(owner, attr_name, None)
    if thread is None:
        return
    try:
        if thread.isRunning():
            thread.blockSignals(True)
            cancel_thread(thread)   # cooperative: stop the work, not just its signals
            # _thread_running, not t.isRunning(): one dead zombie must not raise
            # here and drop the running `thread` (review_agy C3).
            zombies = [t for t in getattr(owner, "_zombie_threads", []) if _thread_running(t)]
            zombies.append(thread)
            owner._zombie_threads = zombies
    except RuntimeError:
        pass  # underlying C++ object already deleted
    setattr(owner, attr_name, None)


def stale_sender(owner, *attr_names: str) -> bool:
    """True when the slot running on `owner` was invoked by a worker QThread
    that is no longer the one stored at any of ``owner.<attr_names>``.

    retire_thread() blocks a replaced worker's signals, but an emission that
    was already queued for the UI thread is still delivered (review_agy H6),
    so single-worker slots start with ``if stale_sender(self, "_x_thread"):
    return``. Only a QThread sender counts: a direct call (sender() is None)
    or a call made from inside another widget's signal handler is never
    stale."""
    try:
        sender = owner.sender()
    except RuntimeError:
        return False
    if not isinstance(sender, QThread):
        return False
    return all(sender is not getattr(owner, a, None) for a in attr_names)


class ThreadOwnerMixin:
    """Bookkeeping for the QThreads a tab starts, so MainWindow.closeEvent can
    stop every one of them.

    Tabs call ``self._track_thread(thread, attr)`` right after constructing a
    worker: the thread is remembered in ``self._tracked_threads`` (finished
    ones are pruned on each call) and, when ``attr`` is given, the previous
    thread stored under that attribute is retired first (see retire_thread)
    and the new one stored there. ``collect_threads_to_stop()`` returns the
    live tracked threads plus any retired-but-still-running zombies. Before
    this mixin each tab hand-listed its thread attributes in its own
    collect_threads_to_stop(), and two of them (the Universe tab's lightweight
    refresh and AI-filter threads, the History tab's AI-diagnosis thread) had
    been left out.
    """

    def _track_thread(self, thread, attr: str = None):
        if attr is not None:
            retire_thread(self, attr)
            setattr(self, attr, thread)
        tracked = [t for t in getattr(self, "_tracked_threads", []) if not _thread_is_finished(t)]
        tracked.append(thread)
        self._tracked_threads = tracked
        return thread

    def collect_threads_to_stop(self) -> list:
        """Every QThread this widget may still have running, for MainWindow.closeEvent."""
        seen: set = set()
        out = []
        for t in list(getattr(self, "_tracked_threads", [])) + list(getattr(self, "_zombie_threads", [])):
            if id(t) in seen or _thread_is_finished(t):
                continue
            seen.add(id(t))
            out.append(t)
        return out


def _thread_is_finished(thread) -> bool:
    try:
        return bool(thread.isFinished())
    except RuntimeError:   # underlying C++ object already deleted
        return True
