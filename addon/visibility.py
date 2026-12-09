"""Profile visibility writes, one at a time per account, so the newest choice is sent last.

A kept sign-up answer is sent again from the background (poll, retry) while the Friends window
can change the same setting. Both go through Writes. Per account, one request runs at a time, in
the order they were asked for, so an older request never lands after a newer one. A newer write
replaces an automatic one that has not sent its request yet; that one then sends nothing.
"""
from enum import Enum, auto
import threading


class Kind(Enum):
    """Who asked for a write."""

    # The kept sign-up answer: any newer choice replaces it.
    AUTOMATIC = auto()
    # The player chose under Friends: always sent.
    MANUAL = auto()


class Replaced(Exception):
    """An automatic write that a newer one replaced before its request went out."""


class _Write:
    def __init__(self, kind, work, done):
        self.kind, self.work, self.done = kind, work, done
        # Set on the main thread, read by the background task.
        self.replaced = threading.Event()

    def run(self):
        # Runs in the background. A write replaced before it got here sends nothing.
        if self.replaced.is_set():
            raise Replaced()
        return self.work()


class Writes:
    def __init__(self, run):
        # run(work, done): Anki's run_in_background; done gets the future on the main thread.
        self._run = run
        # Account -> its writes in order; the first one is running.
        self._queues = {}

    def add(self, account, kind, work, done):
        """Runs `work` after `account`'s earlier writes; `done` gets its future."""
        queue = self._queues.setdefault(account, [])

        # The newest choice wins over automatic writes that have not sent yet.
        for write in queue:
            if write.kind is Kind.AUTOMATIC:
                write.replaced.set()

        queue.append(_Write(kind, work, done))
        if len(queue) == 1:
            self._start(account)

    def waiting(self, account, kind):
        """Whether `account` has a write of `kind` queued or running."""
        return any(write.kind is kind for write in self._queues.get(account, []))

    def _start(self, account):
        write = self._queues[account][0]

        def finished(future):
            # Start the next write before `done`, so a write `done` adds queues behind it.
            queue = self._queues[account]
            queue.pop(0)
            if queue:
                self._start(account)
            else:
                del self._queues[account]
            write.done(future)

        self._run(write.run, finished)
