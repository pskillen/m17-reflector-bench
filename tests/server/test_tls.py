"""The bench's CA, server certificate and listen-address rules. Loopback and made-up addresses only; no network."""

from __future__ import annotations

import datetime as dt
import ipaddress
import stat
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from m17bench import tls
from m17bench.config import resolve_tls
from m17bench.netaddr import LAN_NETWORKS, is_lan_or_loopback
from m17bench.server.runtime import BindError, bind_address

REFUSED = ["0.0.0.0", "::", "*", "", "8.8.8.8", "fe80::1%eth0", "::ffff:192.168.1.20", "localhost", "224.0.0.1"]
OUTSIDE_THE_CA = ["169.254.1.1", "fe80::1", "198.18.0.1", "192.0.2.1", "fc00::1"]  # private, but not the CA's ranges
ACCEPTED = ["127.0.0.1", "192.168.1.20", "10.1.2.3", "172.16.0.9", "fd00::1", "::1"]


@pytest.mark.parametrize("value", REFUSED)
def test_bind_address_refuses_wildcards_public_scoped_and_names(value: str) -> None:
    with pytest.raises(BindError):
        bind_address(value)


@pytest.mark.parametrize("value", ACCEPTED)
def test_bind_address_accepts_loopback_and_private(value: str) -> None:
    assert str(bind_address(value)) == str(ipaddress.ip_address(value))


@pytest.mark.parametrize("value", ["0.0.0.0", "::", "*", "8.8.8.8", "169.254.1.1", "fe80::1%eth0", "fd00::1%eth0"])
def test_check_bind_refuses_what_the_ca_cannot_vouch_for(value: str) -> None:
    with pytest.raises(tls.TlsError):
        tls.check_bind(value)


@pytest.mark.parametrize("value", ACCEPTED)
def test_check_bind_accepts_the_permitted_ranges(value: str) -> None:
    tls.check_bind(value)


@pytest.mark.parametrize("value", OUTSIDE_THE_CA)
def test_the_bind_rule_is_the_cas_ranges(value: str) -> None:
    assert not is_lan_or_loopback(value)
    with pytest.raises(BindError, match="private LAN or loopback"):
        bind_address(value)
    with pytest.raises(tls.TlsError):
        tls.check_bind(value)


def test_lan_networks_are_the_ca_constraints() -> None:
    assert tls.PERMITTED_NETWORKS == LAN_NETWORKS
    assert all(is_lan_or_loopback(value) for value in ACCEPTED)
    assert not is_lan_or_loopback("m17.example") and not is_lan_or_loopback("8.8.8.8")


def test_resolve_tls() -> None:
    assert resolve_tls("auto", "192.168.1.20") is True
    assert resolve_tls("auto", "127.0.0.1") is False
    assert resolve_tls("on", "127.0.0.1") is True
    assert resolve_tls("off", "192.168.1.20") is False


def _sans(path: Path) -> list[str]:
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return [str(a) for a in sans.get_values_for_type(x509.IPAddress)]


def test_ensure_makes_a_name_constrained_ca_and_a_server_cert(tmp_path: Path) -> None:
    files = tls.ensure(tmp_path, "192.168.1.20")
    assert files.ca == tmp_path / "tls" / "ca.pem"
    assert stat.S_IMODE((tmp_path / "tls").stat().st_mode) == 0o700
    assert stat.S_IMODE(files.key.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "tls" / "ca-key.pem").stat().st_mode) == 0o600

    ca = x509.load_pem_x509_certificate(files.ca.read_bytes())
    assert ca.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value.startswith("M17 Bench local CA (")
    ext = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert ext.critical
    permitted = {str(t.value) for t in ext.value.permitted_subtrees}
    assert permitted == set(tls.PERMITTED_NETWORKS) | {"localhost"}
    assert ext.value.excluded_subtrees is None
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca

    server = x509.load_pem_x509_certificate(files.cert.read_bytes())
    server.verify_directly_issued_by(ca)
    assert set(_sans(files.cert)) == {"192.168.1.20", "127.0.0.1"}
    assert server.not_valid_after_utc - server.not_valid_before_utc == dt.timedelta(days=tls.SERVER_DAYS)


def test_ensure_keeps_the_ca_and_reissues_the_server_cert_for_a_new_address(tmp_path: Path) -> None:
    first = tls.ensure(tmp_path, "192.168.1.20")
    ca_pem, server_pem = first.ca.read_bytes(), first.cert.read_bytes()
    assert tls.ensure(tmp_path, "192.168.1.20").cert.read_bytes() == server_pem  # still current: kept

    second = tls.ensure(tmp_path, "10.0.0.5")
    assert second.ca.read_bytes() == ca_pem
    assert second.cert.read_bytes() != server_pem
    assert "10.0.0.5" in _sans(second.cert)


def test_ensure_reissues_a_server_cert_near_expiry(tmp_path: Path) -> None:
    files = tls.ensure(tmp_path, "127.0.0.1")
    before = files.cert.read_bytes()
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=tls.SERVER_DAYS - 10)
    assert tls.ensure(tmp_path, "127.0.0.1", now=later).cert.read_bytes() != before


def test_rotate_ca_makes_a_new_ca(tmp_path: Path) -> None:
    old = tls.ensure(tmp_path, "127.0.0.1").ca.read_bytes()
    new = tls.rotate_ca(tmp_path, "127.0.0.1")
    assert new.ca.read_bytes() != old
    x509.load_pem_x509_certificate(new.cert.read_bytes()).verify_directly_issued_by(
        x509.load_pem_x509_certificate(new.ca.read_bytes())
    )


def test_fingerprint_and_der(tmp_path: Path) -> None:
    pem = tls.ensure(tmp_path, "127.0.0.1").ca.read_bytes()
    fp = tls.fingerprint(pem)
    assert len(fp.split(":")) == 32 and fp == fp.upper()
    assert x509.load_der_x509_certificate(tls.to_der(pem)).fingerprint(hashes.SHA256()).hex(":").upper() == fp


@pytest.mark.parametrize(("bind", "host"), [("192.168.1.20", "192.168.1.20:8770"), ("fd00::1", "[fd00::1]:8770")])
def test_the_host_check_takes_the_lan_address(tmp_path: Path, bind: str, host: str) -> None:
    from m17bench.secret import TokenSource
    from m17bench.server.auth import AuthMiddleware

    pattern = AuthMiddleware(None, bind=bind, tokens=TokenSource(tmp_path)).host_pattern
    assert pattern.fullmatch(host) and pattern.fullmatch("127.0.0.1:8770")
    assert not pattern.fullmatch("192.168.1.21:8770")
