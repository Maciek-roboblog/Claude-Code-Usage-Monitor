"""Bounded, in-memory usage rows for one live monitor."""

import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from claude_monitor.core.models import CostMode, UsageEntry

Signature = Tuple[int, int, int, int, int]
# A missing entry marks a duplicate that was skipped on the original read.
Rows = List[Tuple[Optional[str], Optional[UsageEntry]]]


class FileRows:
    """Collect at most one cache budget while processing a file."""

    def __init__(self, maximum: int) -> None:
        self.maximum = maximum
        self.rows: Optional[Rows] = []

    def add(self, key: Optional[str], entry: Optional[UsageEntry]) -> None:
        if self.rows is None:
            return
        if len(self.rows) >= self.maximum or (key and len(key) > 4096):
            self.rows = None
            return
        if entry is not None:
            # Treat untrusted IDs and project fields strictly as metadata.
            fields = (entry.model, entry.message_id, entry.request_id, entry.project)
            if not all(isinstance(s, str) and len(s) <= 4096 for s in fields):
                self.rows = None
                return
            entry = replace(entry, source={})
        self.rows.append((key, entry))


def signature(path: Path) -> Optional[Signature]:
    """Fail open to a fresh read on a stat error or unreliable file identity."""
    try:
        stat = path.stat()
    except OSError:
        return None
    if not stat.st_ino:
        return None
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class _Snapshot(NamedTuple):
    signature: Signature
    mode: CostMode
    cutoff: Optional[datetime]
    expires: float
    rows: Rows


class UsageFileCache:
    """Reuse only stable files. Never store raw JSON or limit message text."""

    def __init__(
        self, max_files: int = 16384, max_rows: int = 100000, ttl: float = 300
    ) -> None:
        self.max_files = max_files
        self.max_rows = max_rows
        self.ttl = ttl
        self._files: Dict[Path, _Snapshot] = {}
        self._row_count = 0
        self._lock = Lock()

    def retain(self, paths: Iterable[Path]) -> None:
        """Drop removed files and periodically revalidate coarse timestamps."""
        available = set(paths)
        now = time.monotonic()
        with self._lock:
            self._files = {
                path: saved
                for path, saved in self._files.items()
                if path in available and saved.expires > now
            }
            self._row_count = sum(len(saved.rows) for saved in self._files.values())

    def remember(
        self,
        path: Path,
        before: Optional[Signature],
        mode: CostMode,
        cutoff: Optional[datetime],
        rows: Rows,
    ) -> None:
        if before is None or before != signature(path):
            return
        with self._lock:
            previous = self._files.pop(path, None)
            if previous is not None:
                self._row_count -= len(previous.rows)
            if (
                len(self._files) >= self.max_files
                or self._row_count + len(rows) > self.max_rows
            ):
                return
            self._files[path] = _Snapshot(
                before, mode, cutoff, time.monotonic() + self.ttl, rows
            )
            self._row_count += len(rows)

    def replay(
        self,
        path: Path,
        current: Optional[Signature],
        mode: CostMode,
        cutoff: Optional[datetime],
        processed: Set[str],
        source: Dict[str, Any],
    ) -> Optional[List[UsageEntry]]:
        """Reapply time and deduplication in the current discovery order."""
        with self._lock:
            saved = self._files.get(path)
            if saved is not None and current != saved.signature:
                self._row_count -= len(self._files.pop(path).rows)
                return None
        if saved is None or mode != saved.mode:
            return None
        if saved.cutoff is not None and (cutoff is None or cutoff < saved.cutoff):
            return None

        entries: List[UsageEntry] = []
        new_keys: Set[str] = set()
        for key, entry in saved.rows:
            if key and (key in processed or key in new_keys):
                continue
            if entry is None:
                # A former duplicate may now be visible. Re-read the file
                # without leaking any speculative keys into this scan.
                return None
            if cutoff is not None and entry.timestamp < cutoff:
                continue
            if key:
                new_keys.add(key)
            entries.append(replace(entry, source=source))
        processed.update(new_keys)
        return entries
