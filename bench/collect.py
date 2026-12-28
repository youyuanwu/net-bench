"""Build the workspace endpoints and archive a validated sample for each planned repeat."""

import hashlib
from dataclasses import replace
from pathlib import Path
import subprocess

from archive import reader, sample_path, writer
from archive.writer import save as save
from backends import NIC_BACKENDS, adapter
import local
import preflight
import report
import ssh_runner
from model import BenchmarkPoint, Settings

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


def run(points: list[BenchmarkPoint], cfg: Settings, directory: Path, measure, *, prefix=""):
    def sample(index, repeat):
        point = points[index]
        record = point.archive()
        dest = sample_path(directory, index, repeat, prefix)
        if dest.exists():
            reader.read_sample(dest, record)
            return
        load = point.load
        rate = f", target {load.target_rps} req/s" if load.target_rps is not None else ""
        workers = f"{load.threads} worker(s), " if prefix else ""
        print(f"{dest.stem}: {point.flavor.name} {report.workload_label(record)} {load.payload} B, {workers}"
              f"{load.connections} connections, depth {load.in_flight}{rate}", flush=True)
        writer.capture(dest, record, lambda work: measure(point, work), save_logs=cfg.save_logs)

    for index in range(len(points)):
        for repeat in range(1, cfg.repeats + 1):
            sample(index, repeat)


def prepare(args, settings: Settings, points: list[BenchmarkPoint]):
    families = sorted({adapter(p).family for p in points})
    rdma = any(adapter(p).uses_rdma for p in points)
    if args.local:
        hosts = local.discover(args.device, settings.threads, rdma, families)
    else:
        hosts = ssh_runner.discover(args.inventory, families, rdma=rdma)
    eligible, excluded = preflight.partition(points, hosts, args.local, args.server_device, args.client_device)
    return hosts, eligible, excluded


def start(args, settings: Settings, points: list[BenchmarkPoint]):
    revisions = {"net-bench": revision(ROOT), "rdma-io": revision(ROOT / "rdma-io"),
                 "libfabric-io": revision(ROOT / "libfabric-io")}
    for backend in sorted(NIC_BACKENDS):
        if any(p.flavor.backend == backend for p in points):
            revisions[f"{backend}-net"] = revision(ROOT / f"{backend}-net")
    hosts, points, excluded = prepare(args, settings, points)
    if not args.local and hosts["vm1"].get("rdma_ip"):
        settings = replace(settings, split_networks=True)
    for item in excluded:
        print(report.exclusion(item.archive()), flush=True)
    if args.local and points:
        hosts["sha256"] = build(sorted({adapter(p).family for p in points}))
    plan = dict(schema_version=2, settings=settings.archive(), points=[p.archive() for p in points],
                exclusions=[e.archive() for e in excluded], revisions=revisions)
    directory = writer.start(args.output, args.resume, plan, hosts)
    print(f"Collection: {directory}", flush=True)
    return directory, plan, hosts, points


def launcher(args, settings, hosts):
    if args.local:
        return local.launcher(TARGET / "release", hosts, settings.rust_log)
    return ssh_runner.launcher(args.inventory, settings.rust_log)


def execute(args, settings: Settings, points: list[BenchmarkPoint]):
    directory, _, hosts, points = start(args, settings, points)
    if not points:
        report.generate(directory)
        raise ValueError("all requested points excluded by hardware preflight")
    run(points, settings, directory, launcher(args, settings, hosts))
    report.generate(directory)
