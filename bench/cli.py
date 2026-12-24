"""Collect comparable network benchmarks or regenerate an archived report."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

import collect
import grid
import report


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


def load_options(p, single=False):
    p.add_argument("--flavor", type=axis(grid.FLAVORS), default=["rdma"] if single else None,
                   help=("one of: " if single else "comma-separated: ") + ", ".join(grid.FLAVORS))
    p.add_argument("--workload", type=axis(grid.STREAM_MODES), default=["echo"], help="echo, grpc, http1")
    for key in ("payload", "connections", "in-flight"):
        p.add_argument("--" + key, type=axis(), help="positive integer" if single else "comma-separated positive integers")
    p.add_argument("--threads", type=number, default=1, help="workers per endpoint")
    p.add_argument("--xdp-cores", help="comma-separated CPU IDs in queue order on each XDP endpoint (default: unpinned)")
    p.add_argument("--warmup", type=lambda value: number(value, 0))
    p.add_argument("--duration", type=number)
    rate_help = "echo/http1: target req/s" if single else "echo/http1: one target req/s or a comma-separated rate sweep"
    p.add_argument("--rate", type=axis(), help=rate_help)
    p.add_argument("--native-ring-sizing", choices=("matched", "adaptive"), default="matched",
                   help="use matched defaults or adapt native rings to payload and in-flight depth")
    preview = p.add_mutually_exclusive_group()
    preview.add_argument("--dry-run", action="store_true", help="preview offline without builds or host access")
    preview.add_argument("--preflight", action="store_true", help="probe hardware and preview eligible loads without running them")
    runner = p.add_mutually_exclusive_group()
    runner.add_argument("--local", action="store_true", help="pin local processes instead of using remote hosts")
    if single:
        runner.add_argument("--runner", choices=("ansible", "ssh"), default="ansible")
    p.add_argument("--device", help="local RXE device")
    p.add_argument("--inventory", type=Path)
    p.add_argument("--server-device", help="remote server libfabric domain")
    p.add_argument("--client-device", help="remote client libfabric domain")
    p.add_argument("--mana-rearm-fix", action="store_true",
                   help="use the private MANA CQ rearm backport for remote RDMA endpoints")
    p.add_argument("--output", type=Path, default=collect.ROOT / "build/bench")


def parser():
    root = argparse.ArgumentParser(prog="just bench", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="build both release binary pairs from the locked workspace")
    render = commands.add_parser("report", help="regenerate reports or compare two archives offline")
    render.add_argument("directory", type=Path)
    render.add_argument("--baseline", type=Path, help="compare against a previous collection with the same environment and loads")
    run = commands.add_parser("run", help="debug one load; Ansible by default")
    load_options(run, single=True)
    run.set_defaults(profile="smoke", repeats=1, sampling="exhaustive", resume=None)
    run.add_argument("--rust-log", default="info", help="RUST_LOG filter for both endpoints")
    run.add_argument("--save-logs", action="store_true", help="retain logs even on success")
    p = commands.add_parser("collect", help="compare matched loads; SSH by default")
    load_options(p)
    p.set_defaults(runner="ssh", rust_log=os.getenv("RUST_LOG", "error"))
    p.add_argument("--profile", choices=grid.PROFILES, default="standard")
    p.add_argument("--comparison", choices=("regular", "fd-compare"), default="regular",
                   help="fd-compare pairs dedicated FD and SharedFd on each native transport")
    p.add_argument("--repeats", type=number)
    p.add_argument("--sampling", choices=("exhaustive", "two-stage"), default="exhaustive",
                   help="repeat every load (default) or discover peaks and confirm the top two per flavor")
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
            if args.local or not any(p["backend"] in grid.RDMA_BACKENDS for p in points):
                raise ValueError("--mana-rearm-fix requires an SSH RDMA flavor")
            settings["mana_rearm_fix"] = True
        if args.local and (args.inventory or args.server_device or args.client_device):
            raise ValueError("inventory and server/client devices are SSH options")
        if args.device and (not args.local or not any(p["backend"] in grid.RDMA_BACKENDS for p in points)):
            raise ValueError("--device requires a local RDMA flavor")
        if (args.server_device or args.client_device) and not any(p["backend"] == "libfabric" for p in points):
            raise ValueError("server/client device selection requires a fabric flavor")
        args.inventory = args.inventory or os.getenv("ANSIBLE_INVENTORY", collect.ROOT / "build/inventory.json")
        if args.preflight:
            if args.resume:
                raise ValueError("--preflight cannot resume a collection")
            _, points, excluded = collect.prepare(args, settings, points)
            for item in excluded:
                print(report.exclusion(item))
            print(f"{len(excluded)} excluded points")
        if args.dry_run or args.preflight:
            if args.mana_rearm_fix:
                print("MANA: private CQ rearm backport (2e9811b6) for RDMA endpoints")
            fields = ("flavor", "workload", "payload", "connections", "in_flight", "threads", "target_rps",
                      "poll_mode", "dpdk_cores", "client_dpdk_cores", "xdp_mode", "xdp_io", "xdp_cores",
                      "xdp_vf", "client_xdp_vf")
            if args.native_ring_sizing == "adaptive":
                fields += ("ring_max_msg", "ring_queue_depth")
            for p in points:
                print(" ".join(f"{k}={p[k]}" for k in fields if k in p))
            if args.command == "run":
                print(f"{settings['runner']}: {len(points)} sample(s), RUST_LOG={settings['rust_log']}")
            elif args.sampling == "two-stage":
                limit = grid.sample_limit(points, settings["repeats"])
                print(f"{settings['runner']}: {len(points)} discovery points, up to {limit} samples "
                      "including matched TCP controls when selected")
            else:
                print(f"{settings['runner']}: {len(points)} points, {len(points) * settings['repeats']} samples")
            return
        collect.execute(args, settings, points)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"error: {exc}")
