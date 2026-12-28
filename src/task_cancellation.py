from __future__ import annotations

import os
import signal
import subprocess
import threading


class TaskCancelled(Exception):
    pass


class TaskCancellation:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._processes: set[subprocess.Popen] = set()

    def check(self) -> None:
        if self._event.is_set():
            raise TaskCancelled()

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def cancel(self) -> None:
        with self._lock:
            self._event.set()
            for process in self._processes:
                self._kill(process)

    def run(self, command: list[str], *, input: bytes | None = None, timeout: int) -> subprocess.CompletedProcess:
        with self._lock:
            self.check()
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
            )
            self._processes.add(process)
        try:
            stdout, stderr = process.communicate(input=input, timeout=timeout)
            self.check()
            return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        except BaseException:
            if process.returncode is None:
                self._kill(process)
                process.communicate()
            raise
        finally:
            with self._lock:
                self._processes.discard(process)
