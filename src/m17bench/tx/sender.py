"""The sender: builds a stream from voice payloads, paces it at one packet per 40 ms and hands every packet to the
guard (repo hard rule 3: it never touches a socket). What it sent becomes a recording of its own.

``Sender.send`` asks the guard for a permit, builds packets with a random stream id, SRC the guard's callsign and DST
the link's reflector module (``M17-TST T``), and sends packet k at ``t0 + k * 40 ms`` on the monotonic clock. A
``stop`` (or ``disarm``) on the guard makes the next packet the last, with the end bit. The sent packets are written
as a recording with ``self`` and ``sent_by`` set, announced as ``recording_changed`` (never ``stream_close``).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from m17bench.protocol.address import AddressError, callsign_bytes, encode_callsign
from m17bench.protocol.lsd import META_LEN, VOICE_3200, Lsd, encode_meta_text
from m17bench.protocol.packets import FN_LAST, FN_MASK, PAYLOAD_LEN, StreamPacket
from m17bench.store.clips import payloads_from_stream
from m17bench.store.recordings import Derive, RecordingStore
from m17bench.streams.assembler import Arrival, Received, Stream
from m17bench.tx.guard import FRAME_S, Guard, Refusal, Target, WaitCancelled

log = logging.getLogger(__name__)

SUPERFRAME = 6  # META text blocks change only on frame numbers divisible by this (Part I, LICH cycle)
OURS_S = 600.0  # how long ``is_ours`` remembers a send
HASH_PAYLOADS = 6  # payloads hashed to recognise a copy of our stream under another stream id


class Events(Protocol):
    def publish(self, event: dict) -> dict: ...


@dataclass(frozen=True)
class _Mine:
    t: float
    sid: int | None  # None: a send accepted but not yet permitted, known by its payloads only
    digest: bytes


def _digest(payloads: list[bytes]) -> bytes:
    return hashlib.sha256(b"".join(payloads[:HASH_PAYLOADS])).digest()


def reflector_dst(designation: str, module: str) -> str:
    """The DST that addresses a reflector module: the designation left-justified in 8 characters, then the module."""
    return designation.strip().upper().ljust(8)[:8] + module


def dst_value(text: str) -> int:
    """A DST callsign (or ``BROADCAST``) as its 48-bit value. Raises ``ValueError``."""
    return int.from_bytes(callsign_bytes(text.strip()), "big")


def check_payloads(payloads: list[bytes]) -> list[bytes]:
    out = [bytes(p) for p in payloads]
    if not out:
        raise ValueError("a send needs at least one voice payload")
    for i, p in enumerate(out):
        if len(p) != PAYLOAD_LEN:
            raise ValueError(f"payload {i} is {len(p)} bytes, expected {PAYLOAD_LEN}")
    if len(out) > FN_MASK + 1:
        raise ValueError("too many payloads for one stream")
    return out


def meta_blocks(meta_text: str | None, meta: bytes | list[bytes] | None) -> list[bytes]:
    """The META fields, one per superframe: text blocks, the ``meta`` given (one block, or a list), or none (zero
    META). See ``meta_for`` for which block a frame carries."""
    if meta_text is not None and meta is not None:
        raise ValueError("give meta_text or meta, not both")
    if meta is not None:
        blocks = [meta] if isinstance(meta, bytes | bytearray) else list(meta)
        if not blocks:
            raise ValueError("a META list needs at least one block")
        for i, block in enumerate(blocks):
            if not isinstance(block, bytes | bytearray) or len(block) != META_LEN:
                raise ValueError(f"META block {i} is not {META_LEN} bytes")
        return [bytes(b) for b in blocks]
    if meta_text is not None:
        return encode_meta_text(meta_text)
    return []


def meta_for(fn: int, blocks: list[bytes], *, cycle: bool) -> bytes:
    """The META frame ``fn`` carries: it changes only where ``fn % 6 == 0``. Text blocks ``cycle``; a given list moves
    one block per superframe and holds its last."""
    if not blocks:
        return bytes(META_LEN)
    index = fn // SUPERFRAME
    return blocks[index % len(blocks)] if cycle else blocks[min(index, len(blocks) - 1)]


class Sender:
    """Sends clips through ``guard`` and records them in ``store``; see the module docstring."""

    def __init__(
        self,
        guard: Guard,
        store: RecordingStore,
        events: Events | None,
        *,
        derive: Derive | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        utc_ns: Callable[[], int] = time.time_ns,
    ) -> None:
        self.guard = guard
        self.store = store
        self.events = events
        self.derive = derive
        self._clock = clock
        self._sleep = sleep
        self._utc_ns = utc_ns
        self._mine: list[_Mine] = []

    # -- recognising our own streams ------------------------------------------------------------------------------

    def remember(self, payloads: list[bytes]) -> None:
        """Count a send of ``payloads`` as ours from now (the daemon calls this when it accepts a send, before the
        permit); the stream id joins when the permit is taken."""
        self._mine.append(_Mine(self._clock(), None, _digest(payloads)))

    def _forget(self, now: float) -> None:
        self._mine = [m for m in self._mine if now - m.t < OURS_S]

    def is_ours(self, stream: Stream) -> bool:
        """Whether ``stream`` is one we sent in the last 10 minutes: by its stream id, or by the hash of its first six
        payloads (a copy the reflector re-SID'd)."""
        self._forget(self._clock())
        if not self._mine:
            return False
        if any(m.sid == stream.sid & 0xFFFF for m in self._mine):
            return True
        try:
            payloads = payloads_from_stream(stream)
        except ValueError:
            return False
        if not payloads:
            return False
        digest = _digest(payloads)
        return any(m.digest == digest for m in self._mine)

    # -- sending --------------------------------------------------------------------------------------------------

    async def send(
        self,
        payloads: list[bytes],
        target: Target,
        *,
        send_id: str,
        dst: str | None = None,
        meta_text: str | None = None,
        meta: bytes | list[bytes] | None = None,
        callsign: str | None = None,
    ) -> dict:
        """Send one stream of ``payloads`` to ``target``. Returns ``{send, outcome, refusal, error, sid, src, dst,
        frames, recording}`` with ``outcome`` ``done``, ``stopped`` or ``refused`` (``frames`` counts what went out,
        which a refusal mid-stream leaves short). ``meta`` is one META block or one per superframe (the last
        repeating). Raises ``ValueError`` on bad arguments; a refusal is returned, never raised."""
        payloads = check_payloads(payloads)
        blocks = meta_blocks(meta_text, meta)
        cycle = meta is None
        dst_given = dst_value(dst) if dst else None
        sid = random.randint(1, 0xFFFF)
        result: dict = {
            "send": send_id,
            "outcome": "refused",
            "refusal": None,
            "error": None,
            "sid": f"{sid:04x}",
            "src": None,
            "dst": None,
            "frames": 0,
            "recording": None,
        }
        try:
            permit = await self.guard.acquire(target, frames=len(payloads), sid=sid, callsign=callsign, send_id=send_id)
        except WaitCancelled:
            result.update(outcome="stopped")
            return result
        except Refusal as exc:
            result.update(refusal=exc.code, error=str(exc))
            return result

        sent: list[Received] = []
        peer = permit.peer
        try:
            if dst_given is None:
                designation = target.designation()
                if not designation:
                    raise Refusal(
                        "link_not_ready",
                        f"link {target.link_id} has not heard the reflector's designation yet: wait for its ping",
                    )
                dst_text = reflector_dst(designation, target.module)
                try:
                    dst_int = encode_callsign(dst_text)
                except AddressError as exc:
                    raise Refusal("link_not_ready", f"cannot address {dst_text!r}: {exc}") from None
            else:
                dst_int = dst_given
            src_int = encode_callsign(permit.callsign)
            self._mine.append(_Mine(self._clock(), permit.sid, _digest(payloads)))
            result["src"] = permit.callsign

            def lsd_for(fn: int) -> Lsd:
                return Lsd(dst=dst_int, src=src_int, type=VOICE_3200, meta=meta_for(fn, blocks, cycle=cycle))

            outcome = "done"
            t0 = self._clock()
            last_index = len(payloads) - 1
            for k, payload in enumerate(payloads):
                wait = t0 + k * FRAME_S - self._clock()
                if wait > 0:
                    await self._sleep(wait)
                last = k == last_index
                if permit.stopping and not last:
                    last, outcome = True, "stopped"
                packet = StreamPacket.build(permit.sid, lsd_for(k), k | (FN_LAST if last else 0), payload)
                self.guard.transmit(permit, packet)
                sent.append(
                    Received(
                        Arrival(packet.to_bytes(), peer or ("0.0.0.0", 0), int(self._clock() * 1e9), self._utc_ns()),
                        packet,
                    )
                )
                if last:
                    break
            result["outcome"] = outcome
        except Refusal as exc:
            result.update(outcome="refused", refusal=exc.code, error=str(exc))  # e.g. the link went mid-stream
        finally:
            self.guard.release(permit)
        if sent:
            result["dst"] = sent[0].packet.lsd.dst_call
        result["frames"] = len(sent)
        if sent:
            result["recording"] = await self._record(sent, target, send_id)
        return result

    async def _record(self, sent: list[Received], target: Target, send_id: str) -> str | None:
        ended = "end_bit" if sent[-1].packet.last else "stopped"
        stream = Stream(target.link_id, sent[0].arrival.peer, sent[0].packet.sid, sent, ended)
        try:
            rec = await asyncio.to_thread(
                self.store.write,
                stream,
                link=target.link_id,
                module=target.module,
                self_=True,
                sent_by=send_id,
                derive=self.derive,
            )
        except Exception:  # a disk error must not hide the send's outcome
            log.exception("could not write the recording of send %s", send_id)
            return None
        if self.events is not None:
            self.events.publish({"type": "recording_changed", "id": rec.id, "card": rec.card})
        return rec.id
