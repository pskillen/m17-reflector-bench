"""The daemon: one process owns every reflector link, records their streams and announces what happens.

``LinkRuntime`` is one link with its assembler and tick task, shared with the foreground ``capture`` command.
``EventHub`` fans events out to subscribers (the API's Server-Sent Events). ``Daemon`` holds the runtimes, the
recording store, the transmit guard and sender, and the config, and saves link and ``tx.public_ok`` changes back to
the config file. While the guard is armed (or a stream is still ending) every running link is in talk mode
(``CONN``); disarmed, links listen. ``Daemon.echo`` hears every received stream open and close and replays the ones it
accepts through ``start_send``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path

from m17bench.codec import available, make_derive
from m17bench.codec.base import Decoder
from m17bench.config import (
    TX_RANGES,
    Config,
    ConfigError,
    check_tx_setting,
    normalise_capture,
    normalise_link,
    save_config,
)
from m17bench.links.base import LinkState, LinkStatus, LinkTimers
from m17bench.links.client import CallsignError, ClientLink, link_callsign
from m17bench.netaddr import is_lan_or_loopback
from m17bench.protocol.address import CLIENT_CALLSIGN_RE
from m17bench.protocol.packets import FN_LAST, StreamPacket, classify
from m17bench.store.clips import ClipError, ClipStore
from m17bench.store.recordings import Derive, Recording, RecordingStore, issue_counts
from m17bench.streams.analysis import analyse, classify_packets
from m17bench.streams.assembler import Arrival, Assembler, Stream
from m17bench.tx.echo import Echo
from m17bench.tx.guard import FRAME_S, Guard, Refusal, Target, TxLimits
from m17bench.tx.sender import Sender, check_payloads, dst_value, meta_blocks, reflector_dst

log = logging.getLogger(__name__)

TICK_S = 0.2
PROGRESS_EVERY_NS = 250_000_000  # at most four stream_progress events per second per stream
QUEUE_SIZE = 256
EVENT_TYPES = frozenset(
    {
        "link_status",
        "stream_open",
        "stream_progress",
        "stream_close",
        "recording_changed",
        "recording_deleted",
        "tx_state",
        "send_started",
        "send_finished",
        "echo",
    }
)
MAX_REPEAT = 10
RECENT_SENDS = 10
STOP_WAIT_S = 2.0  # how long ``Daemon.stop`` lets a send end with its end-bit packet
LINK_CHANGEABLE = ("module", "capture", "enabled", "lstn_fallback")
SETTINGS_CHANGEABLE = ("operator_callsign", "link_suffix", "capture", "tx")
CAPTURE_CHANGEABLE = ("only_sources", "retention_days", "max_gb")
TX_CHANGEABLE = tuple(TX_RANGES)  # tx.public_ok grows only by arming with it
PRUNE_EVERY_S = 3600.0


class DaemonError(Exception):
    """A request the daemon refuses, in plain words. ``status`` is the HTTP status the API answers with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# -- events -------------------------------------------------------------------------------------------------------


_CLOSED = object()


class Subscription:
    """One subscriber's bounded queue; when full, the oldest event is dropped. Iterate it, or ``get(timeout)``."""

    def __init__(self, hub: EventHub, types: set[str] | None) -> None:
        self._hub = hub
        self.types = None if types is None else set(types)
        self._queue: asyncio.Queue[object] = asyncio.Queue(QUEUE_SIZE)
        self.dropped = 0
        self.closed = False

    def _offer(self, item: object) -> None:
        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
                self.dropped += 1
        self._queue.put_nowait(item)

    async def get(self, timeout: float | None = None) -> dict | None:
        """The next event; ``None`` on timeout. Raises ``StopAsyncIteration`` once the hub or subscription closes."""
        if self.closed and self._queue.empty():
            raise StopAsyncIteration
        try:
            item = self._queue.get_nowait()
        except asyncio.QueueEmpty:
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout)
            except TimeoutError:
                return None
        if item is _CLOSED:
            self.closed = True
            raise StopAsyncIteration
        return item  # type: ignore[return-value]

    def close(self) -> None:
        if not self.closed:
            self._hub._subscribers.discard(self)
            self._offer(_CLOSED)

    def __aiter__(self) -> Subscription:
        return self

    async def __anext__(self) -> dict:
        event = await self.get()
        assert event is not None
        return event


class EventHub:
    def __init__(self) -> None:
        self._subscribers: set[Subscription] = set()

    def publish(self, event: dict) -> dict:
        """Add ``utc`` (when missing) and hand the event to every subscriber that wants its type."""
        event = {**event, "utc": event.get("utc") or utc_now()}
        for sub in list(self._subscribers):
            if sub.types is None or event["type"] in sub.types:
                sub._offer(event)
        return event

    def subscribe(self, types: set[str] | None = None) -> AsyncIterator[dict]:
        """A subscription, registered at once: events published after this call are delivered."""
        sub = Subscription(self, types)
        self._subscribers.add(sub)
        return sub

    def close(self) -> None:
        """End every subscription (the server is stopping)."""
        for sub in list(self._subscribers):
            sub.close()


