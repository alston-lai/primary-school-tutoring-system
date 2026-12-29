from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from .config import SYSTEM_LOG_FILE


class ApplicationLogger:
    def __init__(self, log_file: str | Path | None = None) -> None:
        self.log_file = Path(log_file) if log_file else None
        self.buffer: deque[dict] = deque(maxlen=1000)
        self.lock = threading.Lock()
        self._entry_id = 0
        if self.log_file:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)

    def _format_message(self, message: str, args: tuple[object, ...]) -> str:
        if args:
            try:
                return message % args
            except (TypeError, ValueError):
                return " ".join([message, *(str(arg) for arg in args)])
        return message

    def _write(self, level: str, message: str, *args: object) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds").replace("T", " ", 1)
        text = self._format_message(message, args)
        entry = {
            "timestamp": timestamp,
            "level": level,
            "logger": "xiaoxue-fudao",
            "message": text,
        }
        line = f"[{timestamp}] {level} {text}"
        with self.lock:
            self._entry_id = max(self._entry_id + 1, time.time_ns() // 1_000_000)
            entry["id"] = self._entry_id
            self.buffer.append(entry)
            if self.log_file:
                with self.log_file.open("a", encoding="utf-8") as stream:
                    stream.write(line + "\n")
        print(line, flush=True)

    def get_entries(self, limit: int = 200, level: str | None = None) -> list[dict]:
        with self.lock:
            entries = list(self.buffer)
        if level:
            entries = [entry for entry in entries if entry["level"] == level.upper()]
        return entries[-limit:]

    def debug(self, message: str, *args: object) -> None:
        self._write("DEBUG", message, *args)

    def info(self, message: str, *args: object) -> None:
        self._write("INFO", message, *args)

    def warning(self, message: str, *args: object) -> None:
        self._write("WARNING", message, *args)

    def error(self, message: str, *args: object) -> None:
        self._write("ERROR", message, *args)


application_logger = ApplicationLogger(SYSTEM_LOG_FILE)
