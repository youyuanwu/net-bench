"""Temporary AF_XDP channel and data-address ownership on a Linux MANA VF."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess

import nic_probe


@contextmanager
def channels(device, queues, rss):
    if queues == device["queues"]:
        yield rss
        return

    # Attachment resets RSS. Remove high queue references before shrinking channels.
    vf = device["vf"]
    try:
        subprocess.run(["ethtool", "-X", vf, "equal", str(queues)], check=True, timeout=5)
        subprocess.run(["ethtool", "-L", vf, "combined", str(queues)], check=True, timeout=10)
        resized = nic_probe.accelerated_device(Path("/sys/class/net") / device["interface"])
        if resized["vf"] != vf or resized["queues"] != queues:
            raise RuntimeError(f"{vf}: failed to reduce to {queues} channels")
        effective = nic_probe.xdp_rss(vf)
        if queues == 1:
            valid = nic_probe.round_robin_rss(effective.get("rss-indirection-table"), queues)
        else:
            valid = nic_probe.qualified_xdp_rss(vf, effective, queues)
        if not valid:
            raise RuntimeError(f"{vf}: invalid RSS after reducing to {queues} channels")
        yield effective
    finally:
        try:
            subprocess.run(["ethtool", "-L", vf, "combined", str(device["queues"])], check=True, timeout=10)
        finally:
            subprocess.run(["ethtool", "-X", vf, "default"], check=True, timeout=5)


@contextmanager
def release_address(interface, address):
    data_ip = address["local"]
    cidr = f"{data_ip}/24"
    restore_ip = ["ip", "addr", "replace", cidr, "dev", interface]
    for key in ("broadcast", "metric"):
        if key in address:
            restore_ip.extend([key, str(address[key])])
    try:
        subprocess.run(["ip", "addr", "del", cidr, "dev", interface], check=True, timeout=5)
        if json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show", "to",
                                               f"{data_ip}/32"], timeout=5)):
            raise RuntimeError(f"{data_ip} is still owned by Linux")
        yield
    finally:
        subprocess.run(restore_ip, check=True, timeout=5)


@contextmanager
def handoff(management_ip, peer, mac, pci, args):
    options, data_ip = nic_probe.endpoint_options(args, peer)
    with nic_probe.dedicated_mana(management_ip, peer, data_ip, mac, pci) as device:
        interface, vf = device["interface"], device["vf"]
        if options["--interface"] != vf:
            raise ValueError("XDP VF changed after discovery")
        address, rss = nic_probe.xdp_state(device)
        queues = int(options.get("--queues", "1"))
        if not 1 <= queues <= device["queues"]:
            raise ValueError(f"{vf}: requested {queues} XDP queues, available {device['queues']}")
        if queues > 1:
            if not nic_probe.qualified_xdp_rss(vf, rss, device["queues"]):
                raise ValueError(f"{vf}: expected round-robin MANA Toeplitz RSS")
            if "--mana-rss" not in options or json.loads(options["--mana-rss"]) != rss:
                raise ValueError(f"{vf}: XDP RSS changed after discovery")
        elif "--mana-rss" in options:
            raise ValueError("Single-queue XDP does not use --mana-rss")
        try:
            with channels(device, queues, rss) as effective, release_address(interface, address):
                yield effective if queues > 1 else None
        finally:
            recovered = nic_probe.probe("device", management_ip, data_ip, mac, peer)
            if recovered != device or nic_probe.xdp_state(recovered) != (address, rss):
                raise RuntimeError(f"{interface}: XDP data path was not restored")