# -- one link -----------------------------------------------------------------------------------------------------


def status_json(status: LinkStatus) -> dict:
    """A link status for the API and events, plus ``off_lan``: whether the reflector's address is outside the LAN (the
    transmit guard's ``public_unacknowledged`` test), ``None`` until it is resolved."""
    out = dataclasses.asdict(status)
    out["state"] = str(status.state)
    out["off_lan"] = None if not status.peer_address else not is_lan_or_loopback(status.peer_address)
    return out


def _stream_key(link_id: str, stream: Stream) -> str:
    return f"{link_id}/{stream.peer[0]}:{stream.peer[1]}/{stream.sid & 0xFFFF:04x}"


def _frames_so_far(stream: Stream) -> tuple[int, int]:
    """(distinct frames received, frame numbers missing between the first and the highest) for a live stream."""
    # A bare 0x8000 after the end is the trailer, not frame 0.
    seen = {r.packet.frame_number for r in stream.packets if r.packet.crc_ok and r.packet.fn != FN_LAST}
    if not seen:
        return 0, 0
    return len(seen), max(seen) - min(seen) + 1 - len(seen)


def _age_s(mono_ns: int | None) -> float | None:
    """Seconds since a ``time.monotonic_ns()`` reading, for a page that cannot read this process's clock."""
    return None if mono_ns is None else round((time.monotonic_ns() - mono_ns) / 1e9, 1)


def _close_fields(report: dict, stream: Stream) -> dict:
    """What a ``stream_close`` event says about the stream, from its report."""
    frames = report["frames"]
    return {
        "src": report["src"],
        "dst": report["dst"],
        "frames": frames["ok"],
        "whole": report["verdict"]["whole"],
        "ended_by": stream.ended_by,
        "duration_s": report["duration_s"],
        "counts": issue_counts(report),
    }


