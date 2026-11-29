"""Repo hard rule 3: one transmit path. An AST walk of the package finds every socket write and socket opening.

``sendto`` may appear only in the client link's control send (LSTN/CONN/PONG/DISC) and in the guard's one stream
write; datagram endpoints are opened only by the client link, and the only raw socket is the HTTP listener. The
allow-list grows when a new listener is added on purpose (PR 3, the reflector listener), never to make this pass.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "m17bench"
WATCHED = ("sendto", "sendmsg", "sendall", "create_datagram_endpoint")

ALLOWED = {
    ("sendto", "links/client.py", "ClientLink._send_control"),
    ("sendto", "tx/guard.py", "Guard._write"),
    ("create_datagram_endpoint", "links/client.py", "ClientLink._open"),
    ("socket.socket", "cli/serve.py", "_listen"),
}


class _Finder(ast.NodeVisitor):
    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.scope: list[tuple[str, bool]] = []  # (name, is a function)
        self.found: set[tuple[str, str, str]] = set()

    def _scoped(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append((node.name, not isinstance(node, ast.ClassDef)))
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _scoped

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute):
            name = None
            if func.attr in WATCHED:
                name = func.attr
            elif func.attr == "socket" and isinstance(func.value, ast.Name) and func.value.id == "socket":
                name = "socket.socket"
            if name:
                self.found.add((name, self.rel, self._qualname()))
        self.generic_visit(node)

    def _qualname(self) -> str:
        """Classes down to the first function; a helper nested in a function reports that function."""
        names = []
        for name, is_func in self.scope:
            names.append(name)
            if is_func:
                break
        return ".".join(names) or "<module>"


def _calls() -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for path in sorted(SRC.rglob("*.py")):
        finder = _Finder(path.relative_to(SRC).as_posix())
        finder.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        found |= finder.found
    return found


def test_socket_writes_only_where_allowed() -> None:
    found = _calls()
    extra = found - ALLOWED
    missing = ALLOWED - found
    assert not extra, "repo hard rule 3 (one transmit path): socket write or open outside the allow-list: " + ", ".join(
        f"{name} in src/m17bench/{rel}::{func}" for name, rel, func in sorted(extra)
    )
    assert not missing, "the allow-list names a call that is no longer there (update the test): " + ", ".join(
        f"{name} in src/m17bench/{rel}::{func}" for name, rel, func in sorted(missing)
    )


def test_the_walk_sees_a_stray_send() -> None:
    finder = _Finder("stray.py")
    finder.visit(ast.parse("class X:\n    def go(self, t):\n        def inner():\n            t.sendto(b'M17 ', p)\n"))
    assert finder.found == {("sendto", "stray.py", "X.go")}
