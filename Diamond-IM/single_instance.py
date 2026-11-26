# single_instance.py
"""
Guarantees only one scraper writes the live database at a time.

Two `run.py` processes started by accident will both ingest, both derive state
from their own MatchState, and both append to the same SQLite file and CSVs.
The rows interleave, overs appear to go backwards, and the batsman slots flip
every tick - the board becomes unreadable while every individual component is
working correctly. That is a failure mode worth making impossible rather than
documenting.

The lock is an OS-level file lock held for the process lifetime, so it is
released automatically if the process is killed or crashes. There is no stale
lock file to clean up by hand.
"""

import os
import sys

if sys.platform == "win32":
    import msvcrt

    def _try_lock(fh) -> bool:
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fh) -> None:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _try_lock(fh) -> bool:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fh) -> None:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


class AlreadyRunning(RuntimeError):
    pass


class SingleInstance:
    """Context manager that fails fast if another instance holds the lock."""

    def __init__(self, path: str):
        self.path = path
        self._fh = None

    def acquire(self) -> "SingleInstance":
        # Opened r+ when possible so an existing lock holder's byte 0 is the
        # same byte we contend on.
        mode = "r+" if os.path.exists(self.path) else "w+"
        self._fh = open(self.path, mode, encoding="utf-8")
        self._fh.seek(0)

        if not _try_lock(self._fh):
            self._fh.close()
            self._fh = None
            raise AlreadyRunning(
                "Another Sky-IM scraper is already running and holding "
                f"{os.path.basename(self.path)}.\n"
                "    Two scrapers writing one database interleave their rows and "
                "corrupt the board.\n"
                "    Stop the other one first, or close its terminal window."
            )

        # Record the PID for humans; the lock itself is what enforces exclusion.
        try:
            self._fh.seek(1)
            self._fh.truncate()
            self._fh.write(f" pid={os.getpid()}\n")
            self._fh.flush()
        except OSError:
            pass
        return self

    def release(self) -> None:
        if self._fh is None:
            return
        _unlock(self._fh)
        try:
            self._fh.close()
        except OSError:
            pass
        self._fh = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False
