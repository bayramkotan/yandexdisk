"""Walks the Yandex Disk folder once: what takes space, and which copies are left over.

Pure Python and safe to run in a thread; `Scan.cancel()` stops it early.
"""
from __future__ import annotations

import filecmp
import heapq
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {".sync"}

# (kind, pattern over the file name without its extension -> the name it is a copy of)
_PATTERNS = [
    ("repair", re.compile(r"^(?P<base>.+)\.reupload-[0-9a-f]{4}$")),
    ("restored", re.compile(r"^(?P<base>.+) \(restored \d{8}-\d{6}\)$")),
    ("conflict", re.compile(r"^(?P<base>.+?)[ _-]*\((?:conflict(?:ed)? copy|conflict|конфликт)[^)]*\)$", re.I)),
    ("numbered", re.compile(r"^(?P<base>.+?) ?\((?P<n>[2-9]|[1-9]\d)\)$")),
]
KIND_TEXT = {
    "repair": "Temporary name from a repair",
    "restored": "Copy restored by an older version of this app",
    "conflict": "Conflict copy",
    "numbered": "Numbered copy",
}


@dataclass
class Leftover:
    path: str            # relative to the sync folder
    kind: str
    base: str            # the file it looks like a copy of (relative)
    size: int
    mtime: float
    verdict: str = ""    # identical | different | alone

    @property
    def text(self) -> str:
        return {"identical": "Same content as the original", "different": "Differs from the original",
                "alone": "The original is not there"}.get(self.verdict, "")


def classify(name: str) -> tuple[str, str] | None:
    """(kind, original name) when the file name looks like a leftover copy."""
    stem, ext = os.path.splitext(name)
    for kind, rx in _PATTERNS:
        m = rx.match(stem)
        if m:
            return kind, m.group("base") + ext
    return None


@dataclass
class Scan:
    root: str
    sizes: dict[str, int] = field(default_factory=dict)       # folder (relative, "" = root) -> bytes below it
    counts: dict[str, int] = field(default_factory=dict)      # folder -> files below it
    children: dict[str, list[str]] = field(default_factory=dict)
    own_files: dict[str, int] = field(default_factory=dict)   # folder -> bytes of files directly in it
    largest: list[tuple[int, str, float]] = field(default_factory=list)   # (size, rel, mtime), biggest first
    leftovers: list[Leftover] = field(default_factory=list)
    files: int = 0
    folders: int = 0
    errors: int = 0
    seconds: float = 0.0
    done: bool = False
    _cancel: bool = False
    top_n: int = 200

    def cancel(self) -> None:
        self._cancel = True

    @property
    def total(self) -> int:
        return self.sizes.get("", 0)

    def run(self) -> "Scan":
        t0 = time.time()
        base = Path(self.root).expanduser()
        heap: list[tuple[int, str, float]] = []
        stack: list[tuple[str, bool]] = [("", False)]
        while stack and not self._cancel:
            rel, visited = stack.pop()
            if visited:                               # children are done: add them up
                size = self.own_files.get(rel, 0)
                count = self.counts.get(rel, 0)
                for c in self.children.get(rel, []):
                    size += self.sizes.get(c, 0)
                    count += self.counts.get(c, 0)
                self.sizes[rel], self.counts[rel] = size, count
                continue
            stack.append((rel, True))
            names: dict[str, tuple[int, float]] = {}
            kids: list[str] = []
            try:
                with os.scandir(base / rel) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                if not rel and e.name in SKIP_DIRS:
                                    continue
                                kids.append(os.path.join(rel, e.name))
                            elif e.is_file(follow_symlinks=False):
                                st = e.stat(follow_symlinks=False)
                                names[e.name] = (st.st_size, st.st_mtime)
                        except OSError:
                            self.errors += 1
            except OSError:
                self.errors += 1
                continue
            self.folders += 1
            self.children[rel] = kids
            self.own_files[rel] = sum(s for s, _ in names.values())
            self.counts[rel] = len(names)
            self.files += len(names)
            for name, (size, mtime) in names.items():
                item = (size, os.path.join(rel, name), mtime)
                if len(heap) < self.top_n:
                    heapq.heappush(heap, item)
                elif size > heap[0][0]:
                    heapq.heapreplace(heap, item)
                found = classify(name)
                if found:
                    kind, original = found
                    if kind == "numbered" and original not in names:
                        continue                      # "Report (2).pdf" with no "Report.pdf" is just a name
                    lo = Leftover(os.path.join(rel, name), kind, os.path.join(rel, original), size, mtime)
                    if original in names:
                        same = False
                        if names[original][0] == size:
                            try:
                                same = filecmp.cmp(base / lo.path, base / lo.base, shallow=False)
                            except OSError:
                                self.errors += 1
                        lo.verdict = "identical" if same else "different"
                    else:
                        lo.verdict = "alone"
                    self.leftovers.append(lo)
            for k in kids:
                stack.append((k, False))
        self.largest = sorted(heap, reverse=True)
        self.leftovers.sort(key=lambda lo: (lo.kind, lo.path))
        self.seconds = time.time() - t0
        self.done = not self._cancel
        return self

    def rows(self, rel: str = "") -> list[tuple[str, str, int, int, bool]]:
        """What is inside a folder: (name, relative path, bytes, files, is folder), biggest first."""
        out = [(os.path.basename(c), c, self.sizes.get(c, 0), self.counts.get(c, 0), True)
               for c in self.children.get(rel, [])]
        own = self.own_files.get(rel, 0)
        if own:
            n = self.counts.get(rel, 0) - sum(self.counts.get(c, 0) for c in self.children.get(rel, []))
            out.append(("Files in this folder", rel, own, n, False))
        return sorted(out, key=lambda r: -r[2])
