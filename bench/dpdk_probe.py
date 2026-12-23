"""Read-only Azure data path checks, also run as a standalone script by Ansible."""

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


def server_device(interface):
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
        raise ValueError(f"{vf.name}: unsupported Azure DPDK device {device.name} ({driver})")
    queues = min(len(list((vf / "queues").glob(pattern))) for pattern in ("rx-*", "tx-*"))
    if not queues:
        raise ValueError(f"{vf.name}: no RX/TX queue pairs")
    return dict(vf=vf.name, pci=device.name, driver=driver, pmd=pmd, queues=queues)


def main():
    role, management_ip, data_ip, data_mac, peer = sys.argv[1:]
    interfaces = json.loads(subprocess.check_output(["ip", "-j", "addr", "show"], timeout=10))
    route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", peer], timeout=10))
    name = data_interface(interfaces, route, management_ip, data_ip, data_mac)
    facts = dict(interface=name, ip=data_ip, mac=data_mac)
    if role == "vm1":
        facts.update(server_device(Path("/sys/class/net") / name))
    print(json.dumps(facts))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
