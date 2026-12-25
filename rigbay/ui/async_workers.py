"""Shared background QThread lifecycle helpers for Rigbay UI inspectors."""

from __future__ import annotations

from PyQt6.QtCore import QThread

_DETACHED_WORKERS: list[QThread] = []


def _disconnect_worker_signals(worker: QThread) -> None:
    for sig_name in ("finished_entries", "loaded"):
        sig = getattr(worker, sig_name, None)
        if sig is None:
            continue
        try:
            sig.disconnect()
        except (TypeError, RuntimeError):
            pass


def _detach_running_worker(worker: QThread) -> None:
    worker.setParent(None)
    if worker not in _DETACHED_WORKERS:
        _DETACHED_WORKERS.append(worker)

    cleaned = False

    def _cleanup(w: QThread = worker) -> None:
        nonlocal cleaned
        if cleaned:
            return
        cleaned = True
        if w in _DETACHED_WORKERS:
            _DETACHED_WORKERS.remove(w)
        w.deleteLater()

    worker.finished.connect(_cleanup)
    if not worker.isRunning():
        _cleanup()


def _retire_qthread(worker: QThread | None, wait_ms: int = 800) -> None:
    """Cancel and wait on a QThread; if still running, detach from parent so Qt never aborts on destroy."""
    if worker is None:
        return
    _disconnect_worker_signals(worker)
    cancel_fn = getattr(worker, "cancel", None)
    if callable(cancel_fn):
        cancel_fn()
    if worker.isRunning():
        worker.wait(wait_ms)
    if worker.isRunning():
        _detach_running_worker(worker)
    else:
        worker.deleteLater()
