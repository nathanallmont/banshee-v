"""The home network: loopback and private addresses only (AC3, AC14)."""

from __future__ import annotations

import ipaddress

HOME_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7", "fe80::/10")
)


def home_network(address: str | None) -> bool:
    """True for loopback, RFC 1918, IPv6 unique-local and IPv6 link-local addresses only."""
    if not address:
        return False
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or any(ip in network for network in HOME_NETWORKS)
