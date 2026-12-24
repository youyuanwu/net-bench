"""Collect comparable network benchmarks or regenerate an archived report."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

import collect
import grid
import report
from backends import adapter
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


def load_options(p, *, single=False, named=False):
    p.add_argument("--flavor", type=axis(grid.FLAVORS), default=["rdma-read"] if single else None,
                   help=("one of: " if single else "comma-separated: ") + ", ".join(grid.FLAVORS))
    if named:
        p.add_argument("--case", type=axis(grid.CASES), help="comma-separated echo cases: " + ", ".join(grid.CASES))
        p.add_argument("--rate", type=number, action="append", help="one total req/s target for --case efficiency only")
    else:
        p.add_argument("--workload", type=axis(STREAM_MODES), default=["echo"], help="echo, grpc, http1")
        for key in ("payload", "connections", "in-flight"):
            p.add_argument("--" + key, type=axis(), help="positive integer" if single else "comma-separated positive integers")
        rate_help = "echo/http1: target req/s" if single else "echo/http1: one target req/s or a comma-separated rate sweep"
        p.add_argument("--rate", type=axis(), help=rate_help)
    p.add_argument("--threads", type=number, default=1, help="workers per endpoint")
    p.add_argument("--xdp-cores", help="comma-separated CPU IDs in queue order on each XDP endpoint (default: unpinned)")
    p.add_argument("--warmup", type=lambda value: number(value, 0))
    p.add_argument("--duration", type=number)
    preview = p.add_mutually_exclusive_group()
    preview.add_argument("--dry-run", action="store_true", help="preview offline without builds or host access")
    preview.add_argument("--preflight", action="store_true", help="probe hardware and preview eligible loads without running them")
    runner = p.add_mutually_exclusive_group()
    runner.add_argument("--local", action="store_true", help="pin local processes instead of using SSH")
    if single:
        # Accept existing `run --runner ssh` scripts without advertising a runner choice.
        runner.add_argument("--runner", choices=("ssh",), help=argparse.SUPPRESS)
    p.add_argument("--device", help="local RXE device")
    p.add_argument("--inventory", type=Path)
    p.add_argument("--server-device", help="remote server libfabric domain")
    p.add_argument("--client-device", help="remote client libfabric domain")
    p.add_argument("--mana-rearm-fix", action="store_true",
                   help="use the private MANA CQ backport and, for rsocket only, patched librdmacm")
    p.add_argument("--output", type=Path, default=collect.ROOT / "build/bench")


def parser():
    root = argparse.ArgumentParser(prog="just bench", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="build both release binary pairs from the locked workspace")
    render = commands.add_parser("report", help="regenerate reports or compare two archives offline")
    render.add_argument("directory", type=Path)
    render.add_argument("--baseline", type=Path, help="compare against a previous collection with the same environment and loads")
    run = commands.add_parser("run", help="debug one load; SSH by default")
    load_options(run, single=True)
    run.set_defaults(profile="smoke", repeats=1, resume=None)
    run.add_argument("--rust-log", default="info", help="RUST_LOG filter for both endpoints")
    run.add_argument("--save-logs", action="store_true", help="retain logs even on success")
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
        collect.build(["rdma", "libfabric"])
    elif args.command == "report":
        if args.baseline:
            report.compare(args.directory, args.baseline)
        else:
            report.generate(args.directory)
    else:
        settings, points = grid.plan(args)
        if args.mana_rearm_fix:
            if args.local or not any(adapter(p).uses_rdma for p in points):
                raise ValueError("--mana-rearm-fix requires an SSH RDMA flavor")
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
            _, points, excluded = collect.prepare(args, settings, points)
            for item in excluded:
                print(report.exclusion(item.archive()))
            print(f"{len(excluded)} excluded points")
        if args.dry_run or args.preflight:
            if args.mana_rearm_fix:
                print("MANA: private CQ rearm backport (2e9811b6) for RDMA endpoints")
                if any(p.flavor.backend == "rsocket" for p in points):
                    print("MANA: private librdmacm for rsocket only (zero inline and initialized control writes)")
            fields = ("flavor", "workload", "case", "payload", "connections", "in_flight", "threads", "target_rps",
                      "completion_mode", "poll_mode", "dpdk_cores", "client_dpdk_cores", "xdp_mode",
                      "xdp_io", "xdp_cores", "xdp_vf", "client_xdp_vf")
            for point in points:
                p = point.archive()
                print(" ".join(f"{k}={p[k]}" for k in fields if k in p))
            if args.command == "run":
                print(f"{settings.runner}: {len(points)} sample(s), RUST_LOG={settings.rust_log}")
            else:
                print(f"{settings.runner}: {len(points)} points, {len(points) * settings.repeats} samples")
            return
        collect.execute(args, settings, points)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