class LinkRuntime:
    """One configured link while the daemon runs: a ``ClientLink``, an ``Assembler`` and a 200 ms tick task.

    With ``capture`` off, streams are still assembled and announced but never written. ``capture.only_sources``
    from the config limits which sources are written.
    """

    def __init__(
        self,
        link_cfg: dict,
        cfg: Config,
        store: RecordingStore,
        events: EventHub,
        *,
        derive: Derive | None = None,
        timers: LinkTimers | None = None,
        on_recording: Callable[[Recording], None] | None = None,
        on_status: Callable[[LinkStatus], None] | None = None,
        talk: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_open: Callable[[str, str], None] | None = None,
        on_close: Callable[[str, Stream], None] | None = None,
    ) -> None:
        self.cfg_entry = {"lstn_fallback": True, **link_cfg}
        self.cfg = cfg
        self.store = store
        self.events = events
        self.derive = derive
        self.timers = timers
        self.on_recording = on_recording
        self.on_status = on_status
        self.on_open = on_open  # (link id, src) when a received stream opens
        self.on_close = on_close  # (link id, stream) once a received stream is closed and announced
        self.talk = talk or (lambda: False)  # start in talk mode (sending armed)?
        self.clock = clock  # the guard's clock, for ``last_heard``
        self.last_heard: float | None = None  # clock() at the last stream datagram on this module
        self.capture = bool(link_cfg.get("capture", True))
        self.link: ClientLink | None = None
        self.assembler: Assembler | None = None
        self.error: str | None = None
        self._tick: asyncio.Task[None] | None = None
        self._writes: set[asyncio.Task[None]] = set()
        self._progress_ns: dict[str, int] = {}
        self._progress_sent: dict[str, int] = {}  # packets of each open stream already in a stream_progress

    @property
    def id(self) -> str:
        return self.cfg_entry["id"]

    @property
    def module(self) -> str:
        return self.cfg_entry["module"]

    @property
    def running(self) -> bool:
        return self.link is not None

    def _only(self) -> set[str]:
        return {str(s).strip().upper() for s in self.cfg.capture.get("only_sources", []) if str(s).strip()}

    def _own(self) -> str:
        return (self.cfg.operator_callsign or "").strip().upper()

    async def start(self) -> None:
        """Start linking. Raises ``DaemonError`` when there is no usable callsign."""
        if self.link is not None:
            return
        if not self.cfg.operator_callsign:
            self.error = "set operator_callsign in the config before linking"
            raise DaemonError(self.error, 409)
        try:
            callsign = link_callsign(self.cfg.operator_callsign, self.cfg.link_suffix)
        except CallsignError as exc:
            self.error = str(exc)
            raise DaemonError(self.error, 409) from None
        self.error = None
        kwargs = {} if self.timers is None else {"timers": self.timers}
        self.assembler = Assembler(self.id)
        self.link = ClientLink(
            id=self.id,
            host=self.cfg_entry["host"],
            port=self.cfg_entry["port"],
            module=self.module,
            callsign=callsign,
            lstn_fallback=self.cfg_entry["lstn_fallback"],
            on_datagram=self._on_datagram,
            on_status=self._on_status,
            **kwargs,
        )
        await self.link.set_talk(self.talk())
        await self.link.start()
        self._tick = asyncio.create_task(self._tick_loop(), name=f"tick-{self.id}")

    async def stop(self) -> None:
        """Disconnect (``DISC``), close every open stream and wait for their recordings to be written."""
        if self._tick is not None:
            self._tick.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tick
            self._tick = None
        if self.link is not None:
            await self.link.stop()
        if self.assembler is not None:
            self._closed(self.assembler.flush())
        if self._writes:
            await asyncio.gather(*self._writes, return_exceptions=True)
        self.link = None
        self.assembler = None
        self._progress_ns.clear()
        self._progress_sent.clear()

    def status(self) -> dict:
        link = status_json(self.link.status()) if self.link is not None else None
        active = []
        for stream in self.assembler.active() if self.assembler is not None else []:
            lsd = stream.packets[0].packet.lsd
            frames, missing = _frames_so_far(stream)
            active.append(
                {
                    "stream": _stream_key(self.id, stream),
                    "sid": f"{stream.sid & 0xFFFF:04x}",
                    "src": lsd.src_call,
                    "dst": lsd.dst_call,
                    "frames": frames,
                    "missing": missing,
                }
            )
        return {
            **self.cfg_entry,
            "capture": self.capture,
            "running": self.running,
            "state": link["state"] if link else str(LinkState.STOPPED),
            "status": link,
            "error": self.error,
            "active_streams": active,
            "last_packet_age_s": _age_s(link["last_packet_mono_ns"]) if link else None,
        }

    def target(self) -> Target:
        """This link as the transmit guard's ``Target``; its endpoint exists only while linked in talk mode."""
        link, assembler = self.link, self.assembler
        return Target(
            link_id=self.id,
            module=self.module,
            host=self.cfg_entry["host"],
            address=link.status().peer_address if link is not None else None,
            endpoint=link._tx_endpoint if link is not None else (lambda: None),
            activity=lambda: (bool(assembler is not None and assembler.active()), self.last_heard),
            designation=(lambda: link.status().designation) if link is not None else (lambda: None),
        )

    # -- callbacks ----------------------------------------------------------------------------------------------

    def _on_status(self, status: LinkStatus) -> None:
        self.events.publish({"type": "link_status", "link": self.id, **status_json(status)})
        if self.on_status is not None:
            self.on_status(status)

    def _on_datagram(self, data: bytes, peer: tuple[str, int], t_mono_ns: int, t_utc_ns: int) -> None:
        packet = classify(data)
        if not isinstance(packet, StreamPacket) or self.assembler is None:
            return
        self.last_heard = self.clock()
        out = self.assembler.feed(Arrival(data, peer, t_mono_ns, t_utc_ns), packet)
        self._closed(out.closed)
        if out.opened is not None:
            stream = out.opened
            key = _stream_key(self.id, stream)
            self._progress_ns[key] = t_mono_ns
            self.events.publish(
                {
                    "type": "stream_open",
                    "link": self.id,
                    "stream": key,
                    "sid": f"{stream.sid & 0xFFFF:04x}",
                    "src": packet.lsd.src_call,
                    "dst": packet.lsd.dst_call,
                    "module": self.module,
                    "capture": self.capture,
                }
            )
            if self.on_open is not None:
                self.on_open(self.id, packet.lsd.src_call)
        else:
            for stream in self.assembler.active():
                if stream.sid == packet.sid and stream.peer == peer:
                    self._progress(stream, t_mono_ns)

    def _progress(self, stream: Stream, t_mono_ns: int) -> None:
        key = _stream_key(self.id, stream)
        if t_mono_ns - self._progress_ns.get(key, 0) < PROGRESS_EVERY_NS:
            return
        self._progress_ns[key] = t_mono_ns
        frames, missing = _frames_so_far(stream)
        packets = classify_packets(stream)  # a packet's class never changes once later packets arrive
        classes: list[list] = []
        for pc in packets[self._progress_sent.get(key, 0) :]:
            classes.extend([fn, "missing"] for fn in pc.missing)
            classes.append([pc.frame_number, pc.cls])
        self._progress_sent[key] = len(packets)
        self.events.publish(
            {
                "type": "stream_progress",
                "link": self.id,
                "stream": key,
                "frames": frames,
                "missing": missing,
                "classes": classes,
            }
        )

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            if self.assembler is not None:
                self._closed(self.assembler.tick(time.monotonic_ns()))

    def _closed(self, streams: list[Stream]) -> None:
        for stream in streams:
            task = asyncio.get_running_loop().create_task(self._finish(stream))
            self._writes.add(task)
            task.add_done_callback(self._writes.discard)

    async def _finish(self, stream: Stream) -> None:
        try:
            await self._write_and_announce(stream)
        finally:
            if self.on_close is not None:
                self.on_close(self.id, stream)

    async def _write_and_announce(self, stream: Stream) -> None:
        key = _stream_key(self.id, stream)
        self._progress_ns.pop(key, None)
        self._progress_sent.pop(key, None)
        src = stream.packets[0].packet.lsd.src_call
        only = self._only()
        record = self.capture and (not only or src in only)
        event = {"type": "stream_close", "link": self.id, "stream": key, "sid": f"{stream.sid & 0xFFFF:04x}"}
        if record:
            try:
                rec = await asyncio.to_thread(
                    self.store.write,
                    stream,
                    link=self.id,
                    module=self.module,
                    self_=src == self._own(),
                    derive=self.derive,
                )
            except Exception:  # a disk error must not stop the link
                log.exception("could not write a recording for %s", key)
                record = False
            else:
                self.events.publish({**event, "recorded": True, "id": rec.id, **_close_fields(rec.report, stream)})
                if self.on_recording is not None:
                    self.on_recording(rec)
                return
        report = analyse(stream, module=self.module)
        self.events.publish({**event, "recorded": False, **_close_fields(report, stream)})


