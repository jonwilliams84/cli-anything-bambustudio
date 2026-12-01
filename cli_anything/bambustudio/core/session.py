"""REPL session state: the open project and an undo/redo history of its bytes.

One-shot CLI calls are stateless (each mutation rewrites the 3MF in place or to
``-o``). The REPL keeps the open project path and snapshots the file before
every mutating command so ``undo`` / ``redo`` restore exact bytes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

MAX_HISTORY = 50


@dataclass
class Session:
    project: str | None = None
    undo_stack: list[tuple[str, bytes]] = field(default_factory=list)
    redo_stack: list[tuple[str, bytes]] = field(default_factory=list)

    def open(self, path: str) -> str:
        p = os.path.abspath(path)
        if not os.path.isfile(p):
            raise FileNotFoundError(p)
        self.project = p
        self.undo_stack.clear()
        self.redo_stack.clear()
        return p

    def snapshot(self, path: str | None = None) -> None:
        p = path or self.project
        if not p or not os.path.isfile(p):
            return
        with open(p, "rb") as fh:
            self.undo_stack.append((p, fh.read()))
        del self.undo_stack[:-MAX_HISTORY]
        self.redo_stack.clear()

    def _swap(self, src: list, dst: list) -> str:
        if not src:
            raise IndexError("nothing to undo" if src is self.undo_stack else "nothing to redo")
        path, data = src.pop()
        with open(path, "rb") as fh:
            dst.append((path, fh.read()))
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def undo(self) -> str:
        return self._swap(self.undo_stack, self.redo_stack)

    def redo(self) -> str:
        return self._swap(self.redo_stack, self.undo_stack)
