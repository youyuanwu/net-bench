"""Read-only benchmark host discovery. Ansible runs this file without the workspace."""

import hashlib
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import platform
import re
import shutil
from statistics import median
import subprocess
import sys


def topology(cpus, text):
    physical = {}
    nodes = set()
    for row in text.splitlines():
        if not row or row.startswith("#"):
            continue
        cpu, core, socket, node = row.split(",")
        if int(cpu) in cpus:
            physical.setdefault((core, socket), int(cpu))
            if node:
                nodes.add(node)
    return list(physical.values()), len(nodes)


def cpu_quota(root=Path("/sys/fs/cgroup"), membership=Path("/proc/self/cgroup")):
    """Whole cores permitted by the tightest visible cgroup v2 CPU limit."""
    entry = next((s[3:] for s in membership.read_text().splitlines() if s.startswith("0::")), None)
    if entry is None:
        return None
    limit = None
    group = root / os.path.normpath(entry).lstrip("/")
    while group.is_relative_to(root):
        path = group / "cpu.max"
        if path.is_file():
            quota, period = path.read_text().split()
            if quota != "max":
                count = int(quota) // int(period)
                limit = count if limit is None else min(count, limit)
        group = group.parent
    return limit


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as binary:
        for chunk in iter(lambda: binary.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def rdma_devices():
    def read(path):
        return path.read_text().strip() if path.is_file() else None

    devices = {}
    for dev in sorted(Path("/sys/class/infiniband").glob("*")):
        driver = dev / "device/driver"
        devices[dev.name] = dict(driver=driver.resolve().name if driver.exists() else None,
                                 version=read(driver / "module/version"), firmware=read(dev / "fw_ver"))
    return devices


def data_nics(families, path, cpus, physical, pages):
    facts = {}
    if "xdp" in families:
        facts["xdp"] = dict(path, cpus=sorted(cpus), rss=path.get("rss"))
    if "dpdk" in families:
        free = Path("/sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages")
        version = subprocess.check_output(["pkg-config", "--modversion", "libdpdk"], text=True).strip()
        if version.split(".")[:2] != ["25", "11"] or not os.path.ismount("/dev/hugepages"):
            raise ValueError("Expected DPDK 25.11 and mounted hugepages; prepare the selected DPDK endpoints")
        facts["dpdk"] = dict(path, cpus=physical, version=version, required_pages=int(pages),
                             free_pages=int(free.read_text()))
        facts["dpdk"].pop("rss", None)
    return facts


MANA_VERSION = "61.0-2ubuntu3"
MANA_PROVIDER = "libmana-2e9811b6-rdmav59.so"


def mana_packages(devices):
    if not any(dev["driver"] == "mana" for dev in devices.values()) or not shutil.which("dpkg-query"):
        return {}
    provider, verbs = subprocess.check_output(
        ["dpkg-query", "-W", "-f=${Version}\\n", "ibverbs-providers", "libibverbs1"], text=True).splitlines()
    return dict(ibverbs_providers=provider, libibverbs=verbs)


def needs_mana_libraries(packages):
    if packages.get("ibverbs_providers") != MANA_VERSION:
        return False
    version = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", "librdmacm1t64"], text=True)
    if version != MANA_VERSION or packages["libibverbs"] != MANA_VERSION:
        raise ValueError(f"MANA requires matching Ubuntu rdma-core packages at {MANA_VERSION}")
    return True


def verify_mana_libraries(devices, role, expected):
    provider = Path.home() / "bin" / MANA_PROVIDER
    directory = Path.home() / "bin/mana-rsocket"
    library = directory / "librdmacm.so.1"
    if (not provider.is_file() or provider.is_symlink() or not library.is_file()
            or library.is_symlink() or list(directory.iterdir()) != [library]):
        raise ValueError("Incomplete MANA library deployment; run just deploy")
    actual = dict(file=provider.name, sha256=digest(provider), rsocket_sha256=digest(library))
    if actual != expected:
        raise ValueError("MANA libraries differ from the deployment manifest; run just deploy")
    # libibverbs can warn and fall back to the system driver on a load failure.
    probe = subprocess.run(["ibv_devices"], capture_output=True, text=True, check=True,
                           env=dict(os.environ, RDMAV_DRIVERS=str(provider).removesuffix("-rdmav59.so")))
    if "couldn't load driver" in probe.stderr or not any(
            name in probe.stdout for name, dev in devices.items() if dev["driver"] == "mana"):
        raise ValueError("MANA backport failed to load: " + probe.stderr)
    inline = Path("/usr/local/etc/rdma/rsocket/inline_default")
    if inline.exists() and inline.read_text().strip() != "0":
        raise ValueError(f"MANA rsocket requires zero inline; check {inline}")
    binary = Path.home() / "bin" / f"rdma-bench-{role}"
    libs = subprocess.check_output(["ldd", binary], text=True, env=dict(os.environ, LD_LIBRARY_PATH=str(directory)))
    if f"librdmacm.so.1 => {library} (" not in libs or "not found" in libs:
        raise ValueError(f"{binary} cannot load the private MANA rsocket library")
    if not re.search(r"\brsocket\b", subprocess.check_output([binary, "--help"], text=True)):
        raise ValueError(f"{binary} lacks rsocket support; run just deploy")
    return actual


def mana_provider(devices, role):
    if not any(dev["driver"] == "mana" for dev in devices.values()):
        return {}
    if os.getenv("RDMAV_DRIVERS") or os.getenv("IBV_DRIVERS"):
        raise ValueError("Unexpected verbs driver override in MANA host environment")
    facts = mana_packages(devices)
    manifest = Path.home() / "bin/mana-libraries.json"
    if manifest.is_file() and needs_mana_libraries(facts):
        facts["mana"] = verify_mana_libraries(devices, role, json.loads(manifest.read_text()))
    else:
        drivers = list(Path("/usr/lib").glob("*/libibverbs/libmana-rdmav*.so"))
        if len(drivers) == 1:
            facts["mana"] = dict(file=drivers[0].name, sha256=digest(drivers[0]))
    return facts


def network_rtt_us(address):
    target = str(IPv4Address(address))
    output = subprocess.check_output(
        ["ping", "-n", "-c", "5", "-i", "0.2", "-W", "1", target],
        text=True, timeout=8, env=dict(os.environ, LC_ALL="C"))
    replies = re.findall(r"\btime=([0-9.]+) ms", output)
    if len(replies) != 5:
        raise ValueError(f"{target}: expected five timed ICMP replies, got {len(replies)}")
    return round(median(float(ms) for ms in replies) * 1000, 3)


def discover(env):
    cpus = os.sched_getaffinity(0)
    physical, nodes = topology(cpus, subprocess.check_output(["lscpu", "-p=cpu,core,socket,node"], text=True))
    memory = {k.rstrip(":"): int(v) // 1024 for k, v, *_ in
              (line.split() for line in Path("/proc/meminfo").read_text().splitlines())}
    devices = rdma_devices()
    facts = dict(vcpus=len(cpus), cores=len(physical), smt=len(cpus) > len(physical), numa_nodes=nodes,
                 memory_mb=memory["MemTotal"], address=env["BENCH_ADDRESS"], kernel=platform.release(),
                 os=platform.freedesktop_os_release()["PRETTY_NAME"], rdma=devices, sha256={})
    if env["BENCH_RDMA_IP"] and env["BENCH_RDMA_IP"] != facts["address"]:
        facts["rdma_ip"] = env["BENCH_RDMA_IP"]
    families = env["BENCH_FAMILIES"].split(",")
    if "h3" in families:
        facts["msquic_cpus"] = physical[:cpu_quota()]
    role = env["BENCH_ROLE"]
    if role == "client":
        targets = {path: env.get(f"BENCH_RTT_{path.upper()}") for path in ("data", "rdma")}
        if any(targets.values()):
            facts["network_rtt_us"] = {path: network_rtt_us(ip) for path, ip in targets.items() if ip}
    if "xdp" in families or "dpdk" in families:
        facts.update(data_nics(families, json.loads(env["BENCH_DATA_PATH"]), cpus, physical, env["BENCH_DPDK_PAGES"]))
    for family in families:
        directory = Path("/usr/local/libexec/net-bench") if family in ("dpdk", "xdp") else Path.home() / "bin"
        binary = directory / f"{family}-bench-{role}"
        facts["sha256"][binary.name] = digest(binary)
    if env["BENCH_RDMA"] == "1":
        facts.update(mana_provider(devices, role))
    if "libfabric" in families:
        if env["LIBFABRIC_DEVICE"]:
            facts["libfabric_device"] = env["LIBFABRIC_DEVICE"]
        if shutil.which("fi_info"):
            facts["fi_info"] = subprocess.check_output(["fi_info", "--version"], text=True).strip()
        paths = list(Path("/usr/lib").glob("*/libfabric.so.1"))
        if len(paths) == 1:
            facts["sha256"]["libfabric.so.1"] = digest(paths[0])
    return facts


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--mana-required"]:
            print(json.dumps(needs_mana_libraries(mana_packages(rdma_devices()))))
        elif sys.argv[1:2] == ["--verify-mana"]:
            print(json.dumps(verify_mana_libraries(rdma_devices(), sys.argv[2], json.loads(sys.argv[3]))))
        else:
            print(json.dumps(discover(os.environ)))
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
