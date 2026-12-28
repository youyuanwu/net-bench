"""Whole-trial MANA observations. The snapshot probe also runs standalone over SSH."""

import json
from pathlib import Path
import re
import sys
import time

EVENTS = ("requester_rnr_nak", "responder_rnr_nak", "requester_timeout")
FAULTS = ("requester_retries_exceeded", "requester_rnr_nak_retries_exceeded", "total_fatal_error", "general_hw_error")
ROLES = ("server", "client")
IB_DEVICES = Path("/sys/class/infiniband")


def snapshot(device: str) -> dict:
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", device):
        raise ValueError(f"invalid MANA device: {device!r}")
    base = IB_DEVICES / device
    port = base / "ports/1"
    driver = (base / "device/driver").resolve(strict=True).name
    if driver != "mana" or (port / "state").read_text().strip() != "4: ACTIVE":
        raise ValueError(f"{device}/1 is not an active MANA port")
    values = {key: int((port / "hw_counters" / key).read_text()) for key in EVENTS + FAULTS}
    return dict(device=device, port=1, boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                monotonic_ns=time.monotonic_ns(), values=values)


def check_snapshot(data, device):
    if (not isinstance(data, dict) or not isinstance(device, str) or data.get("device") != device
            or type(data.get("port")) is not int or data["port"] != 1
            or not isinstance(data.get("boot_id"), str) or not data["boot_id"]
            or type(data.get("monotonic_ns")) is not int or data["monotonic_ns"] < 0
            or not isinstance(data.get("values"), dict)):
        raise ValueError(f"invalid MANA snapshot for {device}/1")
    for key in EVENTS + FAULTS:
        value = data["values"].get(key)
        if type(value) is not int or value < 0:
            raise ValueError(f"{device}/1: invalid MANA counter {key}={value!r}")


def read(directory):
    return {role: {phase: json.loads((directory / f"mana-{role}-{phase}.json").read_text())
                   for phase in ("before", "after")} for role in ROLES}


def deltas(point, sample):
    snapshots = sample.get("mana_snapshots")
    if point.get("mana_counters") != "port-1" or not isinstance(snapshots, dict):
        raise ValueError("expected whole-trial MANA port 1 snapshots")
    result = {}
    for role in ROLES:
        pair = snapshots.get(role)
        if not isinstance(pair, dict):
            raise ValueError(f"missing {role} MANA snapshots")
        for phase in ("before", "after"):
            check_snapshot(pair.get(phase), point.get(f"{role}_device"))
        before, after = pair["before"], pair["after"]
        if before["boot_id"] != after["boot_id"] or before["monotonic_ns"] >= after["monotonic_ns"]:
            raise ValueError(f"{role}: MANA snapshots span a reboot or are out of order")
        for key in EVENTS + FAULTS:
            delta = after["values"][key] - before["values"][key]
            if delta < 0:
                raise ValueError(f"{role}: MANA counter {key} reset during trial")
            if key in FAULTS and delta:
                raise ValueError(f"{role}: MANA fault {key} increased by {delta}")
            result[f"{role}_{key}"] = delta
    return result


if __name__ == "__main__":
    print(json.dumps(snapshot(sys.argv[1])))
