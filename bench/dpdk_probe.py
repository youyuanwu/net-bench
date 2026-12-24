"""Azure data path checks. Standalone invocation by Ansible is read-only."""

from contextlib import contextmanager
import fcntl
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import UUID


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


def dpdk_device(interface):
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


def probe(mode, management_ip, data_ip, data_mac, peer):
    network = IPv4Network(f"{data_ip}/24", strict=False)
    if IPv4Address(peer) not in network or peer == data_ip:
        raise ValueError(f"expected a distinct peer on the DPDK data subnet {network}")
    interfaces = json.loads(subprocess.check_output(["ip", "-j", "addr", "show"], timeout=10))
    route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", peer], timeout=10))
    name = data_interface(interfaces, route, management_ip, data_ip, data_mac)
    facts = dict(interface=name, ip=data_ip, mac=data_mac, gateway=str(network[1]),
                 management_ip=management_ip, peer=peer)
    if mode in ("device", "xdp"):
        facts.update(dpdk_device(Path("/sys/class/net") / name))
        if mode == "xdp" and facts["pmd"] == "mana":
            _, facts["rss"] = xdp_state(facts)
    elif mode != "route":
        raise ValueError(f"unexpected DPDK probe mode: {mode}")
    return facts


def link(name, state):
    subprocess.run(["ip", "link", "set", "dev", name, state], check=True, timeout=5)


def restore(interface, vf, peer, data_ip):
    try:
        subprocess.run(["udevadm", "settle", "--timeout=5"], check=True, timeout=7)
    finally:
        try:
            link(interface, "up")
        finally:
            link(vf, "up")
    # Give networkd time to restore the DHCP address and connected route.
    deadline = time.monotonic() + 12
    while True:
        route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", peer], timeout=3))
        if (route.get("dev") == interface and route.get("prefsrc") == data_ip
                and (Path("/sys/class/net") / interface / f"lower_{vf}").exists()):
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{interface}: data route to {peer} was not restored")
        time.sleep(0.25)


@contextmanager
def netvsc_channel(interface):
    # Override only the selected VMBus instance, not the device class shared
    # with the SSH NIC. The PCI function stays bound to mana throughout.
    bus = Path("/sys/bus/vmbus")
    device = (Path("/sys/class/net") / interface / "device").resolve(strict=True)
    guid = str(UUID(device.name))
    kernel = bus / "drivers/hv_netvsc"
    uio = bus / "drivers/uio_hv_generic"
    override = device / "driver_override"
    driver = device / "driver"
    if ((bus / "devices" / guid).resolve(strict=True) != device
            or driver.resolve(strict=True) != kernel or override.read_text().strip() not in ("", "(null)")):
        raise ValueError(f"{interface}: expected an unmodified Hyper-V network channel")
    subprocess.run(["modprobe", "uio_hv_generic"], check=True, timeout=10)
    try:
        override.write_text("uio_hv_generic\n")
        (kernel / "unbind").write_text(guid)
        (uio / "bind").write_text(guid)
        yield guid
    finally:
        override.write_text("\n")
        if driver.resolve() == uio:
            (uio / "unbind").write_text(guid)
        if not driver.exists():
            (kernel / "bind").write_text(guid)
        if driver.resolve() != kernel:
            raise RuntimeError(f"{interface}: failed to restore hv_netvsc")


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


@contextmanager
def mana_handoff(management_ip, peer, args):
    options = dict(zip(args[::2], args[1::2], strict=True))
    data_ip = options["--bind"].split(":")[0]
    if "--connect" in options and options["--connect"].split(":")[0] != peer:
        raise ValueError("DPDK client destination does not match the verified peer")
    with dedicated_mana(management_ip, peer, data_ip, options["--mac"], options["--pci"]) as device:
        interface, vf = device["interface"], device["vf"]
        # MANA shares a PCI function between ports. Release only the data
        # vPort, never unbind the PCI driver or touch the management link.
        try:
            link(interface, "down")
            link(vf, "down")
            with netvsc_channel(interface) as guid:
                yield guid
        finally:
            restore(interface, vf, peer, data_ip)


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


@contextmanager
def xdp_handoff(management_ip, peer, mac, pci, args):
    options = dict(zip(args[::2], args[1::2], strict=True))
    data_ip = options["--bind"].split(":")[0]
    if "--connect" in options and options["--connect"].split(":")[0] != peer:
        raise ValueError("XDP client destination does not match the verified peer")
    with dedicated_mana(management_ip, peer, data_ip, mac, pci) as device:
        interface, vf = device["interface"], device["vf"]
        if options["--interface"] != vf:
            raise ValueError("XDP VF changed after discovery")
        address, rss = xdp_state(device)
        queues = int(options.get("--queues", "1"))
        if not 1 <= queues <= device["queues"]:
            raise ValueError(f"{vf}: requested {queues} XDP queues, available {device['queues']}")
        if queues > 1:
            if not qualified_xdp_rss(vf, rss, device["queues"]):
                raise ValueError(f"{vf}: expected round-robin MANA Toeplitz RSS")
            if "--mana-rss" not in options or json.loads(options["--mana-rss"]) != rss:
                raise ValueError(f"{vf}: XDP RSS changed after discovery")
        elif "--mana-rss" in options:
            raise ValueError("Single-queue XDP does not use --mana-rss")
        reduce_channels = queues < device["queues"]
        effective = rss
        cidr = f"{data_ip}/24"
        restore_ip = ["ip", "addr", "replace", cidr, "dev", interface]
        for key in ("broadcast", "metric"):
            if key in address:
                restore_ip.extend([key, str(address[key])])
        # MANA resets RSS on attachment, so every active channel must have a worker.
        try:
            if reduce_channels:
                # Linux rejects shrinking below a configured RSS table's highest queue.
                subprocess.run(["ethtool", "-X", vf, "equal", str(queues)], check=True, timeout=5)
                subprocess.run(["ethtool", "-L", vf, "combined", str(queues)], check=True, timeout=10)
                resized = dpdk_device(Path("/sys/class/net") / interface)
                if resized["vf"] != vf or resized["queues"] != queues:
                    raise RuntimeError(f"{vf}: failed to reduce to {queues} channels")
                effective = xdp_rss(vf)
                if queues == 1:
                    valid = round_robin_rss(effective.get("rss-indirection-table"), queues)
                else:
                    valid = qualified_xdp_rss(vf, effective, queues)
                if not valid:
                    raise RuntimeError(f"{vf}: invalid RSS after reducing to {queues} channels")
            try:
                subprocess.run(["ip", "addr", "del", cidr, "dev", interface], check=True, timeout=5)
                if json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show", "to",
                                                       f"{data_ip}/32"], timeout=5)):
                    raise RuntimeError(f"{data_ip} is still owned by Linux")
                yield effective if queues > 1 else None
            finally:
                subprocess.run(restore_ip, check=True, timeout=5)
        finally:
            if reduce_channels:
                try:
                    subprocess.run(["ethtool", "-L", vf, "combined", str(device["queues"])], check=True, timeout=10)
                finally:
                    subprocess.run(["ethtool", "-X", vf, "default"], check=True, timeout=5)
            recovered = probe("device", management_ip, data_ip, mac, peer)
            if recovered != device or xdp_state(recovered) != (address, rss):
                raise RuntimeError(f"{interface}: XDP data path was not restored")


if __name__ == "__main__":
    try:
        print(json.dumps(probe(*sys.argv[1:])))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
