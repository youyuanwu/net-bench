"""Resolve Azure management and benchmark NICs into a private Ansible inventory."""

import argparse
from ipaddress import IPv4Address
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def az(*args):
    return json.loads(subprocess.check_output(["az", *args, "-o", "json"], text=True, timeout=60))


def read_nic(group_id, vm, nic, *, rdma):
    # az network nic show can omit enableGuestRdma on older CLI profiles.
    url = f"{group_id}/providers/Microsoft.Network/networkInterfaces/{nic}?api-version=2026-07-01"
    props = az("rest", "--method", "get", "--url", url)["properties"]
    expected = f"{group_id}/providers/Microsoft.Compute/virtualMachines/{vm}"
    attached = (props.get("virtualMachine") or {}).get("id")
    if not attached or attached.lower() != expected.lower():
        raise ValueError(f"{nic} is not attached to {vm}")
    if props.get("enableAcceleratedNetworking") is not True:
        raise ValueError(f"{nic}: enableAcceleratedNetworking is not enabled")
    if rdma is not None and props.get("enableGuestRdma", False) is not rdma:
        raise ValueError(f"{nic}: expected enableGuestRdma={rdma}")
    configs = props.get("ipConfigurations") or []
    if len(configs) != 1:
        raise ValueError(f"{nic}: expected one IP configuration")
    config = configs[0]["properties"]
    if not config.get("privateIPAddress"):
        raise ValueError(f"{nic}: missing private address")
    return props, str(IPv4Address(config["privateIPAddress"])), (config.get("publicIPAddress") or {}).get("id")


def inventory(group, prefix, user, key, profile="rdma"):
    if profile not in ("rdma", "dpdk", "combined"):
        raise ValueError(f"unknown Azure profile: {profile}")
    group_id = az("group", "show", "--name", group, "--query", "id")
    hosts = {}
    private_ips = set()
    for i in range(2):
        vm = f"{prefix}-vm-{i}"
        nic = f"{prefix}-nic-{i}"
        primary, management_ip, public_id = read_nic(group_id, vm, nic, rdma=profile != "dpdk")
        if not public_id:
            raise ValueError(f"{nic}: missing public address")
        public = az("network", "public-ip", "show", "--ids", public_id, "--query", "ipAddress")
        if not public:
            raise ValueError(f"{nic}: public IP not allocated")
        host = dict(vm_name=vm, ansible_host=str(IPv4Address(public)))
        private_ips.add(management_ip)
        if profile != "rdma":
            data_nic = f"{prefix}-data-nic-{i}"
            # Existing combined pairs may also have Guest RDMA enabled on port 2.
            data, data_ip, data_public = read_nic(group_id, vm, data_nic,
                                                  rdma=None if profile == "combined" else False)
            if primary.get("primary") is not True or data.get("primary") is not False or data_public:
                raise ValueError(f"{data_nic}: expected a private secondary NIC on {vm}")
            mac = (data.get("macAddress") or "").lower().replace("-", ":")
            if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
                raise ValueError(f"{data_nic}: missing or invalid MAC address")
            host.update(management_ip=management_ip, data_ip=data_ip, data_mac=mac)
            private_ips.add(data_ip)
        if profile != "dpdk":
            host["rdma_ip"] = management_ip
        hosts[f"vm{i + 1}"] = host
    if len(private_ips) != (2 if profile == "rdma" else 4):
        raise ValueError("duplicate private address across Azure NICs")
    unique_fields = ("ansible_host",) if profile == "rdma" else ("ansible_host", "data_mac")
    for field in unique_fields:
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
    parser.add_argument("--profile", choices=("rdma", "dpdk", "combined"), default="rdma")
    args = parser.parse_args()
    data = inventory(args.group, args.prefix, args.user, args.key, args.profile)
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
