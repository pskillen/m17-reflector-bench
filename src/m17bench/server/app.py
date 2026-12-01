"""The HTTP API. ``/api/openapi.json`` is the contract; docs/reference/api.md describes it in words."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

import segno
from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt
from starlette.exceptions import HTTPException as StarletteHTTPException

from m17bench import tls as bench_tls
from m17bench.codec.base import FRAME_BYTES, CodecError, Encoder
from m17bench.codec.compare import compare_decoders
from m17bench.codec.wavio import wav_bytes
from m17bench.config import HttpAuth
from m17bench.daemon import EVENT_TYPES, Daemon, DaemonError, Subscription
from m17bench.secret import SecretError, TokenSource, rotate_token
from m17bench.server.auth import AuthMiddleware, public_refusal
from m17bench.server.cloudflare import AccessVerifier
from m17bench.server.runtime import pairing_url, public_pairing_url
from m17bench.server.static import create_router, import_map_hash, web_dir
from m17bench.store.clips import MAX_UPLOAD, Clip, ClipError, ClipStore
from m17bench.store.paths import PathError, inside
from m17bench.store.recordings import frame_detail, load_stream
from m17bench.streams.compare import Side, compare
from m17bench.tx.guard import Refusal
from m17bench.version import __version__

log = logging.getLogger(__name__)

MAX_LIMIT = 500
KEEPALIVE_S = 15.0
FILE_TYPES = {
    ".wav": "audio/wav",
    ".json": "application/json",
    ".ndjson": "application/x-ndjson",
    ".c2": "application/octet-stream",
}
_FILE_NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}")
CLIP_SUFFIXES = (".wav", ".c2", ".bin")


# -- models -------------------------------------------------------------------------------------------------------


class ApiError(BaseModel):
    error: str


class RefusalOut(BaseModel):
    error: str
    refusal: str = Field(description="the refusal code: one of m17bench.tx.REFUSAL_CODES, or bad_packet")


class LinkStatusOut(BaseModel):
    id: str
    state: str
    mode: str | None
    host: str
    port: int
    module: str
    callsign: str
    designation: str | None
    relinks: int
    last_packet_mono_ns: int | None
    refused_reason: str | None
    peer_address: str | None = None
    fallback_reason: str | None = None
    off_lan: bool | None = None


class ActiveStream(BaseModel):
    stream: str
    sid: str
    src: str
    dst: str
    frames: int
    missing: int


class LinkOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    kind: str
    host: str
    port: int
    module: str
    capture: bool
    enabled: bool
    lstn_fallback: bool
    running: bool
    state: str
    status: LinkStatusOut | None
    error: str | None
    active_streams: list[ActiveStream]
    last_packet_age_s: float | None = Field(None, description="seconds since the last datagram from the reflector")


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(None, description="lower-case letters, digits, '.', '_', '-'; default from host and module")
    kind: str = "client"
    host: str
    port: int = 17000
    module: str
    capture: bool = True
    enabled: bool = True
    lstn_fallback: bool = Field(True, description="send CONN when the reflector refuses LSTN")


class LinkChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    module: str | None = None
    capture: bool | None = None
    enabled: bool | None = None
    lstn_fallback: bool | None = None


class CaptureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool


class DecoderOut(BaseModel):
    name: str
    found: bool
    version: str | None
    path: str | None
    why_not: str | None


class TxCurrent(BaseModel):
    id: str
    link_id: str
    module: str
    callsign: str
    sid: int
    max_frames: int
    sent: int
    stopping: bool


class TxStateOut(BaseModel):
    """The transmit guard's state; the ``tx_state`` event carries the same keys."""

    model_config = ConfigDict(extra="allow")

    state: str = Field(description="disarmed | armed | waiting_for_module | transmitting | cooling_down")
    armed: bool
    armed_until_utc: str | None
    remaining_s: float
    callsign: str | None
    current: TxCurrent | None
    limits: dict[str, Any]
    public_ok: list[str]
    recent: list[dict[str, Any]] = Field(
        [],
        description="the last ten sends, newest first: the send_started body plus outcome, refusal, error, recordings",
    )


class ArmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minutes: float | None = Field(None, description="1 to 240; default tx.arm_minutes")
    public_ok: list[str] | None = Field(None, description="reflector hosts to add to tx.public_ok (saved)")


class SendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clip: str = Field(description="builtin:NAME, rec:ID, or a clip id (or 8+ digit prefix)")
    link: str | None = Field(None, description="the link to send on; default: the only link")
    dst: str | None = Field(None, description="DST callsign; default: the link's reflector module, e.g. 'M17-TST T'")
    repeat: int = Field(1, ge=1, le=10, description="how many times to send the clip")
    gap_s: float | None = Field(None, description="seconds between passes; default and minimum: the guard's spacing")
    meta_text: str | None = Field(None, description="META text, at most 52 bytes of UTF-8")
    callsign: str | None = Field(None, description="SRC for this send instead of the operator callsign")


class SendOut(BaseModel):
    """The ``send_started`` event body."""

    model_config = ConfigDict(extra="allow")

    send: str
    origin: str
    link: str
    module: str
    src: str
    dst: str | None
    frames: int
    duration_s: float
    passes: int
    clip: str | None = None


class EchoIn(BaseModel):
    """Echo changes; only the fields given change. Everything but ``enabled`` is saved to the config."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = Field(None, description="turn echo on or off (always off when the daemon starts)")
    delay_s: float | None = Field(None, description="seconds from the stream's end to the replay, 0.5 to 60")
    sources: list[str] | None = Field(None, description="callsigns to echo; empty: the operator callsign only")
    max_s: float | None = Field(None, description="longest stream to echo, at most tx.max_stream_s")
    target: str | None = Field(None, description="the link to replay on; null: the link the stream came from")
    meta: str | None = Field(None, description="text (META text 'ECHO <src>') or keep (the stream's own META)")


class EchoOut(BaseModel):
    """The echo controller's state; ``echo`` events carry ``phase``, ``link``, ``src``, ``sid``, ``reason``, ``send``."""

    model_config = ConfigDict(extra="allow")

    enabled: bool
    delay_s: float
    sources: list[str]
    max_s: float
    target: str | None
    meta: str
    state: str = Field(description="idle | waiting | replaying")
    pending: dict[str, Any] | None = Field(
        description="the echo waiting for its delay: link, src, sid, frames, due_in_s"
    )
    recent: list[dict[str, Any]] = Field([], description="the last ten echo outcomes, newest first")


class CaptureSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    only_sources: list[str] | None = Field(None, description="record only these sources; empty: every source")
    retention_days: StrictInt | None = Field(None, description="delete recordings older than this; null: keep them")
    max_gb: StrictInt | StrictFloat | None = Field(
        None, description="delete the oldest recordings above this size; null: no limit"
    )


class TxSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arm_minutes: StrictInt | StrictFloat | None = Field(None, description="how long arming lasts by default, 1 to 240")
    max_stream_s: StrictInt | StrictFloat | None = Field(None, description="the longest stream sent, 1 to 120 seconds")


class TxSettingsOut(BaseModel):
    arm_minutes: float
    max_stream_s: float
    public_ok: list[str] = Field(description="public reflectors sending was armed for (grows only by arming)")


class LimitsOut(BaseModel):
    """The fixed transmit limits (constants, not settings)."""

    spacing_s: float
    duty_fraction: float
    duty_window_s: float
    max_per_hour: int
    busy_quiet_s: float
    busy_wait_s: float


class HttpOut(BaseModel):
    """The listener, as it runs (read-only: change it in the config file and restart)."""

    bind: str
    port: int | None
    tls: bool
    public_url: str | None
    public_allow_transmit: bool
    auth: Literal["token", "cloudflare", "off"] = Field(description="http.auth: how a public request proves who it is")


class SettingsIn(BaseModel):
    """Settings changes; only the fields given change. Refused (409) while sending is armed or a stream is going out."""

    model_config = ConfigDict(extra="forbid")

    operator_callsign: str | None = Field(None, description="your callsign; a change relinks every running link")
    link_suffix: str | None = Field(None, description="one M17 character after the padded callsign when linking")
    capture: CaptureSettings | None = None
    tx: TxSettingsIn | None = None


class SettingsOut(BaseModel):
    operator_callsign: str | None
    link_suffix: str
    capture: CaptureSettings
    tx: TxSettingsOut
    limits: LimitsOut
    http: HttpOut
    notes: list[str] = Field([], description="what the change did besides itself (an echo setting lowered)")


class AccessOut(BaseModel):
    public: bool = Field(description="the request came through the public URL")
    transmit: bool = Field(
        description="this request may arm and send (false only publicly without public_allow_transmit)"
    )
    auth: Literal["token", "cloudflare", "off"] = Field(
        description="how a public request proves who it is (http.auth): the pairing cookie, Cloudflare Access, or "
        "nothing; local requests always use the token"
    )


