"""Bounded unpaced echo or gRPC search. Only fresh confirmations determine peaks."""

from collections import defaultdict
import csv
from dataclasses import replace
from itertools import chain, pairwise, product
import json
import os

import collect
import grid
import report
from backends import BACKENDS, NIC_BACKENDS
from backends.nic import parse_xdp_cores
from model import Load, Settings

DEFAULTS = (*grid.LATENCY_FLAVORS["latency-busy"], "tcp", "rdma-read-fd", "fabric-read")
CONNECTIONS = (1, 4, 16, 32, 64, 128, 256, 512, 1024)
DEPTHS = (1, 4, 16, 64, 256)
GRPC_BANDWIDTH_BYTES = 64 * 1024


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
            collect.save(path, indices)
        else:
            saved = json.loads(path.read_text())
            if saved != indices or any(type(i) is not int for i in saved):
                raise ValueError(f"{path}: selection does not match measured throughput")
        if run and indices:
            run(name, indices, repeats)
        results = {}
        for position, i in enumerate(indices):
            p = points[i]
            if name == "confirmation":
                p = dict(p, warmup=settings["warmup"], duration=settings["duration"])
            samples = [report.read_sample(directory / "results" / f"{name}-{position:05d}-{n}.json", p)
                       for n in range(1, repeats + 1)]
            row = report.median_row(p, samples)
            row.update(stage="confirmed" if name == "confirmation" else name, samples=repeats, backend=p["backend"])
            if p["workload"] == "grpc":
                # A fixed request size makes the RPC/s and payload bandwidth rankings identical.
                row["payload_gbps"] = row["throughput_rps"] * p["payload"] * 8 / 1e9
                row["cpu_s_per_gib"] = row["cpu_us_per_op"] * 2**30 / (p["payload"] * 1e6)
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
    fields = [*report.LOAD, *report.METRICS, "p50_us", "p99_us", "case", "backend", "stage", "samples"]
    if grpc:
        fields.extend(["payload_gbps", "cpu_s_per_gib"])
    for name, data in (("summary.csv", winners), ("candidates.csv", rows)):
        with (directory / name).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(data)
    title = "Peak echo throughput"
    if grpc:
        title = "Peak gRPC payload bandwidth" if payload >= GRPC_BANDWIDTH_BYTES else "Peak gRPC throughput"
    lines = [f"# {title}", "",
             f"{settings['runner']} / {payload} B / unpaced / workers per endpoint: "
             + ", ".join(map(str, settings["thread_counts"])), "",
             "Revisions: " + ", ".join(f"{k} `{v}`" for k, v in plan["revisions"].items()), "",
             f"Search grid: connections {settings['connections']}, depths {settings['in_flight']}. "
             "Short probes screen the grid and adjacent midpoints. Up to two loads per flavor advance.", "",
             f"Best tested load per flavor, ranked by median of {settings['repeats']} fresh confirmations "
             f"({settings['warmup']} s warmup + {settings['duration']} s measured). "
             "Discovery and refinement samples do not enter the medians. CPU and latency are client-side.",
             "Different flavors may peak at different loads. A search boundary is not a hardware limit.", ""]
    if grpc:
        lines.extend(["Unary gRPC over TLS. Payload Gbit/s and CPU s/GiB count the request name once per "
                      "completed RPC, excluding the reply and protocol overhead. This is not wire bandwidth.", ""])
    rate = "RPC/s" if grpc else "Req/s"
    extra = " Payload Gbit/s | CPU s/GiB |" if grpc else ""
    lines.extend([f"| Backend | Flavor | Workers | Connections | In-flight | {rate} | p99 us | CPU us/op |" + extra,
                  "|---|---|---:|---:|---:|---:|---:|---:|" + "---:|" * extra.count("|")])
    for row in winners:
        line = (f"| {row['backend']} | {row['flavor']} | {row['threads']} | {row['connections']} | "
                f"{row['in_flight']} | {row['throughput_rps']:,.1f} | {row['p99_us']:.1f} | "
                f"{row['cpu_us_per_op']:.3f} |")
        if grpc:
            line += f" {row['payload_gbps']:.6f} | {row['cpu_s_per_gib']:.3f} |"
        lines.append(line)
    if settings.get("split_networks"):
        lines.extend(["", "RDMA uses the primary network; TCP, DPDK and XDP use the secondary data network."])
    if report.private_mana(plan):
        lines.extend(["", "MANA RDMA paths used the private CQ rearm backport (`2e9811b6`)."])
        if any(row["backend"] == "rsocket" for row in winners):
            lines.append("Only rsocket used the private librdmacm.")
    if plan["exclusions"]:
        lines.extend(["", "## Excluded discovery and possible refinement points", ""])
        lines.extend("- " + report.exclusion(item) for item in plan["exclusions"])
    text = "\n".join(lines) + "\n"
    (directory / "report.md").write_text(text)
    print(text, end="")
