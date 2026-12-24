"""Read-only benchmark host discovery. Ansible runs this file without the workspace."""

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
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


def mana_provider(devices, fix):
    mana = [name for name, dev in devices.items() if dev["driver"] == "mana"]
    if not mana:
        if fix:
            raise ValueError("--mana-rearm-fix requires a MANA device")
        return {}
    if not fix and (os.getenv("RDMAV_DRIVERS") or os.getenv("IBV_DRIVERS")):
        raise ValueError("Unexpected verbs driver override in MANA host environment")

    facts = {}
    if shutil.which("dpkg-query"):
        versions = subprocess.check_output(
            ["dpkg-query", "-W", "-f=${Version}\\n", "ibverbs-providers", "libibverbs1"],
            text=True).splitlines()
        facts["ibverbs_providers"], facts["libibverbs"] = versions
    if fix:
        if (facts.get("ibverbs_providers"), facts.get("libibverbs")) != ("61.0-2ubuntu3",) * 2:
            raise ValueError("--mana-rearm-fix requires Ubuntu rdma-core 61.0-2ubuntu3")
        path = Path.home() / "bin/libmana-2e9811b6-rdmav59.so"
        if not path.is_file():
            raise ValueError("Missing MANA backport; run just deploy-mana-fix")
        # libibverbs may warn and fall back to the system driver on a load failure.
        probe = subprocess.run(["ibv_devices"], capture_output=True, text=True, check=True,
                               env=dict(os.environ, RDMAV_DRIVERS=str(path).removesuffix("-rdmav59.so")))
        if "couldn't load driver" in probe.stderr or not any(n in probe.stdout for n in mana):
            raise ValueError("MANA backport failed to load: " + probe.stderr)
        drivers = [path]
    else:
        drivers = list(Path("/usr/lib").glob("*/libibverbs/libmana-rdmav*.so"))
    if len(drivers) == 1:
        path = drivers[0]
        facts["mana"] = dict(file=path.name, sha256=digest(path))
    return facts


def rsocket_library(role):
    version = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", "librdmacm1t64"], text=True)
    if version != "61.0-2ubuntu3":
        raise ValueError("MANA rsocket requires Ubuntu librdmacm1t64 61.0-2ubuntu3")
    directory = Path.home() / "bin/mana-rsocket"
    library = directory / "librdmacm.so.1"
    if not library.is_file() or library.is_symlink() or list(directory.iterdir()) != [library]:
        raise ValueError("Expected only the private librdmacm.so.1 in ~/bin/mana-rsocket; run just deploy-mana-fix")
    inline = Path("/usr/local/etc/rdma/rsocket/inline_default")
    if inline.exists() and inline.read_text().strip() != "0":
        raise ValueError(f"MANA rsocket requires zero inline; check {inline}")
    binary = Path.home() / "bin" / f"rdma-bench-{role}"
    libs = subprocess.check_output(["ldd", binary], text=True, env=dict(os.environ, LD_LIBRARY_PATH=str(directory)))
    if f"librdmacm.so.1 => {library} (" not in libs or "not found" in libs:
        raise ValueError(f"{binary} cannot load the private MANA rsocket library")
    if "rsocket" not in subprocess.check_output([binary, "--help"], text=True):
        raise ValueError(f"{binary} lacks rsocket support; run just deploy")
    return digest(library)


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
    role = env["BENCH_ROLE"]
    if "xdp" in families or "dpdk" in families:
        facts.update(data_nics(families, json.loads(env["BENCH_DATA_PATH"]), cpus, physical, env["BENCH_DPDK_PAGES"]))
    for family in families:
        directory = Path("/usr/local/libexec/net-bench") if family in ("dpdk", "xdp") else Path.home() / "bin"
        binary = directory / f"{family}-bench-{role}"
        facts["sha256"][binary.name] = digest(binary)
    facts.update(mana_provider(devices, env["BENCH_MANA_FIX"] == "1"))
    if env.get("BENCH_MANA_RSOCKET") == "1":
        facts["mana"]["rsocket_sha256"] = rsocket_library(role)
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
        print(json.dumps(discover(os.environ)))
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
