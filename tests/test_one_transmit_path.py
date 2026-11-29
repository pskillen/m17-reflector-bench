"""Repo hard rule 3: one transmit path. An AST walk of the package finds every socket write and socket opening.

``sendto`` may appear only in the client link's control send (LSTN/CONN/PONG/DISC) and in the guard's one stream
write; datagram endpoints are opened only by the client link, and the only raw socket is the HTTP listener. Every other
way to put bytes on a socket (``send``, ``sendall``, ``sendmsg``, the event loop's ``sock_*`` calls, ``os.write``, a
``getattr`` that fetches one of them by name, ``get_extra_info`` that hands out the raw socket, a new connection) is
refused wherever it appears. The allow-list grows when a new listener is added on purpose (a later release, the
reflector listener), never to make this pass.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "m17bench"

# Method names that write to, open or expose a socket, wherever they are called.
WATCHED = frozenset(
    {
        "sendto",
        "sendmsg",
        "sendall",
        "send",
        "send_bytes",
        "sock_sendto",
        "sock_sendall",
        "sock_sendfile",
        "sock_connect",
        "sendfile",
        "connect",
        "create_datagram_endpoint",
        "create_connection",
        "create_unix_connection",
        "open_connection",
        "open_unix_connection",
        "get_extra_info",
    }
)
OS_WRITES = frozenset({"write", "writev", "sendfile", "pwrite"})

ALLOWED = {
    ("sendto", "links/client.py", "ClientLink._send_control"),
    ("sendto", "tx/guard.py", "Guard._write"),
    ("create_datagram_endpoint", "links/client.py", "ClientLink._open"),
    ("socket.socket", "cli/serve.py", "_listen"),
}

# The link's raw transport leaves the link only through ``_tx_endpoint``, and only the guard reads ``Target.endpoint``.
ENDPOINT_ATTRS = frozenset({"_tx_endpoint", "endpoint"})
ENDPOINT_FILES = {
    "daemon.py": "LinkRuntime.target hands it to the guard",
    "tx/guard.py": "Target and Guard",
}


def _is_the_sender(node: ast.expr) -> bool:
    """``sender.send(...)`` or ``self.sender.send(...)``: the guarded ``Sender`` class, not a socket."""
    return (isinstance(node, ast.Name) and node.id == "sender") or (
        isinstance(node, ast.Attribute) and node.attr == "sender"
    )


class _Finder(ast.NodeVisitor):
    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.scope: list[tuple[str, bool]] = []  # (name, is a function)
        self.found: set[tuple[str, str, str]] = set()
        self.endpoint_refs: set[str] = set()
        self.socket_modules: set[str] = set()  # names the socket module is imported as
        self.socket_names: set[str] = set()  # names the socket class is imported as

    def _scoped(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append((node.name, not isinstance(node, ast.ClassDef)))
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _scoped

    def _add(self, name: str) -> None:
        self.found.add((name, self.rel, self._qualname()))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "socket":
                self.socket_modules.add(alias.asname or "socket")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "socket":
            for alias in node.names:
                if alias.name in ("socket", "create_connection", "fromfd", "socketpair"):
                    self.socket_names.add(alias.asname or alias.name)
        elif node.module == "os":
            for alias in node.names:
                if alias.name in OS_WRITES:
                    self._add(f"os.{alias.name}")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in ENDPOINT_ATTRS:
            self.endpoint_refs.add(node.attr)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr in WATCHED:
                if not (func.attr == "send" and _is_the_sender(func.value)):
                    self._add(func.attr)
            elif isinstance(func.value, ast.Name):
                if func.value.id in self.socket_modules | {"socket"} and func.attr in (
                    "socket",
                    "fromfd",
                    "socketpair",
                ):
                    self._add("socket.socket")
                elif func.value.id == "os" and func.attr in OS_WRITES:
                    self._add(f"os.{func.attr}")
        elif isinstance(func, ast.Name):
            if func.id in self.socket_names:
                self._add("socket.socket")
            elif func.id == "getattr" and len(node.args) >= 2:
                name = node.args[1]
                if not isinstance(name, ast.Constant):
                    self._add("getattr(dynamic)")  # an attribute fetched by a computed name can be anything
                elif name.value in WATCHED | ENDPOINT_ATTRS:
                    self._add(f"getattr({name.value})")
            elif func.id in OS_WRITES - {"write"}:
                self._add(func.id)
        self.generic_visit(node)

    def _qualname(self) -> str:
        """Classes down to the first function; a helper nested in a function reports that function."""
        names = []
        for name, is_func in self.scope:
            names.append(name)
            if is_func:
                break
        return ".".join(names) or "<module>"


def _finder(source: str, rel: str) -> _Finder:
    finder = _Finder(rel)
    finder.visit(ast.parse(source, filename=rel))
    return finder


def _all() -> list[_Finder]:
    return [
        _finder(path.read_text(encoding="utf-8"), path.relative_to(SRC).as_posix())
        for path in sorted(SRC.rglob("*.py"))
    ]


def _calls() -> set[tuple[str, str, str]]:
    return {hit for finder in _all() for hit in finder.found}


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


def test_the_raw_transport_is_referenced_only_by_the_link_the_daemon_and_the_guard() -> None:
    outside = {f.rel: sorted(f.endpoint_refs) for f in _all() if f.endpoint_refs and f.rel not in ENDPOINT_FILES}
    assert not outside, f"repo hard rule 3: the link's transport is reached outside the guard's path: {outside}"
    assert {f.rel for f in _all() if f.endpoint_refs} == set(ENDPOINT_FILES), "update ENDPOINT_FILES"


PLANTED = {
    "sendto": "def go(t, p):\n    t.sendto(b'M17 ', p)\n",
    "sendmsg": "def go(s):\n    s.sendmsg([b'M17 '])\n",
    "sendall": "def go(s):\n    s.sendall(b'M17 ')\n",
    "send": "def go(s):\n    s.send(b'M17 ')\n",
    "sock_sendto": "async def go(loop, s, p):\n    await loop.sock_sendto(s, b'M17 ', p)\n",
    "sock_sendall": "async def go(loop, s):\n    await loop.sock_sendall(s, b'M17 ')\n",
    "os.write": "import os\n\n\ndef go(fd):\n    os.write(fd, b'M17 ')\n",
    "os.write (from os import)": "from os import write\n\n\ndef go(fd):\n    write(fd, b'M17 ')\n",
    "getattr(sendto)": "def go(t, p):\n    getattr(t, 'sendto')(b'M17 ', p)\n",
    "getattr(dynamic)": "def go(t, name):\n    getattr(t, name)(b'M17 ')\n",
    "get_extra_info": "def go(t):\n    t.get_extra_info('socket').send(b'M17 ')\n",
    "create_connection": "async def go(loop):\n    await loop.create_connection(object, 'h', 1)\n",
    "socket.socket (aliased)": "import socket as so\n\n\ndef go():\n    so.socket()\n",
    "socket.socket (from import)": "from socket import socket\n\n\ndef go():\n    socket()\n",
}


def test_the_walk_sees_a_stray_send() -> None:
    finder = _finder(
        "class X:\n    def go(self, t):\n        def inner():\n            t.sendto(b'M17 ', p)\n", "stray.py"
    )
    assert finder.found == {("sendto", "stray.py", "X.go")}


def test_the_walk_sees_every_other_way_to_write_a_socket() -> None:
    for name, source in PLANTED.items():
        found = {hit[0] for hit in _finder(source, "stray.py").found}
        expected = name.split(" (")[0]
        assert expected in found, f"the walk misses a planted {name}: it found {sorted(found)}"
        assert _finder(source, "stray.py").found - ALLOWED, name


def test_the_walk_allows_only_the_two_sendto_sites() -> None:
    assert {hit for hit in ALLOWED if hit[0] == "sendto"} == {
        ("sendto", "links/client.py", "ClientLink._send_control"),
        ("sendto", "tx/guard.py", "Guard._write"),
    }


def test_a_planted_endpoint_reference_is_seen() -> None:
    finder = _finder("def go(link):\n    return link._tx_endpoint()\n", "tx/sender.py")
    assert finder.endpoint_refs == {"_tx_endpoint"}
    assert "tx/sender.py" not in ENDPOINT_FILES