class StatusOut(BaseModel):
    version: str
    operator_callsign: str | None
    started_utc: str | None
    links: list[LinkOut]
    decoders: list[DecoderOut]
    recordings: int
    tx: TxStateOut
    echo: EchoOut
    access: AccessOut


class Card(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    link: str | None = None
    module: str | None = None
    src: str | None = None
    dst: str | None = None
    started_utc: str | None = None
    duration_s: float | None = None
    frames: int | None = None
    whole: bool | None = None
    label: str | None = None
    notes: str | None = None
    tags: list[str] = []


class RecordingList(BaseModel):
    total: int
    offset: int
    limit: int
    recordings: list[Card]


class FrameOut(BaseModel):
    index: int = Field(description="the packet's place in arrival order")
    fn: int = Field(description="frame number, end bit cleared")
    cls: str = Field(description="ok, wrap, gap, repeat, conflict, late, crc_fail, trailer, auth or sig")
    slot: int | None = Field(description="unwrapped frame index; null for trailers, auth and sig")
    missing: list[int] = Field(description="the frame numbers a gap skipped")
    t_ms: float = Field(description="arrival after the first packet, in milliseconds")
    payload: str = Field(description="the 16-byte payload in hex")
    lsd_change: bool
    lsd_change_illegal: bool


class LsdOut(BaseModel):
    index: int = Field(description="the packet that carried this LSD first")
    dst: str
    src: str
    type: dict[str, Any]
    meta: dict[str, Any]


class FramesOut(BaseModel):
    frames: list[FrameOut]
    lsd: list[LsdOut] = Field(description="the first LSD and every change")


class ClipOut(BaseModel):
    """A clip card (docs/features/clips/README.md); every field is passed through."""

    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    kind: str = Field(description="wav | c2 | payload | recording | builtin")
    source: str
    frames: int
    duration_s: float
    added_utc: str | None = None


class ClipList(BaseModel):
    clips: list[ClipOut] = Field(description="the built-ins first, then stored clips, newest first")


class FromRecordingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recording: str
    gaps: str = Field("skip", description="skip | silence: what a missing frame becomes")


class CompareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    a: str = Field(description="a recording id (or rec:ID), builtin:NAME, or a clip id (or 8+ digit prefix)")
    b: str | None = Field(None, description="the other side, as for a; give b, decoders, or both")
    align: Literal["fn", "auto"] = Field("fn", description="pair by frame number, or find the offset first")
    include_trailers: bool = Field(False, description="append a recording's trailer frames after its last slot")
    decoders: bool = Field(False, description="also decode a with every decoder found and compare the audio")
    payloads: bool = Field(False, description="give each frame's two payloads in hex as well")


class CompareOut(BaseModel):
    """``frames`` is the compare result (report.md#compare), ``decoders`` the decoder check; each only when asked."""

    model_config = ConfigDict(extra="allow")

    frames: dict[str, Any] | None = None
    decoders: dict[str, Any] | None = None


class PairOut(BaseModel):
    url: str


class TlsOut(BaseModel):
    on: bool
    fingerprint: str | None
    not_after: str | None


class PruneIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = False


class PruneOut(BaseModel):
    removed: list[str]
    dry_run: bool


class Report(BaseModel):
    """Report schema 1 (docs/reference/report.md); every field is passed through."""

    model_config = ConfigDict(extra="allow")

    id: str


class RecordingOut(BaseModel):
    card: Card
    report: Report


class RecordingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    notes: str | None = None
    tags: list[str] | None = None


ERRORS: dict[int | str, dict[str, Any]] = {code: {"model": ApiError} for code in (400, 401, 403, 404, 409, 503)}
TX_ERRORS: dict[int | str, dict[str, Any]] = {**ERRORS, 409: {"model": RefusalOut}}


# -- helpers ------------------------------------------------------------------------------------------------------


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _default_link_id(host: str, module: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", f"{host}-{module}".lower()).strip("-._")
    return slug[:48] or "link"


def _folder(daemon: Daemon, rec_id: str) -> Path:
    try:
        return daemon.store.path_of(rec_id)
    except KeyError:
        raise DaemonError("no such recording", 404) from None


def _upload_name(name: str) -> str:
    """A safe file name for an upload, keeping its stem (the clip's name) and suffix. Raises ``DaemonError`` (400)."""
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(name.replace("\\", "/")).name).strip(" .")[:120]
    suffix = Path(base).suffix.lower()
    if suffix not in CLIP_SUFFIXES or not Path(base).stem:
        raise DaemonError(f"{name or 'the file'}: expected a .wav, .c2 or .bin file", 400)
    return base


def _sse(event: dict) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"


def _event_types(types: str | None) -> set[str] | None:
    """``?types=a,b`` as a set (None: every type). Raises ``DaemonError`` (400) on an unknown type."""
    if not types:
        return None
    wanted = {t.strip() for t in types.split(",") if t.strip()}
    unknown = wanted - EVENT_TYPES
    if unknown:
        raise DaemonError(f"unknown event types: {', '.join(sorted(unknown))}", 400)
    return wanted


async def _drain(websocket: WebSocket, sub: Subscription) -> None:
    """Read and drop what the page sends, until it disconnects; then end ``sub`` so the sender stops too."""
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
    finally:
        sub.close()


async def _event_stream(sub: Subscription) -> AsyncIterator[str]:
    try:
        yield ": subscribed\n\n"
        while True:
            try:
                event = await sub.get(KEEPALIVE_S)
            except StopAsyncIteration:
                return
            yield ": keepalive\n\n" if event is None else _sse(event)
    finally:
        sub.close()


# -- the app ------------------------------------------------------------------------------------------------------


def create_app(
    daemon: Daemon,
    *,
    bind: str = "127.0.0.1",
    tokens: TokenSource | None = None,
    manage: bool = True,
    tls: bool = False,
    port: int | None = None,
    public_url: str | None = None,
    public_transmit: bool = False,
    auth: HttpAuth | None = None,
    verifier: AccessVerifier | None = None,
) -> FastAPI:
    """The API for ``daemon``. With ``manage`` the app's lifespan starts and stops the daemon. ``bind``, ``port`` and
    ``tls`` describe the listener, for the Host check and the pairing link. ``public_url`` (normalised) is the URL a
    reverse proxy publishes it under; ``public_transmit`` lets requests from there arm and send; ``auth`` is how
    requests from there prove who they are (``config.http_auth``; ``verifier`` is for tests) (``server.auth``)."""
    auth = auth or HttpAuth()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if manage:
            await daemon.start()
        try:
            yield
        finally:
            daemon.events.close()
            if manage:
                await daemon.stop()

    app = FastAPI(
        title="m17bench",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.daemon = daemon
    app.state.bind, app.state.port, app.state.tls = bind, port, tls
    root = web_dir()
    app.add_middleware(
        AuthMiddleware,
        bind=bind,
        tokens=tokens or TokenSource(daemon.data_dir),
        port=port,
        public_url=public_url,
        public_transmit=public_transmit,
        script_hash=import_map_hash(root),
        auth=auth,
        verifier=verifier,
    )

    @app.exception_handler(DaemonError)
    async def daemon_error(request: Request, exc: DaemonError) -> JSONResponse:
        return _error(str(exc), exc.status)

    @app.exception_handler(Refusal)
    async def refusal(request: Request, exc: Refusal) -> JSONResponse:
        return JSONResponse({"error": str(exc), "refusal": exc.code}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        problems = []
        for err in exc.errors():
            where = ".".join(str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path"))
            problems.append(f"{where}: {err.get('msg', 'invalid')}" if where else err.get("msg", "invalid"))
        return _error("; ".join(problems) or "the request is not valid", 400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        words = {404: "not found", 405: "method not allowed"}.get(exc.status_code, str(exc.detail))
        return _error(words, exc.status_code)

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return _error("internal error; see the daemon's log", 500)

    def _no_transmit(request: Request) -> bool:
        """The request came through the public URL, and arming and sending are off there."""
        return request.state.m17bench_public and not public_transmit

    def _links_locked(request: Request) -> bool:
        """A request that may not transmit, at a time when a change to the links could put something on air."""
        return _no_transmit(request) and (daemon.tx_state()["armed"] or daemon.sending())

    def _locked() -> JSONResponse:
        return public_refusal(
            "public_transmit", "sending is armed, and the public URL cannot add, change or start links then"
        )

    # -- status and links -----------------------------------------------------------------------------------------

    def _status(public: bool) -> dict:
        transmit = not (public and not public_transmit)
        return {**daemon.status(), "access": {"public": public, "transmit": transmit, "auth": auth.mode}}

    @app.get("/api/status", response_model=StatusOut, responses=ERRORS)
    async def status(request: Request) -> dict:
        return _status(request.state.m17bench_public)

    @app.get("/api/links", response_model=list[LinkOut], responses=ERRORS)
    async def list_links() -> list[dict]:
        return daemon.links()

    @app.post("/api/links", response_model=LinkOut, status_code=201, responses=ERRORS)
    async def add_link(body: LinkIn, request: Request) -> Any:
        if _links_locked(request):
            return _locked()
        link = body.model_dump()
        link["id"] = link["id"] or _default_link_id(body.host, body.module)
        return await daemon.add_link(link)

    @app.put("/api/links/{link_id}", response_model=LinkOut, responses=ERRORS)
    async def change_link(link_id: str, body: LinkChange, request: Request) -> Any:
        if _links_locked(request):
            return _locked()
        return await daemon.update_link(link_id, body.model_dump(exclude_none=True))

    @app.delete("/api/links/{link_id}", status_code=204, responses=ERRORS)
    async def remove_link(link_id: str) -> Response:
        await daemon.remove_link(link_id)
        return Response(status_code=204)

    @app.post("/api/links/{link_id}/up", response_model=LinkOut, responses=ERRORS)
    async def link_up(link_id: str, request: Request) -> Any:
        if _links_locked(request):
            return _locked()
        return await daemon.link_up(link_id)

    @app.post("/api/links/{link_id}/down", response_model=LinkOut, responses=ERRORS)
    async def link_down(link_id: str) -> dict:
        return await daemon.link_down(link_id)

    @app.put("/api/links/{link_id}/capture", response_model=LinkOut, responses=ERRORS)
    async def link_capture(link_id: str, body: CaptureIn, request: Request) -> Any:
        if _links_locked(request):
            # Saving capture also starts an enabled link that is down.
            runtime = daemon.get(link_id)
            if runtime.cfg_entry["enabled"] and not runtime.running:
                return _locked()
        return await daemon.set_capture(link_id, body.on)

    # -- sending --------------------------------------------------------------------------------------------------

    @app.post("/api/tx/arm", response_model=TxStateOut, responses=TX_ERRORS)
    async def tx_arm(body: ArmIn | None = None) -> dict:
        body = body or ArmIn()
        return await daemon.arm(body.minutes, body.public_ok)

    @app.post("/api/tx/disarm", response_model=TxStateOut, responses=TX_ERRORS)
    async def tx_disarm() -> dict:
        return await daemon.disarm()

    @app.post("/api/tx/stop", response_model=TxStateOut, responses=TX_ERRORS)
    async def tx_stop() -> dict:
        return await daemon.stop_tx()

    @app.post("/api/sends", response_model=SendOut, status_code=202, responses=TX_ERRORS)
    async def start_send(body: SendIn) -> dict:
        return await daemon.start_send(
            clip=body.clip,
            link=body.link,
            dst=body.dst,
            repeat=body.repeat,
            gap_s=body.gap_s,
            meta_text=body.meta_text,
            callsign=body.callsign,
        )

    @app.put("/api/echo", response_model=EchoOut, responses=ERRORS)
    async def change_echo(body: EchoIn, request: Request) -> Any:
        changes = body.model_dump(exclude_unset=True)
        # Turning echo off is the one change that cannot lead to a send.
        if _no_transmit(request) and not (set(changes) == {"enabled"} and changes["enabled"] is False):
            return public_refusal("public_transmit")
        return await daemon.update_echo(changes)

    # -- settings -------------------------------------------------------------------------------------------------

    def _settings() -> dict:
        http = {
            "bind": app.state.bind,
            "port": app.state.port,
            "tls": app.state.tls,
            "public_url": public_url,
            "public_allow_transmit": public_transmit,
            "auth": auth.mode,
        }
        return {**daemon.settings(), "http": http}

    @app.get("/api/settings", response_model=SettingsOut, responses=ERRORS)
    async def get_settings() -> dict:
        return _settings()

    @app.put("/api/settings", response_model=SettingsOut, responses=ERRORS)
    async def change_settings(body: SettingsIn) -> dict:
        changed = await daemon.update_settings(body.model_dump(exclude_unset=True))
        return {**_settings(), "notes": changed["notes"]}

    # -- clips ----------------------------------------------------------------------------------------------------
    # Storing or hearing a clip sends nothing: these are all ``web`` routes on the public URL.

    def _clips() -> ClipStore:
        return ClipStore(daemon.data_dir)

    def _store_upload(data: bytes, name: str) -> Clip:
        encoder = next((d for d in daemon.decoders if isinstance(d, Encoder)), None)
        with tempfile.TemporaryDirectory(prefix=".upload-", dir=daemon.data_dir) as folder:
            path = Path(folder) / name
            path.write_bytes(data)
            return _clips().add_file(path, encoder=encoder)

    @app.get("/api/clips", response_model=ClipList, responses=ERRORS)
    async def list_clips() -> dict:
        return {"clips": await asyncio.to_thread(_clips().list)}

    @app.post(
        "/api/clips",
        response_model=ClipOut,
        status_code=201,
        responses={**ERRORS, 413: {"model": ApiError}},
        openapi_extra={"requestBody": {"content": {"application/octet-stream": {}}, "required": True}},
    )
    async def upload_clip(request: Request, name: str = Query(description="the file's name: .wav, .c2 or .bin")) -> Any:
        """The raw file as the body. A WAV is encoded with the first encoder found."""
        file_name = _upload_name(name)
        too_big = _error(f"{file_name}: over the {MAX_UPLOAD // (1024 * 1024)} MB limit", 413)
        try:
            if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
                return too_big
        except ValueError:
            raise DaemonError("the Content-Length header is not a number", 400) from None
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_UPLOAD:
                return too_big
            chunks.append(chunk)
        if not size:
            raise DaemonError(f"{file_name}: the file is empty", 400)
        daemon.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            clip = await asyncio.to_thread(_store_upload, b"".join(chunks), file_name)
        except ClipError as exc:
            raise DaemonError(str(exc), 400) from None
        return clip.card

    @app.post("/api/clips/from-recording", response_model=ClipOut, status_code=201, responses=ERRORS)
    async def clip_from_recording(body: FromRecordingIn) -> dict:
        _folder(daemon, body.recording)
        try:
            clip = await asyncio.to_thread(_clips().add_recording, body.recording, daemon.store, gaps=body.gaps)
        except ClipError as exc:
            raise DaemonError(str(exc), 400) from None
        return clip.card

    @app.get("/api/clips/{clip}/preview.wav", responses={**ERRORS, 200: {"content": {"audio/wav": {}}}})
    async def preview_clip(clip: str, decoder: str | None = None) -> Response:
        """The clip decoded to 8 kHz audio by the first decoder found, or the one named."""
        try:
            found = await asyncio.to_thread(_clips().resolve, clip, daemon.store)
        except ClipError as exc:
            raise DaemonError(str(exc), 404) from None
        decoders = [d for d in daemon.decoders if decoder is None or d.name == decoder]
        if not decoders:
            words = f"decoder {decoder!r} not found" if decoder else "no decoder found"
            raise DaemonError(f"{words}: a preview needs the c2fx CLI or libcodec2 (see `m17bench decoders`)", 409)
        frames = [half for p in found.payloads for half in (p[:FRAME_BYTES], p[FRAME_BYTES:])]
        try:
            pcm = await asyncio.to_thread(decoders[0].decode_frames, frames)
        except CodecError as exc:
            raise DaemonError(f"the {decoders[0].name} decoder failed: {exc}", 503) from None
        return Response(wav_bytes(pcm), media_type="audio/wav", headers={"Cache-Control": "no-store"})

    # -- compare --------------------------------------------------------------------------------------------------
    # Reading and comparing sends nothing: a ``web`` route on the public URL. Sides are ids, never paths.

    def _side(spec: str) -> Side:
        spec = (spec or "").strip()
        rec_id = spec.removeprefix("rec:")
        try:
            folder = daemon.store.path_of(rec_id)
        except KeyError:
            folder = None
        if folder is not None:
            try:
                return Side(rec_id, stream=load_stream(folder))
            except (OSError, ValueError) as exc:
                raise DaemonError(f"recording {rec_id} cannot be read: {exc}", 400) from None
        if spec.startswith("rec:"):
            raise DaemonError("no such recording", 404)
        try:
            clip = _clips().resolve(spec, daemon.store)
        except ClipError:
            raise DaemonError("no such recording or clip", 404) from None
        return Side(spec, frames=[half for p in clip.payloads for half in (p[:FRAME_BYTES], p[FRAME_BYTES:])])

    def _compare(body: CompareIn) -> dict:
        a = _side(body.a)
        b = _side(body.b) if body.b is not None else None
        out: dict[str, Any] = {}
        if b is not None:
            try:
                pairs_a = a.payloads(include_trailers=body.include_trailers)
                pairs_b = b.payloads(include_trailers=body.include_trailers)
            except ValueError as exc:
                raise DaemonError(str(exc), 400) from None
            out["frames"] = compare(pairs_a, pairs_b, align=body.align, payloads=body.payloads)
        if body.decoders:
            try:
                out["decoders"] = compare_decoders(a.codec_frames(), daemon.decoders)
            except ValueError as exc:
                raise DaemonError(f"{exc} (see `m17bench decoders`)", 409) from None
            except CodecError as exc:
                raise DaemonError(f"a decoder failed: {exc}", 503) from None
        return out

    @app.post("/api/compare", response_model=CompareOut, response_model_exclude_none=True, responses=ERRORS)
    async def compare_sides(body: CompareIn) -> dict:
        """Compare two sides frame by frame, and/or what each decoder makes of side a."""
        if body.b is None and not body.decoders:
            raise DaemonError("give b, or decoders: true", 400)
        return await asyncio.to_thread(_compare, body)

    # -- recordings -----------------------------------------------------------------------------------------------

    @app.get("/api/recordings", response_model=RecordingList, responses=ERRORS)
    async def list_recordings(
        since: str | None = None,
        src: str | None = None,
        issues: bool | None = None,
        link: str | None = None,
        ours: bool | None = None,
        label: str | None = None,
        limit: int = Query(100, ge=1, le=MAX_LIMIT),
        offset: int = Query(0, ge=0),
    ) -> dict:
        cards = daemon.store.list(since=since, src=src, issues=issues, link=link, ours=ours, label=label)
        page = [daemon.store.with_counts(card) for card in cards[offset : offset + limit]]
        return {"total": len(cards), "offset": offset, "limit": limit, "recordings": page}

    @app.post("/api/recordings/prune", response_model=PruneOut, responses=ERRORS)
    async def prune_recordings(body: PruneIn | None = None) -> dict:
        dry_run = bool(body and body.dry_run)
        return {"removed": await daemon.prune(dry_run=dry_run), "dry_run": dry_run}

    @app.get("/api/recordings/{rec_id}", response_model=RecordingOut, responses=ERRORS)
    async def get_recording(rec_id: str) -> dict:
        _folder(daemon, rec_id)
        rec = daemon.store.get(rec_id)
        return {"card": rec.card, "report": rec.report}

    @app.get("/api/recordings/{rec_id}/report", response_model=Report, responses=ERRORS)
    async def get_report(rec_id: str) -> JSONResponse:
        _folder(daemon, rec_id)
        return JSONResponse(daemon.store.get(rec_id).report)

    @app.get("/api/recordings/{rec_id}/files/{name}", responses=ERRORS)
    async def get_file(rec_id: str, name: str) -> FileResponse:
        folder = _folder(daemon, rec_id)
        suffix = name[name.rfind(".") :] if "." in name else ""
        if not _FILE_NAME_RE.fullmatch(name) or suffix not in FILE_TYPES:
            raise StarletteHTTPException(404)
        try:
            path = inside(folder, Path(name))
        except PathError:
            raise StarletteHTTPException(404) from None
        if not path.is_file():
            raise StarletteHTTPException(404)
        return FileResponse(path, media_type=FILE_TYPES[suffix], headers={"Cache-Control": "no-store"})

    @app.get("/api/recordings/{rec_id}/frames", response_model=FramesOut, responses=ERRORS)
    async def get_frames(rec_id: str) -> dict:
        return await asyncio.to_thread(frame_detail, _folder(daemon, rec_id))

    @app.patch("/api/recordings/{rec_id}", response_model=Card, responses=ERRORS)
    async def patch_recording(rec_id: str, body: RecordingPatch) -> dict:
        _folder(daemon, rec_id)
        return daemon.label_recording(rec_id, label=body.label, notes=body.notes, tags=body.tags)

    @app.delete("/api/recordings/{rec_id}", status_code=204, responses=ERRORS)
    async def delete_recording(rec_id: str) -> Response:
        _folder(daemon, rec_id)
        daemon.remove_recording(rec_id)
        return Response(status_code=204)

    # -- pairing and the CA ---------------------------------------------------------------------------------------
    # The workbench's routes_system.py (commit b0ceac0) in the bench's words: the CA certificate, never a key.

    def _pairing_url(request: Request) -> str:
        if public_url is not None and auth.mode == "token":  # other modes: the public URL needs no pairing
            return public_pairing_url(public_url, request.state.m17bench_token)
        port = app.state.port if app.state.port is not None else request.url.port
        return pairing_url(app.state.bind, port, request.state.m17bench_token, tls=app.state.tls)

    def _ca_pem() -> bytes:
        if not app.state.tls:
            raise DaemonError("no certificate to download: this daemon is not serving HTTPS", 404)
        try:
            return inside(daemon.data_dir, Path("tls/ca.pem")).read_bytes()
        except (PathError, OSError):
            raise DaemonError("could not read the bench CA certificate: check `m17bench tls ca`", 503) from None

    @app.post("/api/token/rotate", status_code=204, responses=ERRORS)
    async def rotate(request: Request) -> Response:
        try:
            rotate_token(daemon.data_dir)
        except (SecretError, OSError):
            raise DaemonError("could not rotate the pairing secret: check it with `m17bench token`", 503) from None
        return Response(status_code=204)

    @app.get("/api/pair", response_model=PairOut, responses=ERRORS)
    async def pair(request: Request) -> dict:
        return {"url": _pairing_url(request)}

    @app.get("/api/pair.svg", responses={**ERRORS, 200: {"content": {"image/svg+xml": {}}}})
    async def pair_svg(request: Request) -> Response:
        output = BytesIO()
        segno.make_qr(_pairing_url(request)).save(output, kind="svg")
        return Response(output.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})

    @app.get("/api/tls", response_model=TlsOut, responses=ERRORS)
    async def tls_state() -> dict:
        if not app.state.tls:
            return {"on": False, "fingerprint": None, "not_after": None}
        pem = _ca_pem()
        try:
            return {"on": True, "fingerprint": bench_tls.fingerprint(pem), "not_after": bench_tls.not_after(pem)}
        except ValueError:
            raise DaemonError("the bench CA certificate is damaged: run `m17bench tls rotate-ca`", 503) from None

    def _download(der: bool) -> Response:
        pem = _ca_pem()
        headers = {"Cache-Control": "no-store"}
        if not der:
            headers["Content-Disposition"] = 'attachment; filename="m17bench-ca.pem"'
            return Response(pem, media_type="application/x-pem-file", headers=headers)
        try:
            body = bench_tls.to_der(pem)
        except ValueError:
            raise DaemonError("the bench CA certificate is damaged: run `m17bench tls rotate-ca`", 503) from None
        headers["Content-Disposition"] = 'attachment; filename="m17bench-ca.crt"'
        return Response(body, media_type="application/x-x509-ca-cert", headers=headers)

    @app.get("/api/tls/ca.pem", responses={**ERRORS, 200: {"content": {"application/x-pem-file": {}}}})
    async def ca_pem() -> Response:
        return _download(der=False)

    @app.get("/api/tls/ca.crt", responses={**ERRORS, 200: {"content": {"application/x-x509-ca-cert": {}}}})
    async def ca_crt() -> Response:
        return _download(der=True)

    # -- events ---------------------------------------------------------------------------------------------------

    @app.get("/api/events", responses={**ERRORS, 200: {"content": {"text/event-stream": {}}}})
    async def events(types: str | None = None) -> StreamingResponse:
        sub = daemon.events.subscribe(_event_types(types))
        assert isinstance(sub, Subscription)
        return StreamingResponse(
            _event_stream(sub),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.websocket("/api/ws")
    async def live_socket(websocket: WebSocket) -> None:
        """Read-only: ``hello`` with the status, then every event, and a keep-alive; what the page sends is ignored."""
        try:
            wanted = _event_types(websocket.query_params.get("types"))
        except DaemonError:
            await websocket.close(code=1008)
            return
        sub = daemon.events.subscribe(wanted)
        assert isinstance(sub, Subscription)
        try:
            await websocket.accept()
            await websocket.send_json({"type": "hello", "status": _status(websocket.state.m17bench_public)})
            reader = asyncio.create_task(_drain(websocket, sub))
            try:
                while True:
                    try:
                        event = await sub.get(KEEPALIVE_S)
                    except StopAsyncIteration:
                        break
                    await websocket.send_json({"type": "keepalive"} if event is None else event)
            finally:
                gone = reader.done()  # the page went away: the reader ended the subscription
                reader.cancel()
            if not gone:
                await websocket.close(code=1001)  # the server is stopping
        except (WebSocketDisconnect, RuntimeError):
            pass  # the page went away mid-send
        finally:
            sub.close()

    app.include_router(create_router(root))
    return app
