"""Read-only RDMA device and provider limits, also run standalone by Ansible."""

import errno
import json
import os
import re
import resource
import subprocess
import sys


def verbs_limits(text):
    fields = ("max_qp", "max_qp_wr", "max_cq", "max_cqe", "max_mr", "max_mr_size",
              "max_qp_rd_atom", "max_qp_init_rd_atom")
    values = dict(re.findall(r"^\s*(\w+):\s*(0x[0-9a-fA-F]+|\d+)\s*$", text, re.M))
    if "max_sge" in values:
        fields += ("max_sge",)
    missing = set(fields) - values.keys()
    if missing:
        raise ValueError(f"ibv_devinfo missing limits: {sorted(missing)}")
    return {key: int(values[key], 0) for key in fields}


def fabric_limits(text):
    # fi_info repeats the domain for each address format. Only keep stable
    # capability fields, not addresses, handles or runtime counters.
    values = {}
    section = ""
    for line in text.splitlines():
        key, sep, value = line.strip().partition(":")
        if key == "fi_info" and values:
            break
        if key.startswith("fi_") and key.endswith("_attr"):
            section = key
        elif sep and value:
            values[section, key] = value.strip()

    def field(section, name):
        if (section, name) not in values:
            raise ValueError(f"fi_info missing {section} {name}")
        return values[section, name]

    def flags(section, name):
        return set(re.findall(r"FI_\w+", field(section, name)))

    tx, rx = "fi_tx_attr", "fi_rx_attr"
    mr_mode = flags("fi_domain_attr", "mr_mode")
    if "FI_LOCAL_MR" in flags("", "mode"):
        mr_mode.add("FI_MR_LOCAL")
    return dict(tx=int(field(tx, "size")), rx=int(field(rx, "size")),
                protocol=field("fi_ep_attr", "protocol"),
                max_msg_size=int(field("fi_ep_attr", "max_msg_size")),
                max_order_waw_size=int(field("fi_ep_attr", "max_order_waw_size")),
                threading=field("fi_domain_attr", "threading"),
                cq_data_size=int(field("fi_domain_attr", "cq_data_size")),
                mr_mode=sorted(mr_mode),
                caps=sorted(flags("", "caps")),
                posted="FI_RX_CQ_DATA" in (flags("", "mode") | flags(rx, "mode")),
                order=sorted(flags(tx, "msg_order") & flags(rx, "msg_order")))


def discover(address, fabric, device=None):
    def output(*cmd):
        return subprocess.check_output(cmd, text=True, timeout=15)

    links = json.loads(output("rdma", "-j", "link", "show"))
    active = [link for link in links if link["state"] == "ACTIVE"]
    if device is None and active:
        route, = json.loads(output("ip", "-j", "route", "get", address))
        netdev = route["dev"]
        if route.get("type") == "local":
            interfaces = json.loads(output("ip", "-j", "addr", "show"))
            netdev = next((n["ifname"] for n in interfaces
                           if any(a["local"] == route["dst"] for a in n["addr_info"])), None)
        matches = {link["ifname"] for link in active if netdev and link.get("netdev") == netdev}
        if len(matches) == 1:
            device = matches.pop()
        elif len(active) == 1 and not active[0].get("netdev"):
            device = active[0]["ifname"]
        elif len(matches) > 1:
            raise ValueError(f"ambiguous RDMA devices for {netdev}: {matches}")

    devices = {}
    for name in sorted({link["ifname"] for link in active}):
        if name != device and not fabric:
            continue
        limits = verbs_limits(output("ibv_devinfo", "-v", "-d", name))
        if fabric:
            result = subprocess.run(["fi_info", "-p", "verbs", "-t", "FI_EP_MSG", "-d", name,
                                     "-m", "FI_RX_CQ_DATA", "-v"],
                                    text=True, capture_output=True, timeout=15)
            if result.returncode == 0:
                limits["fabric"] = fabric_limits(result.stdout)
            elif result.returncode != errno.ENODATA:
                raise RuntimeError(f"fi_info failed for {name}: {result.stderr.strip()}")
        devices[name] = limits
    return dict(device=device, devices=devices,
                memlock_bytes=resource.getrlimit(resource.RLIMIT_MEMLOCK)[0])


if __name__ == "__main__":
    if os.environ.get("BENCH_VERBS_PROVIDER") == "libmana-2e9811b6-rdmav59.so":
        os.environ["RDMAV_DRIVERS"] = os.path.expanduser("~/bin/libmana-2e9811b6")
    print(json.dumps(discover(sys.argv[1], "libfabric" in sys.argv[2].split(","))))
