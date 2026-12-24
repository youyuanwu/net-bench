"""Build the workspace endpoints and archive a validated sample for each planned repeat."""

import hashlib
import json
import os
import shutil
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


def run(points, cfg, directory, measure):
    def sample(index, repeat):
        point = points[index]
        name = f"{index:05d}-{repeat}"
        dest = directory / "results" / f"{name}.json"
        if dest.exists():
            return report.read_sample(dest, point)
        rate = f", target {point['target_rps']} req/s" if "target_rps" in point else ""
        print(f"{name}: {point['flavor']} {point['workload']} {point['payload']} B, "
              f"{point['connections']} connections, depth {point['in_flight']}{rate}", flush=True)
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            work = Path(tmp)
            try:
                counters = measure(point, work)
                raw = work / "bench-client.json"
                data = report.read_sample(raw, point, archived=False)
                if counters:
                    data["rxe"] = counters
                save(raw, {**data, **point})
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                failed = directory / "failures" / f"{name}-{work.name}"
                failed.mkdir(parents=True)
                for artifact in work.iterdir():
                    artifact.replace(failed / artifact.name)
                raise RuntimeError(f"{name}: {exc}; see {failed}") from exc
            raw.replace(dest)
            if cfg.get("save_logs", True):
                logs = directory / "logs" / name
                logs.mkdir(parents=True, exist_ok=True)
                for log in work.glob("*.log"):
                    log.replace(logs / log.name)
            return data

    if cfg.get("sampling") == "two-stage":
        rates = [sample(i, 1)["throughput_rps"] for i in range(len(points))]
        selected = grid.shortlist(points, rates)
        path = directory / "shortlist.json"
        if path.exists():
            report.check_shortlist(path, selected)
        else:
            save(path, selected)
        print(f"Confirming {len(selected)} of {len(points)} loads", flush=True)
        for repeat in range(2, cfg["repeats"] + 1):
            for index in selected:
                sample(index, repeat)
    elif cfg.get("comparison") == "fd-compare":
        for index in range(0, len(points), 2):
            for repeat in range(1, cfg["repeats"] + 1):
                sample(index, repeat)
                sample(index + 1, repeat)
    else:
        for index in range(len(points)):
            for repeat in range(1, cfg["repeats"] + 1):
                sample(index, repeat)


def prepare(args, settings, points):
    families = sorted({grid.binary_family(p) for p in points})
    rdma = any(p["backend"] in grid.RDMA_BACKENDS for p in points)
    if args.local:
        hosts = local.environment(args.device, settings["threads"], rdma)
        if rdma:
            hosts["limits"] = probe.discover(hosts["ip"], "libfabric" in families, hosts["device"])
        if "libfabric" in families:
            hosts["mr_cache_monitor"] = os.getenv("FI_MR_CACHE_MONITOR", "disabled")
            if shutil.which("fi_info"):
                hosts["fi_info"] = subprocess.check_output(["fi_info", "--version"], text=True).strip()
    else:
        client_families = sorted({grid.binary_family(p, "client") for p in points})
        hosts = ssh_runner.discover(args.inventory, families, client_families, args.mana_rearm_fix, rdma)
        for point in points:
            for role, host in (("server", "vm1"), ("client", "vm2")):
                family = grid.binary_family(point, role)
                if family not in grid.NIC_BACKENDS:
                    continue
                device = hosts[host][family]
                prefix = ("" if role == "server" else "client_") + family + "_"
                for key in ("pci", "mac", "pmd", "peer", "management_ip", "gateway", "ip"):
                    point[prefix + key] = device[key]
                if family == "dpdk":
                    point[prefix + "cores"] = ",".join(map(str, device["cpus"][:point["threads"]]))
                else:
                    point[prefix + "vf"] = device["vf"]
                    if point["threads"] > 1:
                        point[prefix + "rss"] = json.dumps(device["rss"], sort_keys=True, separators=(",", ":"))
        if "libfabric" in families:
            devices = ssh_runner.devices(vars(args), hosts)
            for point in points:
                if point["backend"] == "libfabric":
                    point.update(devices)
    eligible, excluded = preflight.partition(points, hosts, args.local, settings.get("comparison") == "fd-compare")
    return hosts, eligible, excluded


def execute(args, settings, points):
    revisions = {"net-bench": revision(ROOT), "rdma-io": revision(ROOT / "rdma-io"),
                 "libfabric-io": revision(ROOT / "libfabric-io")}
    for backend in sorted(grid.NIC_BACKENDS):
        if any(p["backend"] == backend for p in points):
            revisions[f"{backend}-net"] = revision(ROOT / f"{backend}-net")
    hosts, points, excluded = prepare(args, settings, points)
    if not args.local and hosts["vm1"].get("rdma_ip"):
        settings["split_networks"] = True
    for item in excluded:
        print(report.exclusion(item), flush=True)
    if args.local and points:
        hosts["sha256"] = build(sorted({grid.binary_family(p) for p in points}))
    plan = dict(settings=settings, points=points, exclusions=excluded, revisions=revisions)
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
        measure = local.launcher(TARGET / "release", hosts, settings["rust_log"])
    else:
        mana_sha256 = hosts["vm1"]["mana"]["sha256"] if args.mana_rearm_fix else None
        if settings["runner"] == "ansible":
            measure = ssh_runner.ansible_launcher(args.inventory, hosts["vm1"]["address"],
                                                 mana_sha256, settings["rust_log"], hosts["vm1"].get("rdma_ip"))
        else:
            measure = ssh_runner.launcher(args.inventory, mana_sha256, settings.get("rust_log", "info"))
    run(points, settings, directory, measure)
    report.generate(directory)
