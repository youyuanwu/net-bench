"""Collect comparable network benchmarks or regenerate an archived report."""

import argparse
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys

from archive.reader import read_plan
import ab
import collect
import grid
import peak
import report
from backends import adapter, msquic
from backends.base import STREAM_MODES


def number(value, minimum=1):
    if not value.isdecimal() or int(value) < minimum:
        raise argparse.ArgumentTypeError(f"expected an integer >= {minimum}, got {value!r}")
    return int(value)


def axis(choices=None):
    def parse(value):
        values = [v.strip() for v in value.split(",")]
        if choices is not None:
            if any(v not in choices for v in values):
                raise argparse.ArgumentTypeError(f"choose from {', '.join(choices)}")
        else:
            values = [number(v) for v in values]
        return list(dict.fromkeys(values))
    return parse


def load_options(p, *, single=False, named=False, search=False, paired=False):
    diagnostics = p.add_mutually_exclusive_group() if paired else p
    diagnostics.add_argument("--echo-diagnostics", dest="diagnostics", action="store_const", const="echo",
                             help="echo only: record per-connection reply gaps, peak outstanding and fairness")
    if paired:
        diagnostics.add_argument("--compare-echo-diagnostics", action="store_true",
                                 help="echo only: disable diagnostics for A and enable them for B")
    p.add_argument("--flavor", type=axis(grid.FLAVORS), default=["rdma-read"] if single else None,
                   help=("one of: " if single else "comma-separated: ") + ", ".join(grid.FLAVORS))
    workers = p.add_mutually_exclusive_group()
    if not named and not paired:
        workers.add_argument("--cpu-budget", type=lambda v: v if v == "auto" else number(v),
                             help="MsQuic comparison: CPUs per endpoint, or auto for the available physical cores")
        p.add_argument("--cpu-policy", choices=("auto", "shared", "dedicated"),
                       help="MsQuic application/native CPU placement (default: auto)")
        p.add_argument("--app-workers", type=number, help="explicit MsQuic application worker count")
        p.add_argument("--quic-workers", type=number, help="explicit MsQuic native worker count")
    else:
        p.set_defaults(cpu_budget=None, cpu_policy=None, app_workers=None, quic_workers=None)
    if search:
        p.add_argument("--workload", choices=("echo", "grpc"), default="echo", help="one workload (default: echo)")
        p.add_argument("--payload", type=number, default=64, help="one payload in bytes (default: 64; use 65536 for bandwidth)")
        p.add_argument("--connections", type=axis(), help="total connection counts (default depends on workload and payload)")
        p.add_argument("--in-flight", type=axis(), help="per-connection depths (default depends on workload and payload)")
        workers.add_argument("--threads", type=axis(), help="worker counts per endpoint (default: 1,2; DPDK Quinn: 2)")
    elif named:
        p.add_argument("--case", type=axis(grid.CASES),
                       help="comma-separated echo cases: " + ", ".join(grid.CASES) +
                            ". Busy-poll flavors use latency-busy instead of latency.")
        p.add_argument("--rate", type=number, action="append", help="one total req/s target for --case efficiency only")
    else:
        p.add_argument("--workload", type=axis(STREAM_MODES), default=["echo"], help="echo, grpc, http1")
        for key in ("payload", "connections", "in-flight"):
            p.add_argument("--" + key, type=axis(), help="positive integer" if single else "comma-separated positive integers")
        rate_help = "total target req/s" if single else "one total target req/s or a comma-separated rate sweep"
        p.add_argument("--rate", type=axis(), help=rate_help)
    if not search:
        workers.add_argument("--threads", type=number, help="workers per endpoint (CPU budget for MsQuic; DPDK Quinn: 2)")
        p.add_argument("--warmup", type=lambda value: number(value, 0))
        p.add_argument("--duration", type=number)
    if not paired:
        p.add_argument("--mana-counters", action="store_true",
                       help="SSH RDMA only: sample whole-trial MANA port 1 counters on both hosts")
        p.add_argument("--dpdk-compact", action="store_true",
                       help="MANA DPDK only: request host-wide memory compaction if free 4 MiB blocks are scarce")
        p.add_argument("--xdp-cores", help="comma-separated CPU IDs in queue order on each XDP endpoint (default: unpinned)")
    preview = p.add_mutually_exclusive_group()
    preview.add_argument("--dry-run", action="store_true", help="preview offline without builds or host access")
    preview.add_argument("--preflight", action="store_true", help="probe hardware and preview eligible loads without running them")
    if paired:
        p.set_defaults(local=True, inventory=None, server_device=None, client_device=None, xdp_cores=None)
    else:
        runner = p.add_mutually_exclusive_group()
        runner.add_argument("--local", action="store_true", help="pin local processes instead of using SSH")
        if single:
            # Accept existing `run --runner ssh` scripts without advertising a runner choice.
            runner.add_argument("--runner", choices=("ssh",), help=argparse.SUPPRESS)
        p.add_argument("--inventory", type=Path)
        p.add_argument("--server-device", help="remote server libfabric domain")
        p.add_argument("--client-device", help="remote client libfabric domain")
    p.add_argument("--device", help="local RXE device")
    p.add_argument("--output", type=Path, default=collect.ROOT / "build/bench")


