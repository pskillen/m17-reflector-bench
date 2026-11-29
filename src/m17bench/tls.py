"""The bench's own certificate authority and the server certificate it signs, under ``<data>/tls/``.

A phone's browser only offers some features on a secure page, so a LAN listener serves HTTPS. The certificates are
made here, in-process (no external command). The CA can only vouch for private addresses and ``localhost``: its name
constraints are critical, so a stolen CA key cannot vouch for a public site.

Lifted from the owner's mm9pdy-sdr-workbench (``workbench/tls.py``, commit b0ceac0), with the bench's names.
"""

import datetime as dt
import ipaddress
import os
import socket
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

PERMITTED_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fd00::/8")
PERMITTED_DNS = "localhost"
_CA_CN_PREFIX = "M17 Bench local CA ("
_CA_CN_SUFFIX = ")"
_CA_CN_HOST_MAX = 64 - len(_CA_CN_PREFIX) - len(_CA_CN_SUFFIX)
CA_DAYS = 3650
SERVER_DAYS = 397
RENEW_BEFORE = dt.timedelta(days=30)
_BACKDATE = dt.timedelta(minutes=5)  # a phone's clock may be a little behind


class TlsError(ValueError):
    pass


@dataclass(frozen=True)
class TlsFiles:
    cert: Path  # the server certificate
    key: Path
    ca: Path  # the CA certificate (public; the phone installs it)


def tls_dir(data_dir: Path) -> Path:
    return data_dir / "tls"


def _networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(net) for net in PERMITTED_NETWORKS]


def _check_dir(path: Path) -> None:
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.mkdir(mode=0o700)
        os.chmod(path, 0o700)
        return
    if not stat.S_ISDIR(info.st_mode):
        raise TlsError(f"certificate folder must be a real folder: move {path} aside and run m17bench tls setup")
    if info.st_uid != os.getuid():
        raise TlsError(f"certificate folder has the wrong owner: run sudo chown {os.getuid()} -- '{path}'")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise TlsError(f"certificate folder must have mode 0700: run chmod 700 '{path}'")


def _read_key_file(path: Path) -> bytes:
    """Read a private key the way the pairing secret is read: a regular file, ours, mode 0600."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise
    except OSError:
        raise TlsError(f"{path.name} must be a regular file: move {path} aside and run m17bench tls setup") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise TlsError(f"{path.name} must be a regular file: move {path} aside and run m17bench tls setup")
        if info.st_uid != os.getuid():
            raise TlsError(f"{path.name} has the wrong owner: run sudo chown {os.getuid()} -- '{path}'")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise TlsError(f"{path.name} must have mode 0600: run chmod 600 '{path}'")
        return handle.read()


def _write(path: Path, data: bytes, mode: int) -> None:
    temp = path.with_name(f".{path.name}.new")
    temp.unlink(missing_ok=True)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def check_bind(bind: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The bind address as an address the CA may vouch for, or a plain error."""
    try:
        address = ipaddress.ip_address(bind)
    except ValueError:
        raise TlsError(f"HTTPS needs a numeric listen address: {bind}") from None
    if isinstance(address, ipaddress.IPv6Address) and (address.scope_id or address.ipv4_mapped):
        raise TlsError(f"HTTPS needs an unscoped IPv6 address or a native IPv4 address: {bind}")
    if not any(address in net for net in _networks()):
        raise TlsError(
            "The bench CA only vouches for 10.x, 172.16-31.x, 192.168.x, 127.x, ::1 and fd00::/8 addresses, "
            f"not {bind}: use one of those, or start with --no-tls"
        )
    return address


def _make_ca() -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    host = (socket.gethostname() or "this computer")[:_CA_CN_HOST_MAX]
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, f"{_CA_CN_PREFIX}{host}{_CA_CN_SUFFIX}"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "M17 Bench"),
        ]
    )
    start = dt.datetime.now(dt.UTC) - _BACKDATE
    constraints = x509.NameConstraints(
        permitted_subtrees=[x509.IPAddress(net) for net in _networks()] + [x509.DNSName(PERMITTED_DNS)],
        excluded_subtrees=None,
    )
    usage = x509.KeyUsage(
        digital_signature=False,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + dt.timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(usage, critical=True)
        .add_extension(constraints, critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return cert, key


def _make_server(
    ca: x509.Certificate, ca_key: ec.EllipticCurvePrivateKey, bind: str, now: dt.datetime
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    addresses = [ipaddress.ip_address(bind)]
    if ipaddress.ip_address("127.0.0.1") not in addresses:
        addresses.append(ipaddress.ip_address("127.0.0.1"))
    sans = [x509.IPAddress(address) for address in addresses] + [x509.DNSName("localhost")]
    ca_ski = ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    usage = x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=False,
        crl_sign=False,
        encipher_only=False,
        decipher_only=False,
    )
    start = now - _BACKDATE
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, bind)]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + dt.timedelta(days=SERVER_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(usage, critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    return cert, key


def _load_ca(directory: Path) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey] | None:
    """The stored CA, or None when it is not there (make a new one). A damaged or unsafe one is an error."""
    try:
        key_bytes = _read_key_file(directory / "ca-key.pem")
        cert_bytes = (directory / "ca.pem").read_bytes()
    except FileNotFoundError:
        return None
    try:
        key = serialization.load_pem_private_key(key_bytes, password=None)
        cert = x509.load_pem_x509_certificate(cert_bytes)
    except ValueError as exc:
        raise TlsError(
            f"Could not read the bench CA in {directory}: {exc}. "
            "Run m17bench tls rotate-ca --yes (every phone then needs the new CA)"
        ) from None
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise TlsError("ca-key.pem is not an EC key: run m17bench tls rotate-ca --yes")
    if cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    ) != key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo):
        raise TlsError(
            "The bench CA certificate and ca-key.pem do not match: run m17bench tls rotate-ca --yes "
            "(every phone then needs the new CA)"
        )
    return cert, key


