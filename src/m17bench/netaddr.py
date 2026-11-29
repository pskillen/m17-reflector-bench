"""The address ranges the bench treats as its own LAN: loopback and the private ranges its CA may vouch for.

One list serves three checks: where ``serve`` may listen, which names the bench CA's constraints permit, and (from the
transmit guard) which reflectors count as local rather than public.
"""

from __future__ import annotations

import ipaddress

LAN_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fd00::/8")
_NETWORKS = tuple(ipaddress.ip_network(net) for net in LAN_NETWORKS)


def is_lan_or_loopback(address: str) -> bool:
    """Whether ``address`` (a numeric IPv4 or IPv6 address) falls in ``LAN_NETWORKS``. A name or bad text is False."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip.version == net.version and ip in net for net in _NETWORKS)