def parser():
    root = argparse.ArgumentParser(prog="just bench", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="build RDMA, libfabric and HTTP/3 release binaries")
    render = commands.add_parser("report", help="regenerate reports or compare two archives offline")
    render.add_argument("directory", type=Path)
    render.add_argument("--baseline", type=Path, help="compare against a previous collection with the same environment and loads")
    run = commands.add_parser("run", help="debug one load; SSH by default")
    load_options(run, single=True)
    run.set_defaults(profile="smoke", repeats=1, resume=None)
    run.add_argument("--rust-log", default="info", help="RUST_LOG filter for both endpoints")
    run.add_argument("--save-logs", action="store_true", help="retain logs even on success")
    search = commands.add_parser("peak", help="search for each flavor's peak echo or gRPC throughput",
                                 description="Probe unpaced echo or gRPC loads, refine nearby loads and confirm the top two "
                                             "per flavor with three fresh measurements. Defaults: " + ", ".join(peak.DEFAULTS))
    load_options(search, search=True)
    search.add_argument("--resume", type=Path, help="resume an identical search")
    paired = commands.add_parser("ab", help="compare local prebuilt binaries or echo diagnostics in AB/BA pairs")
    load_options(paired, paired=True)
    paired.set_defaults(profile="smoke", flavor=["tcp"], rust_log=os.getenv("RUST_LOG", "error"))
    paired.add_argument("--bin-a", type=Path, help="baseline executable directory")
    paired.add_argument("--bin-b", type=Path, help="candidate executable directory")
    paired.add_argument("--repeats", type=number, default=4, help="even number of pairs per point (default: 4)")
    paired.add_argument("--resume", type=Path, help="resume an identical local A/B experiment")
    for command, description in (("collect", "compare named echo cases; use sweep for custom loads"),
                                 ("sweep", "compare a custom load grid for echo, grpc or http1")):
        p = commands.add_parser(command, help=description, description=description)
        load_options(p, named=command == "collect")
        p.set_defaults(rust_log=os.getenv("RUST_LOG", "error"))
        p.add_argument("--profile", choices=grid.PROFILES, default="standard")
        p.add_argument("--repeats", type=number)
        p.add_argument("--resume", type=Path, help="continue with matching options, hardware and revisions")
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "build":
        collect.build(["rdma", "libfabric", "h3"])
    elif args.command == "report":
        if args.baseline:
            report.compare(args.directory, args.baseline)
        else:
            plan = read_plan(args.directory)
            if plan["settings"].get("profile") == "peak":
                peak.generate(args.directory, plan)
            elif plan["settings"].get("comparison") == "ab":
                ab.generate(args.directory, plan)
            else:
                report.generate(args.directory, plan)
    else:
        search = args.command == "peak"
        paired = args.command == "ab"
        if paired:
            ab.validate_options(args)
        msquic.configure(args)
        settings, points = peak.plan(args) if search else grid.plan(args)
        if args.dry_run:
            points = msquic.resolve(args, points)
        if not paired and args.mana_counters:
            if args.local or not all(adapter(p).uses_rdma for p in points):
                raise ValueError("--mana-counters requires SSH and RDMA-only flavors")
            points = [replace(p, mana_counters=True) for p in points]
        if not paired and args.dpdk_compact:
            if args.local or not all(p.flavor.backend == "dpdk" for p in points):
                raise ValueError("--dpdk-compact requires SSH and DPDK-only flavors")
            points = [replace(p, dpdk_compact=True) for p in points]
        if args.local and (args.inventory or args.server_device or args.client_device):
            raise ValueError("inventory and server/client devices are SSH options")
        if args.device and (not args.local or not any(adapter(p).uses_rdma for p in points)):
            raise ValueError("--device requires a local RDMA flavor")
        if (args.server_device or args.client_device) and not any(p.flavor.backend == "libfabric" for p in points):
            raise ValueError("server/client device selection requires a fabric flavor")
        args.inventory = args.inventory or os.getenv("ANSIBLE_INVENTORY", collect.ROOT / "build/inventory.json")
        if args.preflight:
            if args.resume:
                raise ValueError("--preflight cannot resume a collection")
            hosts, points, excluded = collect.prepare(args, settings, points)
            if "azure" in hosts:
                print(report.infrastructure(hosts, hosts["vm2"]["network_rtt_us"]))
            for item in excluded:
                print(report.exclusion(item.archive()))
            print(f"{len(excluded)} excluded points")
        if args.dry_run or args.preflight:
            records = [point.archive() for point in points]
            if search:
                records, summary = peak.preview(settings, records)
            if args.dry_run and args.cpu_budget == "auto":
                for record in records:
                    record["threads"] = "auto"
                    if record["flavor"] == "h3-msquic":
                        record["cpu_policy"] = args.cpu_policy or "auto"
                        if args.app_workers:
                            record.update(app_workers=args.app_workers, quic_workers=args.quic_workers)
            fields = ("flavor", "workload", "case", "payload", "connections", "in_flight", "threads", "target_rps",
                      "diagnostics", "completion_mode", "mana_provider", "mana_counters", "poll_mode", "idle_poll_threshold",
                      "cpu_policy", "app_workers", "quic_workers", "server_app_cpus", "server_quic_cpus",
                      "client_app_cpus", "client_quic_cpus", "dpdk_compact", "dpdk_cores", "client_dpdk_cores",
                      "dpdk_quinn_core", "client_dpdk_quinn_core", "xdp_mode",
                      "xdp_io", "xdp_cores", "xdp_vf", "client_xdp_vf")
            for p in records:
                print(" ".join(f"{k}={p[k]}" for k in fields if k in p))
            if search:
                print(summary)
            elif paired:
                ab.preview(args, len(points))
            elif args.command == "run":
                print(f"{settings.runner}: {len(points)} sample(s), RUST_LOG={settings.rust_log}")
            else:
                print(f"{settings.runner}: {len(points)} points, {len(points) * settings.repeats} samples")
            return
        if search:
            peak.execute(args, settings, points)
        elif paired:
            ab.execute(args, settings, points)
        else:
            collect.execute(args, settings, points)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
