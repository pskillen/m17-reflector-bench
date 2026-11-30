"""Delayed echo: replay a stream a few seconds after it ends, as an ordinary send through the guard.

``Echo`` never builds a packet or touches a socket (repo hard rule 3): when the delay passes it calls the daemon's
``start_send`` with the stream's voice payloads and ``origin="echo"``, so every interlock applies. It is off at every
daemon start, like arming, and never arms anything.

The rules, each announced as an ``echo`` event ``{type, phase, link, src, sid, reason?, send?}``:

- echo off: nothing happens;
- a source not in ``sources`` (empty: the operator callsign only) is ``skipped``/``not_allowed``. An entry without a
  suffix (``N0CALL``) also allows that call's suffixed forms (``N0CALL H``, ``N0CALL/P``); one with a suffix allows
  only itself;
- a stream we sent ourselves is ``skipped``/``ours``, and so is one whose META text starts ``ECHO `` (an echo of an
  echo, whichever bench made it); one with no voice payloads ``skipped``/``empty``; one longer
  than ``max_s`` ``skipped``/``too_long``;
- otherwise it becomes the one pending echo (``waiting``), due ``delay_s`` after its close. A newer accepted close
  replaces it (``replaced``); the same source keying up again drops it (``dropped``/``new_stream``), as does turning
  echo off (``dropped``/``off``);
- when it is due, ``ours`` and the allow-list are checked again (a send of ours may have been recorded since the close,
  or ``sources`` changed): a stream that fails is ``skipped``;
- when it is due it is sent (``replaying``, with ``send``), then ``sent``, ``refused`` (``reason``: the guard's code,
  e.g. ``disarmed``), ``stopped`` or ``failed`` when its ``send_finished`` arrives. A send refused at once is
  ``refused`` straight away.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from m17bench.config import ConfigError, normalise_echo
from m17bench.protocol.address import base_callsign
from m17bench.protocol.lsd import Lsd, decode_meta
from m17bench.store.clips import payloads_from_stream
from m17bench.streams.analysis import IN_SEQUENCE, SUPERFRAME, classify_packets
from m17bench.streams.assembler import Stream
from m17bench.tx.guard import FRAME_S, Refusal

RECENT = 10
SETTINGS = ("delay_s", "sources", "max_s", "target", "meta")
CHANGEABLE = ("enabled", *SETTINGS)
OUTCOMES = {"done": "sent", "refused": "refused", "stopped": "stopped", "failed": "failed"}


@dataclass
class _Pending:
    link: str
    src: str
    sid: str
    payloads: list[bytes]
    meta: list[bytes]  # one META block per superframe, for ``meta: keep``
    due: float
    stream: Stream
    task: asyncio.Task | None = None

    def event(self) -> dict:
        return {"link": self.link, "src": self.src, "sid": self.sid}


def _is_echo_text(lsd: Lsd) -> bool:
    """Whether the stream's first META block is text starting ``ECHO ``: what an echo's own send carries."""
    try:
        described = decode_meta(lsd.stream_type, lsd.meta)
    except (KeyError, ValueError):
        return False
    return described.get("kind") == "text" and str(described.get("text", "")).upper().startswith("ECHO ")


def superframe_metas(stream: Stream) -> list[bytes]:
    """The stream's META, one block per superframe: the first packet's, then the one at each slot ``% 6 == 0`` (a
    missing or damaged boundary carries the last block over)."""
    by_slot: dict[int, bytes] = {}
    for pc in classify_packets(stream):
        packet = stream.packets[pc.index].packet
        if pc.cls in IN_SEQUENCE and pc.slot is not None and packet.crc_ok:
            by_slot.setdefault(pc.slot, bytes(packet.lsd.meta))
    if not by_slot:
        return [bytes(stream.packets[0].packet.lsd.meta)] if stream.packets else []
    first, last = min(by_slot), max(by_slot)
    blocks = [by_slot[first]]
    for slot in range(first - first % SUPERFRAME + SUPERFRAME, last + 1, SUPERFRAME):
        blocks.append(by_slot.get(slot, blocks[-1]))
    return blocks


def source_allowed(src: str, allowed: set[str]) -> bool:
    """Whether ``src`` is on ``allowed``: an entry without a suffix matches any source with that base call, one with a
    suffix matches exactly."""
    call = src.strip().upper()
    base = base_callsign(call)
    return any(call == entry or (entry == base_callsign(entry) and entry == base) for entry in allowed)


class Echo:
    """The delayed echo controller; see the module docstring.

    ``settings`` is the config's ``echo`` dict, changed in place by ``update``. ``operator`` gives the operator
    callsign, ``is_ours(stream)`` says whether we sent a stream, ``start_send(**kwargs)`` is ``Daemon.start_send``,
    ``publish`` announces an event. ``max_stream_s`` gives ``tx.max_stream_s``, the ceiling for ``max_s``."""

    def __init__(
        self,
        settings: dict,
        *,
        operator: Callable[[], str | None],
        is_ours: Callable[[Stream], bool],
        start_send: Callable[..., Awaitable[dict]],
        publish: Callable[[dict], Any],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        max_stream_s: Callable[[], float] = lambda: 30,
    ) -> None:
        self.settings = settings
        self.enabled = False  # never stored: echo is off at every start
        self._operator = operator
        self._is_ours = is_ours
        self._start_send = start_send
        self._publish = publish
        self._clock = clock
        self._sleep = sleep
        self._max_stream_s = max_stream_s
        self._pending: _Pending | None = None
        self._replaying: dict | None = None  # {send, link, src, sid} of the echo being sent
        self._recent: deque[dict] = deque(maxlen=RECENT)

    # -- state ----------------------------------------------------------------------------------------------------

    def _allowed(self) -> set[str]:
        sources = self.settings.get("sources") or []
        if sources:
            return {s.strip().upper() for s in sources}
        operator = (self._operator() or "").strip().upper()
        return {operator} if operator else set()

    def _is_allowed(self, src: str) -> bool:
        return source_allowed(src, self._allowed())

    def status(self) -> dict:
        if self._replaying is not None:
            state = "replaying"
        elif self._pending is not None:
            state = "waiting"
        else:
            state = "idle"
        pending = None
        if self._pending is not None:
            left = max(0.0, self._pending.due - self._clock())
            pending = {**self._pending.event(), "frames": len(self._pending.payloads), "due_in_s": round(left, 3)}
        return {
            "enabled": self.enabled,
            **{key: self.settings.get(key) for key in SETTINGS},
            "state": state,
            "pending": pending,
            "recent": list(self._recent),
        }

    def _announce(self, phase: str, where: dict, **extra: Any) -> None:
        event = {"type": "echo", "phase": phase, **where, **extra}
        published = self._publish(event)
        event = published if isinstance(published, dict) else event
        if phase not in ("waiting", "replaying"):
            self._recent.appendleft(event)

    def update(self, changes: dict) -> dict:
        """Change ``enabled`` and any of the settings. Raises ``ConfigError`` (a ``ValueError``)
        in plain words, changing nothing. Turning echo off drops the pending echo."""
        unknown = set(changes) - set(CHANGEABLE)
        if unknown:
            raise ConfigError(f"only {', '.join(CHANGEABLE)} can be changed, not {', '.join(sorted(unknown))}")
        enabled = changes.get("enabled", self.enabled)
        if not isinstance(enabled, bool):
            raise ConfigError("enabled must be true or false")
        settings = {k: v for k, v in changes.items() if k != "enabled"}
        new = normalise_echo({**self.settings, **settings}, max_stream_s=self._max_stream_s())
        self.settings.clear()
        self.settings.update(new)
        self.enabled = enabled
        if not enabled:
            self._drop("off")
        return self.status()

    def close(self) -> None:
        """Forget the pending echo without announcing it (the daemon is stopping)."""
        if self._pending is not None and self._pending.task is not None:
            self._pending.task.cancel()
        self._pending = None

    def _drop(self, reason: str) -> None:
        pending, self._pending = self._pending, None
        if pending is None:
            return
        if pending.task is not None:
            pending.task.cancel()
        self._announce("dropped", pending.event(), reason=reason)

    # -- streams --------------------------------------------------------------------------------------------------

    def on_stream_open(self, link_id: str, src: str) -> None:
        """A stream opened on ``link_id``: the pending echo's source keying up again drops it."""
        if self._pending is not None and (src or "").strip().upper() == self._pending.src:
            self._drop("new_stream")

    def on_stream_close(self, link_id: str, stream: Stream) -> None:
        """A received stream closed on ``link_id``: skip it, or make it the pending echo."""
        if not self.enabled or not stream.packets:
            return
        lsd = stream.packets[0].packet.lsd
        src = lsd.src_call.strip().upper()
        where = {"link": link_id, "src": src, "sid": f"{stream.sid & 0xFFFF:04x}"}
        if not self._is_allowed(src):
            self._announce("skipped", where, reason="not_allowed")
            return
        if self._is_ours(stream) or _is_echo_text(lsd):
            self._announce("skipped", where, reason="ours")
            return
        try:
            payloads = payloads_from_stream(stream)
        except ValueError:
            payloads = []
        if not payloads:
            self._announce("skipped", where, reason="empty")
            return
        if len(payloads) * FRAME_S > float(self.settings["max_s"]):
            self._announce("skipped", where, reason="too_long")
            return
        old, self._pending = self._pending, None
        if old is not None:
            if old.task is not None:
                old.task.cancel()
            self._announce("replaced", old.event())
        pending = _Pending(
            link_id,
            src,
            where["sid"],
            payloads,
            superframe_metas(stream),
            self._clock() + float(self.settings["delay_s"]),
            stream,
        )
        self._pending = pending
        self._announce("waiting", where, delay_s=self.settings["delay_s"])
        pending.task = asyncio.get_running_loop().create_task(self._wait(pending), name=f"echo-{pending.sid}")

    async def _wait(self, pending: _Pending) -> None:
        while (left := pending.due - self._clock()) > 0:
            await self._sleep(left)
        if self._pending is not pending:
            return
        self._pending = None
        if not self._is_allowed(pending.src):
            self._announce("skipped", pending.event(), reason="not_allowed")
            return
        if self._is_ours(pending.stream):
            self._announce("skipped", pending.event(), reason="ours")
            return
        await self._fire(pending)

    async def _fire(self, pending: _Pending) -> None:
        if self.settings.get("meta") == "keep":
            meta: dict = {"meta": pending.meta}
        else:
            meta = {"meta_text": f"ECHO {pending.src}"}
        where = pending.event()
        try:
            info = await self._start_send(
                clip=pending.payloads, link=self.settings.get("target") or pending.link, origin="echo", **meta
            )
        except Refusal as exc:
            self._announce("refused", where, reason=exc.code)
            return
        except Exception as exc:  # noqa: BLE001 - a bad link or argument: say so and carry on
            self._announce("failed", where, reason=str(exc) or type(exc).__name__)
            return
        self._replaying = {**where, "send": info["send"]}
        self._announce("replaying", where, send=info["send"])

    def on_send_finished(self, event: dict) -> None:
        """A ``send_finished`` event: the end of the echo being sent, when it is ours."""
        replaying = self._replaying
        if replaying is None or event.get("send") != replaying["send"]:
            return
        self._replaying = None
        where = {k: replaying[k] for k in ("link", "src", "sid")}
        phase = OUTCOMES.get(event.get("outcome"), "failed")
        extra: dict = {"send": replaying["send"]}
        if phase == "refused":
            extra["reason"] = event.get("refusal")
        elif phase in ("stopped", "failed") and event.get("error"):
            extra["reason"] = event["error"]
        self._announce(phase, where, **extra)
