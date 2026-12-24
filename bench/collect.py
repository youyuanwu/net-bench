"""Build the workspace endpoints and archive a validated sample for each planned repeat."""

import hashlib
import json
import os
import shutil
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile

import grid
import local
import preflight
import probe
import report
import ssh_runner
from model import BenchmarkPoint, Nic, Settings

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "build/target"


def build(families):
    for repo in (ROOT / "rdma-io", ROOT / "libfabric-io", ROOT / "dpdk-net", ROOT / "xdp-net"):
        if not (repo / "Cargo.toml").is_file():
            raise ValueError(f"missing {repo.name}; run git submodule update --init --recursive")
    hashes = {}
    # Build separately so the selected workload mix cannot change Cargo features.
    for family in families:
        subprocess.run(["cargo", "build", "--locked", "--release", "-j", "2",
                        "--target-dir", TARGET, "-p", f"{family}-io-bench"], cwd=ROOT, check=True)
        for role in ("server", "client"):
            path = TARGET / "release" / f"{family}-bench-{role}"
            hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def revision(repo):
    def git(*args):
        return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()

    if not (repo / ".git").exists():
        raise ValueError(f"uninitialized repository {repo}; run just init")
    return git("rev-parse", "HEAD") + ("-dirty" if git("status", "--porcelain") else "")


def save(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def run(points: list[BenchmarkPoint], cfg: Settings, directory: Path, measure):
    def sample(index, repeat):
        point = points[index]
        record = point.archive()
        name = f"{index:05d}-{repeat}"
        dest = directory / "results" / f"{name}.json"
        if dest.exists():
            report.read_sample(dest, record)
            return
        load = point.load
        rate = f", target {load.target_rps} req/s" if load.target_rps is not None else ""
        print(f"{name}: {point.flavor.name} {load.workload} {load.payload} B, "
              f"{load.connections} connections, depth {load.in_flight}{rate}", flush=True)
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            work = Path(tmp)
            try:
                counters = measure(point, work)
                raw = work / "bench-client.json"
                data = report.read_sample(raw, record, archived=False)
                if counters:
                    data["rxe"] = counters
                save(raw, {**data, **record})
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                failed = directory / "failures" / f"{name}-{work.name}"
                failed.mkdir(parents=True)
                for artifact in work.iterdir():
                    artifact.replace(failed / artifact.name)
                raise RuntimeError(f"{name}: {exc}; see {failed}") from exc
            raw.replace(dest)
            if cfg.save_logs:
                logs = directory / "logs" / name
                logs.mkdir(parents=True, exist_ok=True)
                for log in work.glob("*.log"):
                    log.replace(logs / log.name)

    for index in range(len(points)):
        for repeat in range(1, cfg.repeats + 1):
            sample(index, repeat)


def resolve(point: BenchmarkPoint, hosts, devices) -> BenchmarkPoint:
    family = point.flavor.backend
    if family == "libfabric":
        return replace(point, server=devices.get("server_device"), client=devices.get("client_device"))
    if family not in grid.NIC_BACKENDS:
        return point

    def nic(host):
        device = hosts[host][family]
        workers = point.load.threads
        return Nic(ip=device["ip"], peer=device["peer"], management_ip=device["management_ip"],
                   gateway=device["gateway"], pci=device["pci"], mac=device["mac"], pmd=device["pmd"],
                   cores=tuple(device["cpus"][:workers]) if family == "dpdk" else (),
                   vf=device["vf"] if family == "xdp" else None,
                   rss=json.dumps(device["rss"], sort_keys=True, separators=(",", ":"))
                   if family == "xdp" and workers > 1 else None)

    return replace(point, server=nic("vm1"), client=nic("vm2"))


def prepare(args, settings: Settings, points: list[BenchmarkPoint]):
    families = sorted({grid.binary_family(p) for p in points})
    rdma = any(p.flavor.backend in grid.RDMA_BACKENDS for p in points)
    if args.local:
        hosts = local.environment(args.device, settings.threads, rdma)
        if rdma:
            hosts["limits"] = probe.discover(hosts["ip"], "libfabric" in families, hosts["device"])
        if "libfabric" in families:
            hosts["mr_cache_monitor"] = os.getenv("FI_MR_CACHE_MONITOR", "disabled")
            if shutil.which("fi_info"):
                hosts["fi_info"] = subprocess.check_output(["fi_info", "--version"], text=True).strip()
    else:
        hosts = ssh_runner.discover(args.inventory, families, args.mana_rearm_fix, rdma)
        devices = ssh_runner.devices(vars(args), hosts) if "libfabric" in families else {}
        points = [resolve(point, hosts, devices) for point in points]
    eligible, excluded = preflight.partition(points, hosts, args.local)
    return hosts, eligible, excluded


def execute(args, settings: Settings, points: list[BenchmarkPoint]):
    revisions = {"net-bench": revision(ROOT), "rdma-io": revision(ROOT / "rdma-io"),
                 "libfabric-io": revision(ROOT / "libfabric-io")}
    for backend in sorted(grid.NIC_BACKENDS):
        if any(p.flavor.backend == backend for p in points):
            revisions[f"{backend}-net"] = revision(ROOT / f"{backend}-net")
    hosts, points, excluded = prepare(args, settings, points)
    if not args.local and hosts["vm1"].get("rdma_ip"):
        settings = replace(settings, split_networks=True)
    for item in excluded:
        print(report.exclusion(item.archive()), flush=True)
    if args.local and points:
        hosts["sha256"] = build(sorted({grid.binary_family(p) for p in points}))
    plan = dict(schema_version=2, settings=settings.archive(), points=[p.archive() for p in points],
                exclusions=[e.archive() for e in excluded], revisions=revisions)
    if args.resume:
        directory = args.resume.resolve()
        original = json.loads((directory / "environment.json").read_text())
        if original != hosts or json.loads((directory / "plan.json").read_text()) != plan:
            raise ValueError("plan, revisions, binaries or environment changed; start a new collection")
    else:
        directory = args.output.resolve() / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        (directory / "results").mkdir(parents=True)
        save(directory / "environment.json", hosts)
        save(directory / "plan.json", plan)
    print(f"Collection: {directory}", flush=True)
    if not points:
        report.generate(directory)
        raise ValueError("all requested points excluded by hardware preflight")
    if args.local:
        measure = local.launcher(TARGET / "release", hosts, settings.rust_log)
    else:
        mana_sha256 = hosts["vm1"]["mana"]["sha256"] if args.mana_rearm_fix else None
        if settings.runner == "ansible":
            measure = ssh_runner.ansible_launcher(args.inventory, hosts["vm1"]["address"],
                                                 mana_sha256, settings.rust_log, hosts["vm1"].get("rdma_ip"))
        else:
            measure = ssh_runner.launcher(args.inventory, mana_sha256, settings.rust_log if settings.rust_log is not None else "info")
    run(points, settings, directory, measure)
    report.generate(directory)
