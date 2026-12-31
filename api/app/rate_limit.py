"""Work out which client a request came from, for limits and logs."""

import ipaddress

from fastapi import Request


def _parse_trusted_networks(
    trusted_proxies: list[str],
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for entry in trusted_proxies:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            continue
    return networks


def _ip_in_networks(
    ip_str: str,
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def get_client_ip(request: Request, trusted_proxies: list[str]) -> str:
    peer_ip = request.client.host if request.client and request.client.host else "unknown"
    if not trusted_proxies:
        return peer_ip

    networks = _parse_trusted_networks(trusted_proxies)
    if not networks or not _ip_in_networks(peer_ip, networks):
        return peer_ip

    forwarded_for = request.headers.get("x-forwarded-for")
    if not forwarded_for:
        return peer_ip

    candidates = [part.strip() for part in forwarded_for.split(",") if part.strip()]
    for candidate in reversed(candidates):
        if not _ip_in_networks(candidate, networks):
            return candidate
    return candidates[0] if candidates else peer_ip
