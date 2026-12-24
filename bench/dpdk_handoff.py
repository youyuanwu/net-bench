"""Temporary NetVSC channel ownership for a DPDK endpoint."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import time
from uuid import UUID

import nic_probe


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
def handoff(management_ip, peer, args):
    options, data_ip = nic_probe.endpoint_options(args, peer)
    with nic_probe.dedicated_mana(management_ip, peer, data_ip, options["--mac"], options["--pci"]) as device:
        interface, vf = device["interface"], device["vf"]
        try:
            link(interface, "down")
            link(vf, "down")
            with netvsc_channel(interface) as guid:
                yield guid
        finally:
            restore(interface, vf, peer, data_ip)