# -- the daemon ---------------------------------------------------------------------------------------------------


class Daemon:
    """Every configured link, the recording store and the event hub, in one process.

    ``config_path`` is where link changes are saved (``None``: not saved). ``data_dir`` overrides the config's.
    """

    def __init__(
        self,
        cfg: Config,
        *,
        config_path: Path | None = None,
        data_dir: Path | None = None,
        decoders: list[Decoder] | None = None,
        timers: LinkTimers | None = None,
        tx_limits: TxLimits | None = None,
        tx_clock: Callable[[], float] | None = None,
    ) -> None:
        self.cfg = cfg
        self.config_path = None if config_path is None else Path(config_path)
        self.data_dir = Path(data_dir) if data_dir is not None else cfg.data_dir
        self.store = RecordingStore(self.data_dir)
        self.events = EventHub()
        self.decoders = available(cfg) if decoders is None else decoders
        self.derive = make_derive(self.decoders) if self.decoders else None
        self.timers = timers
        self.started_utc: str | None = None
        self.runtimes: dict[str, LinkRuntime] = {}
        self._pruner: asyncio.Task | None = None
        self._tx_ticker: asyncio.Task | None = None
        self.tx_clock = tx_clock or time.monotonic
        self.talk = False  # the mode every running link is in (or moving to)
        self._stopping = False
        self.guard = Guard(
            cfg.tx,
            operator=lambda: self.cfg.operator_callsign,
            limits=tx_limits or TxLimits(),
            clock=self.tx_clock,
            on_change=self._tx_changed,
        )
        self.sender = Sender(self.guard, self.store, self.events, derive=self.derive)
        self._send_task: asyncio.Task | None = None
        self._send_stop = asyncio.Event()
        self._recent: deque[dict] = deque(maxlen=RECENT_SENDS)
        self.echo = Echo(
            cfg.echo,
            operator=lambda: self.cfg.operator_callsign,
            is_ours=self.sender.is_ours,
            start_send=self.start_send,
            publish=self.events.publish,
            max_stream_s=lambda: float(self.cfg.tx["max_stream_s"]),
        )

    def _runtime(self, link_cfg: dict) -> LinkRuntime:
        return LinkRuntime(
            link_cfg,
            self.cfg,
            self.store,
            self.events,
            derive=self.derive,
            timers=self.timers,
            on_recording=lambda rec: self.events.publish({"type": "recording_changed", "id": rec.id, "card": rec.card}),
            talk=lambda: self.talk,
            clock=self.tx_clock,
            on_open=lambda link_id, src: self.echo.on_stream_open(link_id, src),
            on_close=lambda link_id, stream: self.echo.on_stream_close(link_id, stream),
        )

    # -- sending --------------------------------------------------------------------------------------------------

    def tx_state(self) -> dict:
        """The guard's state plus ``recent``: the last ten sends, newest first."""
        return {**self.guard.state(), "recent": list(self._recent)}

    def _tx_changed(self, state: dict) -> None:
        """The guard's ``on_change``: announce the state; put the links in talk mode while armed, listen otherwise.

        A stream still being sent keeps talk mode until its permit is released, so its end-bit packet goes out on the
        link it started on before the link relinks to listen."""
        self.events.publish({"type": "tx_state", **state, "recent": list(self._recent)})
        if self._stopping:  # the links are disconnecting: no relinking to listen on the way out
            self.talk = False
            return
        talk = bool(state["armed"]) or state["current"] is not None
        if talk == self.talk:
            return
        self.talk = talk
        for runtime in self.runtimes.values():
            if runtime.link is not None:
                with contextlib.suppress(RuntimeError):  # no running loop: nothing is linked either
                    asyncio.get_running_loop().create_task(runtime.link.set_talk(talk))

    async def arm(self, minutes: float | None = None, public_ok: list[str] | None = None) -> dict:
        """Arm sending; ``public_ok`` hosts are added to ``tx.public_ok`` and saved. Raises ``Refusal``."""
        try:
            self.guard.arm(minutes)
        except ValueError as exc:
            raise DaemonError(str(exc), 400) from None
        hosts = [h.strip() for h in public_ok or [] if h and h.strip()]
        known = {str(h).strip().lower() for h in self.cfg.tx.get("public_ok", [])}
        added = [h for h in dict.fromkeys(hosts) if h.lower() not in known]
        if added:
            self.cfg.tx["public_ok"] = [*self.cfg.tx.get("public_ok", []), *added]
            self._save()
            # The guard announced the arm before the hosts were added: announce the state again with them.
            self.events.publish({"type": "tx_state", **self.tx_state()})
        return self.tx_state()

    async def disarm(self) -> dict:
        self._send_stop.set()
        self.guard.disarm()
        return self.tx_state()

    async def stop_tx(self) -> dict:
        """End the stream being sent within one frame, and any passes of its send still to come."""
        self._send_stop.set()
        self.guard.stop()
        return self.tx_state()

    def _send_runtime(self, link: str | None) -> LinkRuntime:
        if link is not None:
            return self.get(link)
        if len(self.runtimes) != 1:
            raise DaemonError(
                f"say which link to send on: the daemon has {len(self.runtimes) or 'no'} links"
                + (f" ({', '.join(sorted(self.runtimes))})" if self.runtimes else ""),
                400,
            )
        return next(iter(self.runtimes.values()))

    def sending(self) -> bool:
        return self._send_task is not None and not self._send_task.done()

    async def start_send(
        self,
        *,
        clip: str | list[bytes],
        link: str | None = None,
        dst: str | None = None,
        repeat: int = 1,
        gap_s: float | None = None,
        meta_text: str | None = None,
        meta: bytes | list[bytes] | None = None,
        callsign: str | None = None,
        origin: str = "api",
    ) -> dict:
        """Start sending ``clip`` (a clip spec for ``ClipStore.resolve``, or the payloads themselves) ``repeat``
        times, ``gap_s`` apart (default and minimum: the guard's spacing), on ``link`` (default: the only link).
        ``meta`` is one META block or a list, one per superframe (the last repeating).

        Every interlock but the busy module and the link is checked now: a ``Refusal`` here sends nothing. The send
        then runs in the background; ``send_started`` is published now and ``send_finished`` when it ends. Returns
        the ``send_started`` body. Raises ``DaemonError`` on bad arguments."""
        clip_id = None
        if isinstance(clip, str):
            try:
                found = await asyncio.to_thread(ClipStore(self.data_dir).resolve, clip, self.store)
            except ClipError as exc:
                raise DaemonError(str(exc), 400) from None
            payloads, clip_id = found.payloads, found.id
        else:
            payloads = list(clip)
        try:
            payloads = check_payloads(payloads)
            meta_blocks(meta_text, meta)
            if dst:
                dst_value(dst)
        except ValueError as exc:
            raise DaemonError(str(exc), 400) from None
        if isinstance(repeat, bool) or not isinstance(repeat, int) or not 1 <= repeat <= MAX_REPEAT:
            raise DaemonError(f"repeat is 1 to {MAX_REPEAT}", 400)
        runtime = self._send_runtime(link)
        spacing = self.guard.limits.spacing_s
        gap = spacing if gap_s is None else float(gap_s)
        if gap < spacing:
            raise Refusal("too_soon", f"the gap between passes is at least {spacing:g} s: give a longer gap")
        if self.sending():
            raise Refusal("busy_sending", "another send is running: wait for it to finish, or stop it")
        src = self.guard.check(runtime.target(), frames=len(payloads), callsign=callsign)
        designation = runtime.link.status().designation if runtime.link is not None else None
        if dst:
            shown_dst = dst.strip().upper()
        else:
            shown_dst = reflector_dst(designation, runtime.module) if designation else None
        info = {
            "send": f"snd-{secrets.token_hex(4)}",
            "origin": origin,
            "link": runtime.id,
            "module": runtime.module,
            "src": src,
            "dst": shown_dst,
            "frames": len(payloads),
            "duration_s": round(len(payloads) * FRAME_S, 3),
            "passes": repeat,
            "clip": clip_id,
        }
        self.sender.remember(payloads)  # ours from acceptance: an echo must not answer it before the permit
        self._send_stop = asyncio.Event()
        self.events.publish({"type": "send_started", **info})
        self._send_task = asyncio.get_running_loop().create_task(
            self._run_send(
                info, payloads, gap, dst=dst, meta_text=meta_text, meta=meta, callsign=callsign, stop=self._send_stop
            ),
            name=f"send-{info['send']}",
        )
        return info

    async def _run_send(
        self,
        info: dict,
        payloads: list[bytes],
        gap_s: float,
        *,
        dst: str | None,
        meta_text: str | None,
        meta: bytes | list[bytes] | None,
        callsign: str | None,
        stop: asyncio.Event,
    ) -> None:
        started = utc_now()
        outcome, refusal, error = "done", None, None
        recordings: list[str] = []
        try:
            for i in range(info["passes"]):
                if i:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), gap_s)
                if stop.is_set():
                    outcome = "stopped"
                    break
                runtime = self.runtimes.get(info["link"])
                if runtime is None:
                    outcome, error = "failed", f"link {info['link']} was removed"
                    break
                result = await self.sender.send(
                    payloads,
                    runtime.target(),
                    send_id=info["send"],
                    dst=dst,
                    meta_text=meta_text,
                    meta=meta,
                    callsign=callsign,
                )
                if result["recording"]:
                    recordings.append(result["recording"])
                if result["outcome"] != "done":
                    outcome, refusal, error = result["outcome"], result["refusal"], result["error"]
                    break
        except asyncio.CancelledError:
            outcome, error = "stopped", "the daemon stopped"
            raise
        except Exception as exc:
            log.exception("send %s failed", info["send"])
            outcome, error = "failed", str(exc) or type(exc).__name__
        finally:
            finished = {
                "send": info["send"],
                "origin": info["origin"],
                "outcome": outcome,
                "refusal": refusal,
                "error": error,
                "recordings": recordings,
            }
            self._recent.appendleft({**info, **finished, "started_utc": started, "finished_utc": utc_now()})
            self.events.publish({"type": "send_finished", **finished})
            self.echo.on_send_finished(finished)

    async def update_echo(self, changes: dict) -> dict:
        """Turn echo on or off and change its settings; the settings (never ``enabled``) are saved to the config."""
        target = changes.get("target")
        if isinstance(target, str) and target not in self.runtimes:
            raise DaemonError(f"there is no link {target!r} to echo on", 400)
        try:
            status = self.echo.update(changes)
        except ValueError as exc:
            raise DaemonError(str(exc), 400) from None
        if set(changes) - {"enabled"}:
            self._save()
        return status

    # -- settings -------------------------------------------------------------------------------------------------

    def settings(self) -> dict:
        """The settings the web view shows: the operator, capture and ``tx`` (changeable) and the fixed ``limits``."""
        return {
            "operator_callsign": self.cfg.operator_callsign,
            "link_suffix": self.cfg.link_suffix,
            "capture": {k: self.cfg.capture.get(k) for k in CAPTURE_CHANGEABLE},
            "tx": {
                **{k: self.cfg.tx[k] for k in TX_CHANGEABLE},
                "public_ok": list(self.cfg.tx.get("public_ok", [])),
            },
            "limits": dataclasses.asdict(self.guard.limits),
        }

    async def update_settings(self, changes: dict) -> dict:
        """Change any of ``operator_callsign``, ``link_suffix``, ``capture.*`` and ``tx.arm_minutes|max_stream_s``,
        checked by the config's rules and saved. Refused (409) while sending is armed or a stream is going out. A new
        callsign or suffix relinks every running link (and starts an enabled one that had no usable callsign). An
        ``echo.max_s`` above a lowered ``tx.max_stream_s`` is lowered to it and said in ``notes``. Returns ``settings()`` plus ``notes``; nothing changes on an error."""

        def wrong(key: str, allowed: tuple[str, ...], value: object) -> dict:
            if not isinstance(value, dict):
                raise DaemonError(f"{key} must be a JSON object", 400)
            unknown = set(value) - set(allowed)
            if unknown:
                raise DaemonError(
                    f"only {', '.join(allowed)} can be changed in {key}, not {', '.join(sorted(unknown))}"
                )
            return value

        unknown = set(changes) - set(SETTINGS_CHANGEABLE)
        if unknown:
            raise DaemonError(f"only {', '.join(SETTINGS_CHANGEABLE)} can be changed, not {', '.join(sorted(unknown))}")
        state = self.guard.state()
        if state["armed"] or state["current"] is not None or self.sending():
            raise DaemonError(
                "disarm first: settings cannot change while sending is armed or a stream is going out", 409
            )

        call, suffix = self.cfg.operator_callsign, self.cfg.link_suffix
        if "operator_callsign" in changes:
            value = changes["operator_callsign"]
            if not isinstance(value, str) or not CLIENT_CALLSIGN_RE.fullmatch(value.strip().upper()):
                raise DaemonError(f"{value!r} is not a callsign a reflector accepts", 400)
            call = value.strip().upper()
        if "link_suffix" in changes:
            value = changes["link_suffix"]
            if not isinstance(value, str):
                raise DaemonError("the link suffix is one M17 character", 400)
            suffix = value.strip().upper()
        if call is not None and ("operator_callsign" in changes or "link_suffix" in changes):
            try:
                link_callsign(call, suffix)
            except CallsignError as exc:
                raise DaemonError(str(exc), 400) from None

        capture = self.cfg.capture
        if "capture" in changes:
            try:
                capture = normalise_capture({**capture, **wrong("capture", CAPTURE_CHANGEABLE, changes["capture"])})
            except ConfigError as exc:
                raise DaemonError(str(exc), 400) from None
        tx = {k: self.cfg.tx[k] for k in TX_CHANGEABLE}
        if "tx" in changes:
            for key, value in wrong("tx", TX_CHANGEABLE, changes["tx"]).items():
                try:
                    check_tx_setting(key, value)
                except ConfigError as exc:
                    raise DaemonError(str(exc), 400) from None
                tx[key] = value

        notes = []
        echo_max = self.echo.settings.get("max_s")
        if isinstance(echo_max, int | float) and echo_max > tx["max_stream_s"]:
            notes.append(
                f"echo's longest stream was {echo_max:g} s: lowered to the new longest send, {tx['max_stream_s']:g} s"
            )
        relink = (call, suffix) != (self.cfg.operator_callsign, self.cfg.link_suffix)

        self.cfg.operator_callsign, self.cfg.link_suffix = call, suffix
        if capture is not self.cfg.capture:
            self.cfg.capture.clear()
            self.cfg.capture.update(capture)
        self.cfg.tx.update(tx)  # in place: the guard reads this dict
        if notes:
            self.echo.settings["max_s"] = tx["max_stream_s"]  # the same dict as cfg.echo
        self._save()
        if relink:
            for runtime in list(self.runtimes.values()):
                # A running link relinks; an enabled one that could not start for want of a usable callsign starts.
                failed = runtime.error is not None and runtime.cfg_entry.get("enabled", True)
                if not runtime.running and not failed:
                    continue
                if runtime.running:
                    await runtime.stop()  # DISC
                with contextlib.suppress(DaemonError):
                    await runtime.start()  # linked under the new callsign
        return {**self.settings(), "notes": notes}

    async def _tx_tick_loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            self.guard.tick()

    # -- life -----------------------------------------------------------------------------------------------------

    async def start(self) -> None:
        """Make a runtime per configured link and start the enabled ones. A link that cannot start keeps its error."""
        self.started_utc = utc_now()
        self._stopping = False
        self._tx_ticker = asyncio.get_running_loop().create_task(self._tx_tick_loop(), name="tx-tick")
        await self.prune()
        self._pruner = asyncio.get_running_loop().create_task(self._prune_loop(), name="prune")
        for link_cfg in self.cfg.links:
            runtime = self.runtimes.setdefault(link_cfg["id"], self._runtime(link_cfg))
            if link_cfg.get("enabled", True):
                with contextlib.suppress(DaemonError):
                    await runtime.start()

    async def stop(self) -> None:
        """Disconnect every link and write every open stream."""
        if self._pruner is not None:
            self._pruner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pruner
            self._pruner = None
        if self._tx_ticker is not None:
            self._tx_ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tx_ticker
            self._tx_ticker = None
        self._stopping = True  # no relinking to listen on the way out
        self.echo.enabled = False  # streams closed on the way out are not echoed
        self.echo.close()
        self._send_stop.set()
        self.guard.disarm()
        if self._send_task is not None and not self._send_task.done():
            await asyncio.wait({self._send_task}, timeout=STOP_WAIT_S)
            if not self._send_task.done():
                self._send_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._send_task
        await asyncio.gather(*(r.stop() for r in self.runtimes.values()), return_exceptions=True)

    async def prune(self, *, dry_run: bool = False) -> list[str]:
        """Apply ``capture.retention_days`` and ``capture.max_gb``; publish ``recording_deleted`` for each removal."""
        days, max_gb = self.cfg.capture.get("retention_days"), self.cfg.capture.get("max_gb")
        if days is None and max_gb is None:
            return []
        try:
            removed = await asyncio.to_thread(self.store.prune, retention_days=days, max_gb=max_gb, dry_run=dry_run)
        except OSError:
            log.exception("could not prune recordings")
            return []
        if not dry_run:
            for rec_id in removed:
                self.events.publish({"type": "recording_deleted", "id": rec_id})
        return removed

    async def _prune_loop(self) -> None:
        while True:
            await asyncio.sleep(PRUNE_EVERY_S)
            await self.prune()

    def status(self) -> dict:
        from m17bench.codec.registry import describe
        from m17bench.version import __version__

        return {
            "version": __version__,
            "operator_callsign": self.cfg.operator_callsign,
            "started_utc": self.started_utc,
            "links": self.links(),
            "decoders": describe(self.cfg),
            "recordings": len(self.store.list()),
            "tx": self.tx_state(),
            "echo": self.echo.status(),
        }

    # -- links ----------------------------------------------------------------------------------------------------

    def links(self) -> list[dict]:
        return [self.runtimes[link["id"]].status() for link in self.cfg.links if link["id"] in self.runtimes]

    def get(self, link_id: str) -> LinkRuntime:
        runtime = self.runtimes.get(link_id)
        if runtime is None:
            raise DaemonError(f"there is no link {link_id!r}", 404)
        return runtime

    def _save(self) -> None:
        if self.config_path is not None:
            save_config(self.cfg, self.config_path)

    def _entry(self, link_id: str) -> dict:
        for entry in self.cfg.links:
            if entry["id"] == link_id:
                return entry
        raise DaemonError(f"there is no link {link_id!r}", 404)

    async def add_link(self, link_cfg: dict) -> dict:
        try:
            entry = normalise_link(link_cfg)
        except ConfigError as exc:
            raise DaemonError(str(exc), 400) from None
        if entry["id"] in self.runtimes or any(e["id"] == entry["id"] for e in self.cfg.links):
            raise DaemonError(f"a link called {entry['id']!r} already exists", 409)
        self.cfg.links.append(entry)
        self._save()
        runtime = self.runtimes[entry["id"]] = self._runtime(entry)
        if entry["enabled"]:
            with contextlib.suppress(DaemonError):
                await runtime.start()
        return runtime.status()

    async def update_link(self, link_id: str, changes: dict) -> dict:
        """Change ``module``, ``capture``, ``enabled`` or ``lstn_fallback``. A new module or fallback relinks;
        ``enabled`` starts or stops it."""
        entry = self._entry(link_id)
        unknown = set(changes) - set(LINK_CHANGEABLE)
        if unknown:
            raise DaemonError(f"only {', '.join(LINK_CHANGEABLE)} can be changed, not {', '.join(sorted(unknown))}")
        try:
            new = normalise_link({**entry, **changes})
        except ConfigError as exc:
            raise DaemonError(str(exc), 400) from None
        runtime = self.get(link_id)
        relink = runtime.running and any(new[k] != entry[k] for k in ("module", "lstn_fallback"))
        entry.update(new)
        self._save()
        runtime.cfg_entry = dict(entry)
        runtime.capture = entry["capture"]
        if relink or (runtime.running and not entry["enabled"]):
            await runtime.stop()
        if entry["enabled"] and not runtime.running:
            with contextlib.suppress(DaemonError):
                await runtime.start()
        return runtime.status()

    async def remove_link(self, link_id: str) -> None:
        entry = self._entry(link_id)
        runtime = self.runtimes.pop(link_id, None)
        if runtime is not None:
            await runtime.stop()
        self.cfg.links.remove(entry)
        self._save()

    async def link_up(self, link_id: str) -> dict:
        runtime = self.get(link_id)
        await runtime.start()
        return runtime.status()

    async def link_down(self, link_id: str) -> dict:
        runtime = self.get(link_id)
        await runtime.stop()
        return runtime.status()

    async def set_capture(self, link_id: str, on: bool) -> dict:
        return await self.update_link(link_id, {"capture": bool(on)})

    # -- recordings -----------------------------------------------------------------------------------------------

    def label_recording(self, rec_id: str, **fields) -> dict:
        card = self.store.label(rec_id, **fields)
        self.events.publish({"type": "recording_changed", "id": rec_id, "card": card})
        return card

    def remove_recording(self, rec_id: str) -> None:
        self.store.remove(rec_id)
        self.events.publish({"type": "recording_deleted", "id": rec_id})
