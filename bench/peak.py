"""Plan, run and replay bounded unpaced echo or gRPC searches."""

from dataclasses import replace
from itertools import chain, product
import os

import collect
import grid
from archive import reader, writer
from backends import BACKENDS, NIC_BACKENDS
from backends.nic import parse_xdp_cores
from experiment import peak as policy
from experiment.peak import preview as preview
from model import GRPC_BANDWIDTH_BYTES, Load, Settings
from report import aggregate, render

DEFAULTS = (*grid.LATENCY_FLAVORS["latency-busy"], "tcp", "rdma-read-fd", "fabric-read")
CONNECTIONS = (1, 4, 16, 32, 64, 128, 256, 512, 1024)
DEPTHS = (1, 4, 16, 64, 256)


def default_axes(workload, payload):
    if workload == "echo":
        return CONNECTIONS, DEPTHS
    if payload >= GRPC_BANDWIDTH_BYTES:
        return (1, 4, 8, 16, 32), (1, 2, 4, 8)
    return (1, 4, 16, 32, 64), (1, 4, 16, 32, 64)


def plan(args):
    names = args.flavor or [name for name in DEFAULTS if not args.local or grid.FLAVORS[name].backend not in NIC_BACKENDS]
    flavors = [grid.FLAVORS[name] for name in names]
    for flavor in flavors:
        if not BACKENDS[flavor.backend].supports(flavor, args.workload):
            raise ValueError(f"{flavor.name} does not support {args.workload}")
    workers = tuple(sorted(grid.worker_counts(args)))
    connections, depths = default_axes(args.workload, args.payload)
    if args.xdp_cores is not None and len(workers) != 1:
        raise ValueError("--xdp-cores requires a single --threads value for peak")
    settings = Settings(
        profile="peak", runner="local" if args.local else "ssh", threads=max(workers), thread_counts=workers,
        payload=(args.payload,), connections=tuple(sorted(args.connections or connections)),
        in_flight=tuple(sorted(args.in_flight or depths)),
        warmup=2, duration=5, repeats=3, rust_log=os.getenv("RUST_LOG", "error") if args.local else "info",
        xdp_cores=parse_xdp_cores(args.xdp_cores, max(workers), flavors),
    )
    # Resolve all possible midpoints against the same hardware snapshot as discovery.
    coarse = list(product(settings.connections, settings.in_flight))
    axes = settings.archive()
    extra = sorted({pair for c, d in coarse for pair in policy.adjacent(axes, c, d)})
    points = []
    for (count, depth), threads, flavor in product(coarse + extra, workers, flavors):
        load = Load(args.workload, threads, args.payload, count, depth, 1, 1, target_rps=None, case="peak-throughput",
                    diagnostics=args.diagnostics)
        points.append(BACKENDS[flavor.backend].plan(flavor, load, settings))
    return settings, points


def search(directory, plan, run=None):
    """Replay the same decisions from validated raw samples on resume and offline."""
    settings, points = plan["settings"], plan["points"]
    rows = []

    def stage(name, indices, repeats):
        path = directory / f"{name}.json"
        if run and not path.exists():
            writer.save(path, indices)
        else:
            reader.check_selection(path, indices, "selection does not match measured throughput")
        if run and indices:
            run(name, indices, repeats)
        results = {}
        timing = policy.timing(name, settings)
        for position, i in enumerate(indices):
            p = dict(points[i], **timing)
            samples = reader.read_repeats(directory, p, position, repeats, prefix=name + "-")
            row = aggregate.peak_row(p, samples, name)
            rows.append(row)
            results[i] = row
        return results

    winners = policy.select(settings, points, stage)
    return rows, winners


def execute(args, settings, points):
    directory, archive, hosts, eligible = collect.start(args, settings, points)
    measure = collect.launcher(args, settings, hosts) if eligible else None

    def run(name, indices, repeats):
        selected = [eligible[i] for i in indices]
        timing = policy.timing(name, archive["settings"])
        if timing:
            selected = [replace(p, load=replace(p.load, **timing)) for p in selected]
        collect.run(selected, replace(settings, repeats=repeats), directory, measure, prefix=name + "-")

    generate(directory, archive, run)
    if not policy.discovery(archive["settings"], archive["points"]):
        raise ValueError("all requested points excluded by hardware preflight")


def generate(directory, plan, run=None):
    if plan.get("schema_version") != 2:
        raise ValueError("unsupported peak benchmark plan version")
    settings = plan["settings"]
    payload, = settings["payload"]
    points = chain(plan["points"], (item["point"] for item in plan["exclusions"]))
    loads = {(p["workload"], p["payload"]) for p in points}
    if loads not in ({("echo", payload)}, {("grpc", payload)}):
        raise ValueError("peak requires one echo or gRPC workload and one matching payload size")
    grpc = ("grpc", payload) in loads
    rows, winners = search(directory, plan, run)
    render.peak(directory, plan, rows, winners, grpc, payload)
