"""Cross-platform local IPv4 discovery for Wi-Fi, hotspot, and Ethernet interfaces."""

from __future__ import annotations

import ipaddress
import platform
import socket
import subprocess
from typing import List, Dict


def _is_usable_ipv4(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ipaddress.AddressValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    return True


def _get_default_route_ip() -> str | None:
    """Ask the OS routing table which local IP faces outward (no packets are sent)."""
    for target in (("192.168.1.1", 80), ("10.0.0.1", 80), ("8.8.8.8", 80)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(target)
                ip = s.getsockname()[0]
                if _is_usable_ipv4(ip):
                    return ip
        except OSError:
            continue
    return None


def list_local_ips() -> List[Dict[str, str]]:
    """Return usable local IPv4 addresses sorted with the most likely Wi-Fi/LAN IP first."""
    seen: set[str] = set()
    results: List[Dict[str, str]] = []

    default_ip = _get_default_route_ip()
    if default_ip:
        seen.add(default_ip)
        results.append({"ip": default_ip, "label": "Primary / Wi-Fi"})

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip not in seen and _is_usable_ipv4(ip):
                seen.add(ip)
                results.append({"ip": ip, "label": "Local Interface"})
    except OSError:
        pass

    # Fallback on Unix/macOS when hostname resolves only to 127.0.0.1
    if not results and platform.system() != "Windows":
        try:
            out = subprocess.check_output(["hostname", "-I"], text=True, timeout=2)
            for token in out.split():
                if token not in seen and _is_usable_ipv4(token):
                    seen.add(token)
                    results.append({"ip": token, "label": "Local Interface"})
        except (OSError, subprocess.SubprocessError):
            pass

    if not results:
        results.append({"ip": "127.0.0.1", "label": "Loopback Only (no Wi-Fi detected)"})

    return results
