"""OS locks expire when a process exits. SQLite retains the recovery checkpoint."""

import os
from contextlib import contextmanager
from pathlib import Path

from .state import State


@contextmanager
def lease(db: Path, number: int | str):
    path = db.with_name(f"{db.name}.{number}.lease")
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BlockingIOError("Another process owns this task") from None
        yield


def recover(db: Path, state: State):
    for task in state.status(include_chat=True):
        if not task["claimed"]:
            continue
        number = task["issue"]
        # Never take over an older scheduler's positive claim without a checkpoint.
        if number > 0 and not state.files(number):
            continue
        try:
            with lease(db, number if number else "architect"):
                if state.task(number)["claimed"]:
                    state.record(number, "interrupted", release=True, error="Previous process exited")
        except BlockingIOError:
            pass
