"""Bounded unpaced echo or gRPC search. Only fresh confirmations determine peaks."""

from collections import defaultdict
from dataclasses import replace
from itertools import chain, pairwise, product
import os

import collect
import grid
from archive import reader, writer
from backends import BACKENDS, NIC_BACKENDS
from backends.nic import parse_xdp_cores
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


def neighbors(axis, value):
    for low, high in pairwise(axis):
        if high - low > 1 and value in (low, high):
            yield (low + high) // 2


def adjacent(settings, count, depth):
    for mid in neighbors(settings["connections"], count):
        yield mid, depth
    for mid in neighbors(settings["in_flight"], depth):
        yield count, mid


def plan(args):
    names = args.flavor or [name for name in DEFAULTS if not args.local or grid.FLAVORS[name].backend not in NIC_BACKENDS]
    flavors = [grid.FLAVORS[name] for name in names]
    workers = tuple(sorted(args.threads))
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
    extra = sorted({pair for c, d in coarse for pair in adjacent(axes, c, d)})
    points = []
    for (count, depth), threads, flavor in product(coarse + extra, workers, flavors):
        load = Load(args.workload, threads, args.payload, count, depth, 1, 1, target_rps=None, case="peak-throughput")
        points.append(BACKENDS[flavor.backend].plan(flavor, load, settings))
    return settings, points


def discovery(settings, points):
    return [i for i, p in enumerate(points)
            if p["connections"] in settings["connections"] and p["in_flight"] in settings["in_flight"]]


def neighborhoods(settings, points):
    lookup = {(p["flavor"], p["threads"], p["connections"], p["in_flight"]): i
              for i, p in enumerate(points)}
    nearby = {}
    for i in discovery(settings, points):
        p = points[i]
        nearby[i] = []
        for c, d in adjacent(settings, p["connections"], p["in_flight"]):
            index = lookup.get((p["flavor"], p["threads"], c, d))
            if index is not None:
                nearby[i].append(index)
    return nearby


def preview(settings, records):
    nearby = neighborhoods(settings.archive(), records)
    possible = defaultdict(int)
    counts = defaultdict(int)
    for i, options in nearby.items():
        flavor = records[i]["flavor"]
        counts[flavor] += 1
        possible[flavor] = max(possible[flavor], len(options))
    extra = sum(possible.values())
    confirmations = sum(min(n + possible[f], 2) for f, n in counts.items()) * settings.repeats
    summary = (f"{settings.runner}: {len(nearby)} discovery samples, up to {extra} refinement samples, "
               f"up to {confirmations} fresh confirmation samples ({settings.repeats} per finalist)")
    return [records[i] for i in nearby], summary


def best(points, results, limit):
    groups = defaultdict(list)
    for i in results:
        groups[points[i]["flavor"]].append(i)

    def rank(i):
        p = points[i]
        return -results[i]["throughput_rps"], p["threads"], p["connections"], p["in_flight"]

    return [i for group in groups.values() for i in sorted(group, key=rank)[:limit]]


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
        for position, i in enumerate(indices):
            p = points[i]
            if name == "confirmation":
                p = dict(p, warmup=settings["warmup"], duration=settings["duration"])
            samples = reader.read_repeats(directory, p, position, repeats, prefix=name + "-")
            row = aggregate.peak_row(p, samples, name)
            rows.append(row)
            results[i] = row
        return results

    nearby = neighborhoods(settings, points)
    probes = stage("discovery", list(nearby), 1)
    refine = [index for i in best(points, probes, 1) for index in nearby[i]]
    probes.update(stage("refinement", refine, 1))
    finalists = best(points, probes, 2)
    confirmed = stage("confirmation", finalists, settings["repeats"])
    winners = [confirmed[i] for i in best(points, confirmed, 1)]
    return rows, sorted(winners, key=lambda row: row["throughput_rps"], reverse=True)


def execute(args, settings, points):
    directory, archive, hosts, eligible = collect.start(args, settings, points)
    measure = collect.launcher(args, settings, hosts) if eligible else None

    def run(name, indices, repeats):
        selected = [eligible[i] for i in indices]
        if name == "confirmation":
            selected = [replace(p, load=replace(p.load, warmup=settings.warmup, duration=settings.duration))
                        for p in selected]
        collect.run(selected, replace(settings, repeats=repeats), directory, measure, prefix=name + "-")

    generate(directory, archive, run)
    if not discovery(archive["settings"], archive["points"]):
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
