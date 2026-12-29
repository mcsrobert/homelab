#!/usr/bin/env python3
"""Wait until the pinned IPv4 and permanent global IPv6 ULA are ready on one interface."""

import ipaddress
import json
import subprocess
import sys
import time


def parse_interface_state(raw_json, ipv4, ipv6, prefixlen):
    target_v4 = ipaddress.IPv4Address(ipv4)
    target_v6 = ipaddress.IPv6Address(ipv6)
    interfaces = json.loads(raw_json)
    matched = []
    for iface in interfaces:
        if iface.get("ifname") == "lo":
            continue
        addr_info = iface.get("addr_info") or []
        has_v4 = any(
            info.get("family") == "inet"
            and info.get("local")
            and ipaddress.IPv4Address(info["local"]) == target_v4
            for info in addr_info
        )
        if has_v4:
            matched.append(iface)
    if len(matched) != 1:
        return False, f"expected 1 interface with {target_v4}, found {len(matched)}"

    iface = matched[0]
    ifname = iface.get("ifname", "?")
    for info in iface.get("addr_info") or []:
        if info.get("family") != "inet6" or not info.get("local"):
            continue
        try:
            addr = ipaddress.IPv6Address(info["local"])
        except ValueError:
            continue
        if addr != target_v6 or info.get("prefixlen") != prefixlen:
            continue
        if info.get("dadfailed"):
            return None, f"{target_v6}/{prefixlen} on {ifname} failed duplicate address detection"
        if (
            info.get("scope") == "global"
            and not info.get("dynamic", False)
            and not info.get("tentative", False)
            and not info.get("deprecated", False)
            and not info.get("temporary", False)
            and not info.get("optimistic", False)
            and info.get("valid_life_time", 1) != 0
        ):
            return True, f"{target_v4} and permanent {target_v6}/{prefixlen} ready on {ifname}"
        return False, f"{target_v6}/{prefixlen} on {ifname} is not yet permanent/non-tentative global"
    return False, f"{target_v6}/{prefixlen} not yet present on {ifname}"


def main(argv):
    if len(argv) != 5:
        sys.stderr.write(f"Usage: {argv[0]} <ipv4> <ipv6> <prefixlen> <timeout_seconds>\n")
        return 2
    ipv4, ipv6 = argv[1], argv[2]
    prefixlen = int(argv[3])
    timeout = float(argv[4])
    deadline = time.monotonic() + timeout
    last_reason = "no check completed"
    while True:
        proc = subprocess.run(["ip", "-j", "addr", "show"], capture_output=True, text=True)
        if proc.returncode == 0:
            ready, last_reason = parse_interface_state(proc.stdout, ipv4, ipv6, prefixlen)
            if ready is True:
                return 0
            if ready is None:
                sys.stderr.write(f"wait-k3s-node-ip: {last_reason}\n")
                return 1
        else:
            last_reason = f"ip -j addr show failed: {proc.stderr.strip()}"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            sys.stderr.write(f"wait-k3s-node-ip: timed out after {timeout:g}s: {last_reason}\n")
            return 1
        time.sleep(min(0.5, remaining))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
