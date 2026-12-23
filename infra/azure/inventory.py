"""Resolve the two Azure Guest RDMA NICs into a private Ansible inventory."""

import argparse
from ipaddress import IPv4Address
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def az(*args):
    return json.loads(subprocess.check_output(["az", *args, "-o", "json"], text=True, timeout=60))


def inventory(group, prefix, user, key):
    group_id = az("group", "show", "--name", group, "--query", "id")
    hosts = {}
    for i in range(2):
        vm = f"{prefix}-vm-{i}"
        nic = f"{prefix}-nic-{i}"
        # az network nic show can omit enableGuestRdma on older CLI profiles.
        url = f"{group_id}/providers/Microsoft.Network/networkInterfaces/{nic}?api-version=2026-07-01"
        props = az("rest", "--method", "get", "--url", url)["properties"]
        expected = f"{group_id}/providers/Microsoft.Compute/virtualMachines/{vm}"
        attached = (props.get("virtualMachine") or {}).get("id")
        if not attached or attached.lower() != expected.lower():
            raise ValueError(f"{nic} is not attached to {vm}")
        for flag in ("enableGuestRdma", "enableAcceleratedNetworking"):
            if props.get(flag) is not True:
                raise ValueError(f"{nic}: {flag} is not enabled")
        configs = props.get("ipConfigurations") or []
        if len(configs) != 1:
            raise ValueError(f"{nic}: expected one IP configuration")
        config = configs[0]["properties"]
        public_id = (config.get("publicIPAddress") or {}).get("id")
        if not public_id or not config.get("privateIPAddress"):
            raise ValueError(f"{nic}: missing public or private address")
        public = az("network", "public-ip", "show", "--ids", public_id, "--query", "ipAddress")
        if not public:
            raise ValueError(f"{nic}: public IP not allocated")
        hosts[f"vm{i + 1}"] = dict(vm_name=vm, ansible_host=str(IPv4Address(public)),
                                  rdma_ip=str(IPv4Address(config["privateIPAddress"])))
    for field in ("ansible_host", "rdma_ip"):
        if hosts["vm1"][field] == hosts["vm2"][field]:
            raise ValueError(f"both VMs have the same {field}")
    return {"vms": {"hosts": hosts, "vars": {
        "ansible_user": user,
        "ansible_ssh_private_key_file": str(key.expanduser().resolve()),
        "ansible_ssh_common_args": "-o StrictHostKeyChecking=accept-new",
    }}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--key", required=True, type=Path)
    args = parser.parse_args()
    data = inventory(args.group, args.prefix, args.user, args.key)
    dest = Path(__file__).resolve().parents[2] / "build/inventory.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / dest.name
        path.touch(mode=0o600)
        path.write_text(json.dumps(data, indent=2) + "\n")
        path.replace(dest)
    print(f"Wrote {dest} for vm1 (server) and vm2 (client)")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
