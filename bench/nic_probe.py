"""Dedicated Azure NIC discovery and shared MANA checks. Standalone use is read-only."""

from contextlib import contextmanager
import fcntl
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import re
import subprocess
import sys


def data_interface(interfaces, route, management_ip, data_ip, data_mac):
    def owner(ip):
        matches = [nic for nic in interfaces if any(a["local"] == ip for a in nic["addr_info"])]
        if len(matches) != 1:
            raise ValueError(f"expected one interface with {ip}, found {len(matches)}")
        return matches[0]

    management = owner(management_ip)
    data = owner(data_ip)
    if data["ifname"] == management["ifname"] or data["address"] == management["address"]:
        raise ValueError("data interface must be distinct from the management interface")
    if data["address"] != data_mac:
        raise ValueError(f"{data['ifname']}: data MAC does not match inventory")
    if route["dev"] != data["ifname"] or route.get("prefsrc") != data_ip:
        raise ValueError(f"expected route to peer via {data['ifname']} from {data_ip}, got {route}")
    return data["ifname"]


def accelerated_device(interface):
    # Azure's synthetic netvsc NIC exposes the accelerated VF as a lower device.
    lowers = list(interface.glob("lower_*"))
    if len(lowers) > 1:
        raise ValueError(f"{interface.name}: ambiguous accelerated interfaces")
    vf = lowers[0].resolve() if lowers else interface
    if lowers and (vf / "address").read_text().strip() != (interface / "address").read_text().strip():
        raise ValueError(f"{vf.name}: accelerated VF MAC does not match {interface.name}")
    device = (vf / "device").resolve(strict=True)
    driver = (device / "driver").resolve(strict=True).name
    pmd = {"mana": "mana", "mlx5_core": "mlx5"}.get(driver)
    if not pmd or not re.fullmatch(r"[\da-f]{4}:[\da-f]{2}:[\da-f]{2}\.[0-7]", device.name):
        raise ValueError(f"{vf.name}: unsupported Azure device {device.name} ({driver})")
    queues = min(len(list((vf / "queues").glob(pattern))) for pattern in ("rx-*", "tx-*"))
    if not queues:
        raise ValueError(f"{vf.name}: no RX/TX queue pairs")
    return dict(vf=vf.name, pci=device.name, driver=driver, pmd=pmd, queues=queues)


def probe(mode, management_ip, data_ip, data_mac, peer):
    if mode not in ("device", "xdp"):
        raise ValueError(f"unexpected NIC probe mode: {mode}")
    network = IPv4Network(f"{data_ip}/24", strict=False)
    if IPv4Address(peer) not in network or peer == data_ip:
        raise ValueError(f"expected a distinct peer on the data subnet {network}")
    interfaces = json.loads(subprocess.check_output(["ip", "-j", "addr", "show"], timeout=10))
    route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", peer], timeout=10))
    name = data_interface(interfaces, route, management_ip, data_ip, data_mac)
    facts = dict(interface=name, ip=data_ip, mac=data_mac, gateway=str(network[1]),
                 management_ip=management_ip, peer=peer)
    facts.update(accelerated_device(Path("/sys/class/net") / name))
    if mode == "xdp" and facts["pmd"] == "mana":
        _, facts["rss"] = xdp_state(facts)
    return facts


def endpoint_options(args, peer):
    options = dict(zip(args[::2], args[1::2], strict=True))
    if "--connect" in options and options["--connect"].split(":")[0] != peer:
        raise ValueError("client destination does not match the verified peer")
    return options, options["--bind"].split(":")[0]


@contextmanager
def dedicated_mana(management_ip, peer, data_ip, mac, pci):
    with open("/run/net-bench-mana.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        device = probe("device", management_ip, data_ip, mac, peer)
        interface, vf = device["interface"], device["vf"]
        if device["pmd"] != "mana" or device["pci"] != pci or interface == vf:
            raise ValueError("expected a matching MANA VF under the dedicated data NIC")
        defaults = json.loads(subprocess.check_output(["ip", "-j", "-4", "route", "show", "default"], timeout=5))
        if not defaults or any(r.get("dev") in (interface, vf) for r in defaults):
            raise ValueError("refusing to release a default-route interface")
        for name in (interface, vf):
            if not int((Path("/sys/class/net") / name / "flags").read_text(), 16) & 1:
                raise ValueError(f"{name} is not administratively up")
        yield device


def xdp_rss(vf):
    rss, = json.loads(subprocess.check_output(["ethtool", "-j", "-x", vf], timeout=5))
    return rss


def round_robin_rss(table, queues):
    return (isinstance(table, list) and 0 < queues <= len(table)
            and all(type(q) is int and q == i % queues for i, q in enumerate(table)))


def qualified_xdp_rss(vf, rss, queues):
    # The Toeplitz selector masks by table length, not by worker count.
    if not isinstance(rss, dict):
        return False
    key = rss.get("rss-hash-key")
    table = rss.get("rss-indirection-table")
    transforms = rss.get("rss-input-transformation")
    return (rss.get("ifname") == vf and rss.get("rss-hash-function") == "toeplitz"
            and isinstance(key, list) and len(key) == 40
            and all(type(byte) is int and 0 <= byte <= 255 for byte in key)
            and round_robin_rss(table, queues) and len(table).bit_count() == 1 and len(table) <= 65536
            and isinstance(transforms, dict) and {"symmetric-xor", "symmetric-or-xor"} <= transforms.keys()
            and all(enabled is False for enabled in transforms.values()))


def xdp_state(device):
    interface, vf = device["interface"], device["vf"]
    for name in (interface, vf):
        info, = json.loads(subprocess.check_output(["ip", "-j", "-d", "link", "show", "dev", name], timeout=5))
        if "xdp" in info or info["mtu"] != 1500 or "UP" not in info["flags"]:
            raise ValueError(f"{name}: require an up, MTU 1500 interface without an XDP program")
        if name == vf and info.get("master") != interface:
            raise ValueError(f"{vf}: expected a VF of {interface}")
    addresses = json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show"], timeout=5))
    ips = [a for nic in addresses if nic["ifname"] in (interface, vf) for a in nic["addr_info"]]
    if (len(ips) != 1 or ips[0]["local"] != device["ip"] or ips[0]["prefixlen"] != 24
            or ips[0]["valid_life_time"] != 0xffffffff or ips[0]["preferred_life_time"] != 0xffffffff
            or ips[0].get("label") != interface or ips[0].get("noprefixroute")):
        raise ValueError(f"{interface}: expected one permanent data IPv4 /24")
    rss = xdp_rss(vf)
    if not round_robin_rss(rss.get("rss-indirection-table"), device["queues"]):
        raise ValueError(f"{vf}: cannot safely restore non-round-robin RSS")
    return ips[0], rss


if __name__ == "__main__":
    try:
        print(json.dumps(probe(*sys.argv[1:])))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