def _server_is_current(directory: Path, ca: x509.Certificate, bind: str, now: dt.datetime) -> bool:
    try:
        key_bytes = _read_key_file(directory / "server-key.pem")
        cert = x509.load_pem_x509_certificate((directory / "server.pem").read_bytes())
        key = serialization.load_pem_private_key(key_bytes, password=None)
    except TlsError:
        raise
    except (FileNotFoundError, ValueError):
        return False
    try:
        cert.verify_directly_issued_by(ca)  # not the current CA (after a rotation) raises
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (ValueError, TypeError, InvalidSignature, x509.ExtensionNotFound):
        return False
    if ipaddress.ip_address(bind) not in sans.get_values_for_type(x509.IPAddress):
        return False
    if cert.not_valid_after_utc - now < RENEW_BEFORE or cert.not_valid_before_utc > now:
        return False
    return cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    ) == key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _store_server(directory: Path, ca: x509.Certificate, ca_key, bind: str, now: dt.datetime) -> None:
    cert, key = _make_server(ca, ca_key, bind, now)
    _write(directory / "server-key.pem", _key_pem(key), 0o600)
    _write(directory / "server.pem", cert.public_bytes(serialization.Encoding.PEM), 0o644)


def _files(directory: Path) -> TlsFiles:
    return TlsFiles(directory / "server.pem", directory / "server-key.pem", directory / "ca.pem")


def ensure(data_dir: Path, bind: str, *, now: dt.datetime | None = None) -> TlsFiles:
    """Make the CA and a server certificate for `bind` when missing; reissue the server certificate (never the CA)
    when `bind` is not in its names or it expires within 30 days."""
    check_bind(bind)
    when = now if now is not None else dt.datetime.now(dt.UTC)
    directory = tls_dir(data_dir)
    _check_dir(directory)
    ca_pem = directory / "ca.pem"
    loaded = _load_ca(directory)
    if loaded is None:
        if ca_pem.is_file():
            print("Made a new bench CA: every phone must install it again.", file=sys.stderr, flush=True)
        ca, ca_key = _make_ca()
        _write(directory / "ca-key.pem", _key_pem(ca_key), 0o600)
        _write(directory / "ca.pem", ca.public_bytes(serialization.Encoding.PEM), 0o644)
    else:
        ca, ca_key = loaded
        if ca.not_valid_after_utc <= when:
            raise TlsError("The bench CA has expired: run m17bench tls rotate-ca --yes (phones need the new CA)")
    if loaded is None or not _server_is_current(directory, ca, bind, when):
        _store_server(directory, ca, ca_key, bind, when)
    return _files(directory)


def rotate_ca(data_dir: Path, bind: str) -> TlsFiles:
    """A new CA and server certificate. Every phone must install the new CA."""
    check_bind(bind)
    directory = tls_dir(data_dir)
    _check_dir(directory)
    ca, ca_key = _make_ca()
    _write(directory / "ca-key.pem", _key_pem(ca_key), 0o600)
    _write(directory / "ca.pem", ca.public_bytes(serialization.Encoding.PEM), 0o644)
    _store_server(directory, ca, ca_key, bind, dt.datetime.now(dt.UTC))
    return _files(directory)


def fingerprint(ca_pem: bytes) -> str:
    """SHA-256 of the certificate, as colon-separated upper-case hex (the form Android and Chrome show)."""
    return x509.load_pem_x509_certificate(ca_pem).fingerprint(hashes.SHA256()).hex(":").upper()


def not_after(ca_pem: bytes) -> str:
    return x509.load_pem_x509_certificate(ca_pem).not_valid_after_utc.isoformat()


def to_der(ca_pem: bytes) -> bytes:
    """The same certificate as DER (`.crt`): Android's certificate picker may refuse a `.pem`."""
    return x509.load_pem_x509_certificate(ca_pem).public_bytes(serialization.Encoding.DER)
