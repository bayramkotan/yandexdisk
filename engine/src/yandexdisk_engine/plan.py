"""Decides what has to happen. Pure logic: three pictures in, a list of actions out.

local   what is in the folder on this computer now
remote  what is in the folder on Yandex Disk now
base    what both looked like when they were last the same

A side changed when it differs from base. When only one side changed, the other follows.
When both changed in different ways, both versions are kept. A change always beats a
deletion. Without a base (the first sync) nothing is ever deleted.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .store import Entry

MKDIR_REMOTE, MKDIR_LOCAL = "mkdir-remote", "mkdir-local"
UPLOAD, DOWNLOAD, CONFLICT, REPLACE = "upload", "download", "conflict", "replace"
MOVE_REMOTE, MOVE_LOCAL = "move-remote", "move-local"
DELETE_REMOTE, DELETE_LOCAL = "delete-remote", "delete-local"
RMDIR_REMOTE, RMDIR_LOCAL = "rmdir-remote", "rmdir-local"

ORDER = [MKDIR_REMOTE, MKDIR_LOCAL, MOVE_REMOTE, MOVE_LOCAL, CONFLICT, REPLACE, DOWNLOAD, UPLOAD, DELETE_REMOTE,
         DELETE_LOCAL, RMDIR_REMOTE, RMDIR_LOCAL]


@dataclass
class Action:
    do: str
    path: str
    local: Entry | None = None        # what the action expects to find on this computer
    remote: Entry | None = None       # what it expects to find on Yandex Disk
    src: str = ""                     # for moves: the old path


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    same: list[tuple[str, Entry]] = field(default_factory=list)      # equal on both sides
    forget: list[str] = field(default_factory=list)                  # gone on both sides
    clashes: list[str] = field(default_factory=list)                 # a file here, a folder there

    def deletes(self) -> list[Action]:
        return [a for a in self.actions if a.do in (DELETE_REMOTE, DELETE_LOCAL)]


def _under(path: str, roots: set[str]) -> bool:
    if path in roots:
        return True
    i = path.rfind("/")
    while i > 0:
        if path[:i] in roots:
            return True
        i = path.rfind("/", 0, i)
    return False


def make(local: dict[str, Entry], remote: dict[str, Entry], base: dict[str, Entry],
         skip: set[str] = frozenset(), hidden: set[str] = frozenset(), newest: bool = False) -> Plan:
    """`skip`: paths that could not be read on one side. They and everything below them are left alone.
    `hidden`: things that are not synced; the folders they are in must not disappear.
    `newest`: a file that differs at the very first sync is taken from the side that changed it last
    (the other version goes to the local trash) instead of keeping both next to each other."""
    out = Plan()
    clashes = {p for p in local.keys() & remote.keys() if local[p].kind != remote[p].kind}
    out.clashes = sorted(clashes)
    blocked = set(skip) | clashes
    acts: dict[str, Action] = {}
    dirs_gone: dict[str, Action] = {}
    for p in sorted(local.keys() | remote.keys() | base.keys()):
        if blocked and _under(p, blocked):
            continue
        loc, rem, was = local.get(p), remote.get(p), base.get(p)
        if loc is None and rem is None:
            out.forget.append(p)
            continue
        if was is not None and was.kind != (loc or rem).kind:
            was = None
        if (loc or rem).kind == "dir":
            if loc and rem:
                out.same.append((p, Entry("dir")))
            elif loc:
                if was:
                    dirs_gone[p] = Action(RMDIR_LOCAL, p)
                else:
                    acts[p] = Action(MKDIR_REMOTE, p)
            else:
                if was:
                    dirs_gone[p] = Action(RMDIR_REMOTE, p)
                else:
                    acts[p] = Action(MKDIR_LOCAL, p)
            continue
        if loc and rem:
            if loc.md5 == rem.md5:
                out.same.append((p, Entry("file", loc.md5, loc.size)))
                continue
            here = was is None or loc.md5 != was.md5
            there = was is None or rem.md5 != was.md5
            do = CONFLICT if here and there else UPLOAD if here else DOWNLOAD
            if do == CONFLICT and was is None and newest and loc.mtime and rem.mtime:
                do = REPLACE if loc.mtime > rem.mtime else DOWNLOAD
        elif loc:
            do = DELETE_LOCAL if was and loc.md5 == was.md5 else UPLOAD
        else:
            do = DELETE_REMOTE if was and rem.md5 == was.md5 else DOWNLOAD
        acts[p] = Action(do, p, loc, rem)

    _pair_moves(acts, DELETE_REMOTE, UPLOAD, MOVE_REMOTE)
    _pair_moves(acts, DELETE_LOCAL, DOWNLOAD, MOVE_LOCAL)

    # a folder that still holds something stays, and comes back on the side where it is gone
    alive: set[str] = set()
    going = {a.path for a in acts.values() if a.do in (DELETE_REMOTE, DELETE_LOCAL)}
    going |= {a.src for a in acts.values() if a.src} | set(dirs_gone)
    for p in ((local.keys() | remote.keys()) - going) | set(hidden):
        while "/" in p:
            p = p.rsplit("/", 1)[0]
            alive.add(p)
    for p, a in dirs_gone.items():
        if p in alive:
            a = Action(MKDIR_REMOTE if a.do == RMDIR_LOCAL else MKDIR_LOCAL, p)
        acts[p] = a

    def key(a: Action):
        depth = a.path.count("/")
        if a.do in (RMDIR_REMOTE, RMDIR_LOCAL):
            depth = -depth                        # deepest first
        size = (a.local or a.remote or Entry("dir")).size
        return ORDER.index(a.do), depth, size, a.path
    out.actions = sorted(acts.values(), key=key)
    return out


def _pair_moves(acts: dict[str, Action], gone: str, new: str, move: str) -> None:
    """A file that vanished in one place and showed up with the same content in another was moved."""
    side = "remote" if gone == DELETE_REMOTE else "local"
    by_md5: dict[tuple, list[Action]] = {}
    for a in acts.values():
        if a.do == gone:
            e = getattr(a, side)
            by_md5.setdefault((e.md5, e.size), []).append(a)
    for a in list(acts.values()):
        e = a.local if new == UPLOAD else a.remote
        if a.do != new or getattr(a, side) is not None or not e.size:
            continue
        old = by_md5.get((e.md5, e.size))
        if old:
            src = old.pop(0)
            del acts[src.path]
            acts[a.path] = Action(move, a.path, a.local or src.local, a.remote or src.remote, src=src.path)
