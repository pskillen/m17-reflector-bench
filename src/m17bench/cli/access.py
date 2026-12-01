"""``m17bench token``, ``pair`` and ``tls``: the pairing secret, the pairing link and the bench's own CA.

Shaped after the owner's mm9pdy-sdr-workbench (``workbench/cli.py``, commit b0ceac0).
"""

from __future__ import annotations

import argparse
import ipaddress
import sys
from pathlib import Path

import segno
from cryptography import x509

from m17bench import tls as bench_tls
from m17bench.cli._common import EXIT_OK, CliError, add_data_arg, config_of, data_dir_of, emit_json, error
from m17bench.config import DEFAULT_HTTP_PORT, Config, ConfigError, http_auth, normalise_public_url, resolve_tls
from m17bench.secret import SecretError, TokenSource, rotate_token
from m17bench.server.runtime import (
    PLAIN_HTTP_LAN,
    BindError,
    bind_address,
    live_daemon,
    pairing_url,
    public_pairing_url,
)


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("token", help="print the pairing token, or rotate it")
    add_data_arg(p)
    p.add_argument("--rotate", action="store_true", help="replace the token: every paired browser and script is out")
    p.add_argument("--yes", action="store_true", help="with --rotate: do not ask first")
    p.set_defaults(func=_guarded(cmd_token))

    p = subparsers.add_parser("pair", help="print the pairing link and a QR code for a phone or browser")
    add_data_arg(p)
    out = p.add_mutually_exclusive_group()
    out.add_argument("--json", action="store_true", help="print url, host, port, tls and token as JSON")
    out.add_argument("--no-qr", action="store_true", help="print the link without a QR code")
    p.add_argument("--local", action="store_true", help="the listen address's link, even with http.public_url set")
    p.set_defaults(func=_guarded(cmd_pair))

    p = subparsers.add_parser("tls", help="the bench's own CA for HTTPS on the LAN")
    add_data_arg(p)
    p.add_argument(
        "action",
        choices=("show", "setup", "rotate-ca", "ca"),
        help="show: what is there (changes nothing); setup: make the CA and server certificate if needed; "
        "rotate-ca: a new CA (every phone must install it again); ca: the CA certificate, or save it with -o",
    )
    p.add_argument("-o", "--output", metavar="FILE", help="ca: write the CA certificate to FILE")
    p.add_argument("--der", action="store_true", help="ca -o: write DER (.crt, for Android) instead of PEM")
    p.add_argument("--json", action="store_true", help="print path, fingerprint and expiry as JSON")
    p.add_argument("--yes", action="store_true", help="rotate-ca: confirm")
    p.set_defaults(func=_guarded(cmd_tls))


def _guarded(handler):
    def run(args: argparse.Namespace) -> int:
        try:
            return handler(args)
        except (CliError, ConfigError, SecretError, BindError, bench_tls.TlsError, OSError) as exc:
            return error(str(exc))

    return run


def _address(args: argparse.Namespace, cfg: Config) -> tuple[str, int, bool, bool]:
    """``(host, port, tls, live)`` of the running daemon, else what ``serve`` would use from the config."""
    live = live_daemon(data_dir_of(args, cfg))
    if live is not None:
        return str(bind_address(live["host"])), live["port"], bool(live.get("tls")), True
    host = str(bind_address(str(cfg.http.get("bind", "127.0.0.1"))))
    port = int(cfg.http.get("port", DEFAULT_HTTP_PORT))
    return host, port, resolve_tls(str(cfg.http.get("tls", "auto")), host), False


def _public_url(args: argparse.Namespace, cfg: Config) -> tuple[str | None, str]:
    """The running daemon's public URL and ``http.auth``, else the ones the config would give."""
    live = live_daemon(data_dir_of(args, cfg))
    if live is not None:
        return normalise_public_url(live.get("public_url")), str(live.get("auth") or "token")
    return normalise_public_url(cfg.http.get("public_url")), http_auth(cfg.http).mode


def cmd_token(args: argparse.Namespace) -> int:
    data_dir = data_dir_of(args)
    if args.rotate:
        if not args.yes:
            print("Every paired browser and script will be signed out. Rotate? [y/N] ", end="", file=sys.stderr)
            sys.stderr.flush()
            if sys.stdin.readline().strip().lower() not in ("y", "yes"):
                return EXIT_OK
        token = rotate_token(data_dir)
    else:
        token = TokenSource(data_dir).current()
    print(token)
    return EXIT_OK


