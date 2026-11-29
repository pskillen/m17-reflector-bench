"""The transmit guard: one refusal test per interlock, the packet checks in ``transmit``, and the state sequence.

No sockets: the target's endpoint is a fake transport that records ``sendto`` calls, and time is a fake clock that the
fake sleep advances. ``192.0.2.10`` is a documentation address and is never contacted.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd
from m17bench.protocol.packets import FN_LAST, PacketModePacket, StreamPacket
from m17bench.tx import REFUSAL_CODES, Guard, Permit, Refusal, Target, TxLimits, TxState
from m17bench.tx.guard import WaitCancelled

CALL = "N0CALL"
SID = 0x1234
FRAMES_30S = 750


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple]] = []

    def sendto(self, data: bytes, peer: tuple) -> None:
        self.sent.append((data, peer))


@dataclass
class Bench:
    clock: Clock
    guard: Guard
    transport: FakeTransport
    cfg: dict
    changes: list[dict] = field(default_factory=list)
    operator: list[str | None] = field(default_factory=lambda: [CALL])
    linked: bool = True
    open_stream: bool = False
    last_heard: float | None = None

    def target(self, *, host: str = "127.0.0.1", address: str | None = "127.0.0.1") -> Target:
        return Target(
            link_id="lab-a",
            module="A",
            host=host,
            address=address,
            endpoint=lambda: (self.transport, ("127.0.0.1", 17000)) if self.linked else None,
            activity=lambda: (self.open_stream, self.last_heard),
        )

    def acquire(self, frames: int = 25, *, target: Target | None = None, send_id: str = "s1", **kw) -> Permit:
        return asyncio.run(self.guard.acquire(target or self.target(), frames=frames, sid=SID, send_id=send_id, **kw))

    def send_stream(self, frames: int, *, seconds: float | None = None) -> None:
        """Acquire, send ``frames`` packets (the last with the end bit), let ``seconds`` pass, release."""
        permit = self.acquire(frames)
        for fn in range(frames):
            self.guard.transmit(permit, packet(fn, last=fn == frames - 1))
        self.clock.advance(frames * 0.04 if seconds is None else seconds)
        self.guard.release(permit)


@pytest.fixture
def bench() -> Bench:
    clock = Clock()
    cfg = {"arm_minutes": 30, "max_stream_s": 30, "public_ok": []}
    b = Bench(clock=clock, guard=None, transport=FakeTransport(), cfg=cfg)  # type: ignore[arg-type]
    b.guard = Guard(
        cfg,
        operator=lambda: b.operator[0],
        limits=TxLimits(),
        clock=clock,
        sleep=clock.sleep,
        on_change=b.changes.append,
    )
    return b


def packet(fn: int, *, last: bool = False, sid: int = SID, src: str = CALL) -> StreamPacket:
    lsd = Lsd(dst=encode_callsign("AB1CD"), src=encode_callsign(src), type=VOICE_3200)
    return StreamPacket.build(sid, lsd, fn | (FN_LAST if last else 0), bytes(16))


def refused(code: str, fn, *args, **kw) -> Refusal:
    with pytest.raises(Refusal) as info:
        fn(*args, **kw)
    assert info.value.code == code, str(info.value)
    assert str(info.value)
    return info.value


def test_codes_are_the_ten() -> None:
    assert len(REFUSAL_CODES) == 10 == len(set(REFUSAL_CODES))


# -- callsign ---------------------------------------------------------------------------------------------------


def test_no_callsign_at_arm_and_check(bench: Bench) -> None:
    bench.operator[0] = None
    refused("no_callsign", bench.guard.arm)
    bench.operator[0] = CALL
    bench.guard.arm()
    bench.operator[0] = "  "
    refused("no_callsign", bench.guard.check, bench.target(), frames=25)
    assert bench.guard.check(bench.target(), frames=25, callsign="ab1cd") == "AB1CD"


@pytest.mark.parametrize("bad", ["TEST", "N0CALL-LONG1"])
def test_bad_callsign_at_arm_and_check(bench: Bench, bad: str) -> None:
    bench.operator[0] = bad
    refused("bad_callsign", bench.guard.arm)
    bench.operator[0] = CALL
    bench.guard.arm()
    refused("bad_callsign", bench.guard.check, bench.target(), frames=25, callsign=bad)


# -- arming -----------------------------------------------------------------------------------------------------


def test_disarmed_before_arm_and_after_expiry(bench: Bench) -> None:
    refused("disarmed", bench.guard.check, bench.target(), frames=25)
    assert bench.guard.state()["state"] == "disarmed"
    bench.guard.arm(minutes=1)
    assert bench.guard.check(bench.target(), frames=25) == CALL
    bench.clock.advance(61)
    refused("disarmed", bench.guard.check, bench.target(), frames=25)  # the clock alone, before any tick
    bench.guard.tick()
    assert bench.guard.state()["armed"] is False
    refused("disarmed", bench.guard.check, bench.target(), frames=25)


def test_arm_minutes_range(bench: Bench) -> None:
    with pytest.raises(ValueError):
        bench.guard.arm(minutes=0.5)
    with pytest.raises(ValueError):
        bench.guard.arm(minutes=241)
    state = bench.guard.arm()
    assert state["remaining_s"] == 1800.0 and state["armed_until_utc"].endswith("Z")


def test_expiry_mid_stream_defers_the_disarm(bench: Bench) -> None:
    bench.guard.arm(minutes=1)
    bench.clock.advance(50)
    permit = bench.acquire(FRAMES_30S)
    bench.clock.advance(20)  # past the arming window
    bench.guard.tick()
    assert bench.guard.state()["state"] == "transmitting" and bench.guard.state()["armed"] is True
    bench.guard.transmit(permit, packet(0))  # the stream may finish
    bench.guard.release(permit)
    assert bench.guard.state()["state"] == "disarmed"


def test_disarm_mid_stream_stops_it(bench: Bench) -> None:
    bench.guard.arm()
    permit = bench.acquire(25)
    bench.guard.transmit(permit, packet(0))
    bench.guard.disarm()
    assert permit.stopping
    refused("bad_packet", bench.guard.transmit, permit, packet(1))
    bench.guard.transmit(permit, packet(1, last=True))
    assert len(bench.transport.sent) == 2


def test_a_new_guard_is_disarmed(bench: Bench) -> None:
    bench.guard.arm()
    again = Guard(bench.cfg, operator=lambda: CALL, clock=bench.clock, sleep=bench.clock.sleep)
    assert again.state()["state"] == "disarmed"


# -- public target ----------------------------------------------------------------------------------------------


def test_public_unacknowledged_until_listed(bench: Bench) -> None:
    bench.guard.arm()
    public = bench.target(host="m17.example.org", address="192.0.2.10")
    refused("public_unacknowledged", bench.guard.check, public, frames=25)
    refused("public_unacknowledged", bench.guard.check, bench.target(host="m17.example.org", address=None), frames=25)
    bench.cfg["public_ok"].append("M17.example.org")
    assert bench.guard.check(public, frames=25) == CALL
    assert bench.guard.check(bench.target(host="10.1.2.3", address="10.1.2.3"), frames=25) == CALL


# -- busy module ------------------------------------------------------------------------------------------------


def test_module_busy_after_the_wait(bench: Bench) -> None:
    bench.guard.arm()
    bench.open_stream = True
    start = bench.clock.now
    refused("module_busy", bench.acquire)
    assert bench.clock.now - start == pytest.approx(10.0, abs=0.11)
    assert bench.guard.state()["state"] == "armed" and bench.transport.sent == []


def test_module_busy_clears(bench: Bench) -> None:
    bench.guard.arm()
    t0 = bench.clock.now
    bench.open_stream = True

    def activity() -> tuple[bool, float | None]:
        if bench.clock.now - t0 < 3.0:
            return True, bench.clock.now
        return False, t0 + 3.0

    target = Target("lab-a", "A", "127.0.0.1", "127.0.0.1", lambda: (bench.transport, ("127.0.0.1", 17000)), activity)
    permit = bench.acquire(target=target)
    assert bench.clock.now - t0 >= 4.0 - 1e-6  # quiet for busy_quiet_s after the last frame heard
    assert permit.callsign == CALL


def test_recent_activity_counts_as_busy(bench: Bench) -> None:
    bench.guard.arm()
    bench.last_heard = bench.clock.now - 0.5
    permit = bench.acquire()
    assert bench.clock.now - bench.last_heard >= 1.0 - 1e-6
    assert permit.max_frames == 25


# -- length, spacing, duty --------------------------------------------------------------------------------------


def test_too_long(bench: Bench) -> None:
    bench.guard.arm()
    refused("too_long", bench.guard.check, bench.target(), frames=FRAMES_30S + 1)
    assert bench.guard.check(bench.target(), frames=FRAMES_30S) == CALL
    bench.cfg["max_stream_s"] = 1
    refused("too_long", bench.guard.check, bench.target(), frames=26)


def test_too_soon(bench: Bench) -> None:
    bench.guard.arm()
    bench.send_stream(5)
    bench.clock.advance(4.9)
    refused("too_soon", bench.guard.check, bench.target(), frames=25)
    bench.clock.advance(0.1)
    assert bench.guard.check(bench.target(), frames=25) == CALL


def test_duty_by_airtime(bench: Bench) -> None:
    bench.guard.arm()
    for _ in range(5):
        bench.send_stream(FRAMES_30S, seconds=30)
        bench.clock.advance(5)
    refused("duty_limit", bench.guard.check, bench.target(), frames=FRAMES_30S)
    refused("duty_limit", bench.guard.check, bench.target(), frames=1)
    bench.clock.advance(600)
    assert bench.guard.check(bench.target(), frames=FRAMES_30S) == CALL


def test_duty_by_count(bench: Bench) -> None:
    bench.guard.arm(minutes=240)
    for _ in range(40):
        bench.send_stream(1)
        bench.clock.advance(5)
    refused("duty_limit", bench.guard.check, bench.target(), frames=1)
    bench.clock.advance(3600)
    assert bench.guard.check(bench.target(), frames=1) == CALL


# -- concurrency and link ---------------------------------------------------------------------------------------


def test_busy_sending(bench: Bench) -> None:
    bench.guard.arm()
    permit = bench.acquire()
    other = bench.target()
    refused("busy_sending", bench.acquire, target=other, send_id="s2")
    bench.guard.release(permit)
    bench.clock.advance(5)
    assert bench.acquire(send_id="s2").id == "s2"


def test_busy_sending_while_waiting(bench: Bench) -> None:
    bench.guard.arm()
    bench.linked = False

    async def body() -> None:
        first = asyncio.ensure_future(bench.guard.acquire(bench.target(), frames=25, sid=SID, send_id="s1"))
        await asyncio.sleep(0)  # the first acquire is now waiting
        assert bench.guard.state()["state"] == "waiting_for_module"
        with pytest.raises(Refusal) as info:
            await bench.guard.acquire(bench.target(), frames=25, sid=SID, send_id="s2")
        assert info.value.code == "busy_sending"
        bench.linked = True
        assert (await first).id == "s1"

    async def yielding_sleep(seconds: float) -> None:
        bench.clock.now += seconds
        await asyncio.sleep(0)

    bench.guard._sleep = yielding_sleep
    asyncio.run(body())


def _while_waiting(bench: Bench, act, expect) -> None:
    """Start an acquire that waits (module busy), run ``act`` once it waits, and let ``expect`` judge the result."""

    async def yielding_sleep(seconds: float) -> None:
        bench.clock.now += seconds
        await asyncio.sleep(0)

    async def body() -> None:
        first = asyncio.ensure_future(bench.guard.acquire(bench.target(), frames=25, sid=SID, send_id="s1"))
        await asyncio.sleep(0)
        assert bench.guard.state()["state"] == "waiting_for_module"
        act()
        bench.open_stream = False  # the module frees up; a cancelled or refused wait must not take a permit
        with pytest.raises(BaseException) as info:
            await first
        expect(info.value)
        assert bench.guard.state()["current"] is None and bench.transport.sent == []

    bench.guard._sleep = yielding_sleep
    bench.open_stream = True
    asyncio.run(body())


def test_stop_while_waiting_cancels_the_acquire(bench: Bench) -> None:
    bench.guard.arm()

    def expect(exc: BaseException) -> None:
        assert isinstance(exc, WaitCancelled)

    def act() -> None:
        assert bench.guard.stop() is True

    _while_waiting(bench, act, expect)
    assert bench.guard.stop() is False  # nothing is waiting or sending any more
    assert bench.acquire(send_id="s2").id == "s2"  # and the cancel did not stick


def test_disarm_while_waiting_refuses_the_acquire(bench: Bench) -> None:
    bench.guard.arm()

    def expect(exc: BaseException) -> None:
        assert isinstance(exc, Refusal) and exc.code == "disarmed"

    _while_waiting(bench, bench.guard.disarm, expect)


def test_expiry_while_waiting_refuses_the_acquire(bench: Bench) -> None:
    bench.guard.arm(minutes=1)

    def expect(exc: BaseException) -> None:
        assert isinstance(exc, Refusal) and exc.code == "disarmed"

    _while_waiting(bench, lambda: bench.clock.advance(61), expect)


def test_link_not_ready(bench: Bench) -> None:
    bench.guard.arm()
    bench.linked = False
    refused("link_not_ready", bench.acquire)


def test_link_ready_at_2s(bench: Bench) -> None:
    bench.guard.arm()
    t0 = bench.clock.now
    target = Target(
        "lab-a",
        "A",
        "127.0.0.1",
        "127.0.0.1",
        lambda: (bench.transport, ("127.0.0.1", 17000)) if bench.clock.now - t0 >= 2.0 else None,
        lambda: (False, None),
    )
    permit = bench.acquire(target=target)
    assert bench.clock.now - t0 == pytest.approx(2.0, abs=0.11) and permit.sent == 0


# -- transmit ---------------------------------------------------------------------------------------------------


@pytest.fixture
def permit(bench: Bench) -> Permit:
    bench.guard.arm()
    return bench.acquire(3)


def test_transmit_writes_the_stream(bench: Bench, permit: Permit) -> None:
    for fn in range(3):
        bench.guard.transmit(permit, packet(fn, last=fn == 2))
    assert [data for data, _ in bench.transport.sent] == [packet(fn, last=fn == 2).to_bytes() for fn in range(3)]
    assert all(peer == ("127.0.0.1", 17000) for _, peer in bench.transport.sent)
    refused("bad_packet", bench.guard.transmit, permit, packet(3, last=True))  # nothing after the end bit


@pytest.mark.parametrize(
    "bad",
    [
        packet(0, sid=SID + 1),
        packet(0, src="AB1CD"),
        packet(1),
        PacketModePacket(lsf=bytes(30), payload=bytes(4)).to_bytes(),
        b"M17 " + bytes(10),
    ],
    ids=["wrong-sid", "wrong-src", "out-of-order", "m17p", "short"],
)
def test_transmit_refuses(bench: Bench, permit: Permit, bad) -> None:
    refused("bad_packet", bench.guard.transmit, permit, bad)
    assert bench.transport.sent == []


def test_transmit_accepts_stream_bytes(bench: Bench, permit: Permit) -> None:
    bench.guard.transmit(permit, packet(0).to_bytes())
    assert len(bench.transport.sent) == 1


def test_transmit_refuses_past_max_frames(bench: Bench, permit: Permit) -> None:
    for fn in range(3):
        bench.guard.transmit(permit, packet(fn))
    refused("bad_packet", bench.guard.transmit, permit, packet(3, last=True))
    assert len(bench.transport.sent) == 3


def test_stop_then_one_end_frame(bench: Bench, permit: Permit) -> None:
    bench.guard.transmit(permit, packet(0))
    assert bench.guard.stop() is True
    refused("bad_packet", bench.guard.transmit, permit, packet(1))
    bench.guard.transmit(permit, packet(1, last=True))
    refused("bad_packet", bench.guard.transmit, permit, packet(2, last=True))
    assert len(bench.transport.sent) == 2
    assert bench.guard.stop() is False


def test_nothing_after_release(bench: Bench, permit: Permit) -> None:
    bench.guard.transmit(permit, packet(0))
    bench.guard.release(permit)
    refused("bad_packet", bench.guard.transmit, permit, packet(1))
    assert len(bench.transport.sent) == 1


def test_transmit_refuses_when_unlinked(bench: Bench, permit: Permit) -> None:
    bench.linked = False
    refused("link_not_ready", bench.guard.transmit, permit, packet(0))
    assert bench.transport.sent == []


# -- states -----------------------------------------------------------------------------------------------------


def test_states_in_order(bench: Bench) -> None:
    bench.guard.arm(minutes=1)
    bench.send_stream(25)
    bench.clock.advance(5)
    bench.guard.tick()
    bench.clock.advance(60)
    bench.guard.tick()
    states = [change["state"] for change in bench.changes]
    assert states == [
        TxState.ARMED,
        TxState.WAITING_FOR_MODULE,
        TxState.TRANSMITTING,
        TxState.COOLING_DOWN,
        TxState.ARMED,
        TxState.DISARMED,
    ]
    assert set(bench.changes[0]) == {
        "state", "armed", "armed_until_utc", "remaining_s", "callsign", "current", "limits", "public_ok"
    }  # fmt: skip
    assert bench.changes[2]["current"]["id"] == "s1"