def cmd_pair(args: argparse.Namespace) -> int:
    cfg = config_of(args)
    host, port, secure, live = _address(args, cfg)
    token = TokenSource(data_dir_of(args, cfg)).current()
    public_url, auth = _public_url(args, cfg)
    signed_in_publicly = public_url is not None and auth != "token"
    if args.local or signed_in_publicly:
        public_url = None
    url = public_pairing_url(public_url, token) if public_url else pairing_url(host, port, token, tls=secure)
    if not live:
        print("the daemon is not running: this is the link it will use", file=sys.stderr)
    if args.json:
        emit_json({"url": url, "host": host, "port": port, "tls": secure, "token": token})
    else:
        print(url)
        if not args.no_qr:
            segno.make_qr(url).terminal(compact=True)
    if signed_in_publicly:
        how = "Cloudflare Access signs browsers in there" if auth == "cloudflare" else "http.auth is off"
        print(f"this is the local link; the public URL needs no pairing ({how})", file=sys.stderr)
    if public_url:
        print("this is the public URL's link; `m17bench pair --local` gives the listen address's", file=sys.stderr)
        return EXIT_OK
    if not secure and not ipaddress.ip_address(host).is_loopback:
        print(f"m17bench: warning: {PLAIN_HTTP_LAN}", file=sys.stderr)
    if ipaddress.ip_address(host).is_loopback:
        print("LAN is off: start with `m17bench serve --lan <address>` to pair a phone", file=sys.stderr)
    return EXIT_OK


def _server_names(path: Path) -> tuple[list[str], str] | None:
    try:
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (OSError, ValueError, x509.ExtensionNotFound):
        return None
    names = [str(a) for a in sans.get_values_for_type(x509.IPAddress)] + sans.get_values_for_type(x509.DNSName)
    return names, cert.not_valid_after_utc.isoformat()


def cmd_tls(args: argparse.Namespace) -> int:
    cfg = config_of(args)
    data_dir = data_dir_of(args, cfg)
    host = _address(args, cfg)[0]
    directory = bench_tls.tls_dir(data_dir)
    if args.action == "show":
        ca = directory / "ca.pem"
        if not ca.is_file():
            raise CliError(f"there is no bench CA in {directory} yet: run `m17bench tls setup`")
        files = bench_tls.TlsFiles(directory / "server.pem", directory / "server-key.pem", ca)
    elif args.action == "rotate-ca":
        if not args.yes:
            raise CliError(
                "rotating makes a new CA: every phone and browser that installed the old one must install the new "
                "one. Run it again with --yes to go ahead"
            )
        files = bench_tls.rotate_ca(data_dir, host)
        print("New bench CA made. Every phone must install it again; restart a running daemon.", file=sys.stderr)
    else:
        files = bench_tls.ensure(data_dir, host)

    pem = files.ca.read_bytes()
    try:
        fingerprint, expires = bench_tls.fingerprint(pem), bench_tls.not_after(pem)
    except ValueError:
        raise CliError(f"the bench CA certificate {files.ca} is damaged: run `m17bench tls rotate-ca --yes`") from None
    written = None
    if args.action == "ca" and args.output:
        written = Path(args.output).expanduser()
        written.write_bytes(bench_tls.to_der(pem) if args.der else pem)
    elif args.output or args.der:
        raise CliError("-o and --der go with `m17bench tls ca`")

    server = _server_names(files.cert)
    if args.json:
        emit_json(
            {
                "path": str(files.ca),
                "fingerprint": fingerprint,
                "not_after": expires,
                "written": str(written) if written else None,
                "server": {"names": server[0], "not_after": server[1]} if server else None,
            }
        )
        return EXIT_OK
    print(f"CA certificate: {files.ca}")
    print(f"SHA-256:        {fingerprint}")
    print(f"Expires:        {expires}")
    if server:
        print(f"Server names:   {', '.join(server[0])} (expires {server[1]})")
    if written:
        print(f"Wrote {'DER' if args.der else 'PEM'} to {written}")
    return EXIT_OK
