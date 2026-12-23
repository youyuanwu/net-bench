"""Validate endpoint output and report medians for matching loads only."""

import csv
import json
import math
import statistics
from collections import defaultdict

import grid

LOAD = ("workload", "payload", "connections", "in_flight", "threads", "flavor")
METRICS = ("throughput_rps", "cpu_us_per_op", "peak_rss_kb")
RATE_FIELDS = ("target_rps", "rate_status", "matched_samples", "p999_us", "cpu_cores")


def read_sample(path, point, *, archived=True):
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a benchmark result")
    expected = {k: point[k] for k in ("mode", "transport", "connections", "threads", "in_flight")}
    expected.update(payload_bytes=point["payload"], duration_secs=point["duration"], errors=0,
                    completion_mode=point.get("completion_mode"), api_version=point.get("api_version"),
                    target_rps=point.get("target_rps"))
    if archived:
        expected.update(point)
    elif point["backend"] == "libfabric":
        expected.update(backend="libfabric", threading=point["threading"])
    for key in ("backend", "threading", "provider", "flavor", "workload"):
        if key in data:
            expected[key] = point.get(key)
    for key, value in expected.items():
        if data.get(key) != value or isinstance(data.get(key), bool):
            raise ValueError(f"{path}: expected {key}={value}, got {data.get(key)}")
    latency = data.get("latency_us")
    if not isinstance(latency, dict):
        raise ValueError(f"{path}: missing latency_us")
    metrics = (*METRICS, "total_requests", "p50", "p99")
    if "target_rps" in point:
        metrics += ("p999", "cpu_seconds")
    for key in metrics:
        value = latency.get(key) if key in ("p50", "p99", "p999") else data.get(key)
        if (type(value) not in (float, int) or not math.isfinite(value) or value < 0
                or (key in ("throughput_rps", "total_requests") and value == 0)):
            raise ValueError(f"{path}: invalid {key}={value}")
    return data


def exclusion(item):
    p = item["point"]
    rate = f", target={p['target_rps']} req/s" if "target_rps" in p else ""
    return (f"Excluded {p['flavor']} {p['workload']} {p['payload']} B, "
            f"connections={p['connections']}, depth={p['in_flight']}{rate} "
            f"({item['role']}, {item['kind']}): {item['reason']}")


def check_shortlist(path, expected):
    indices = json.loads(path.read_text())
    if indices != expected or any(type(i) is not int for i in indices):
        raise ValueError(f"{path}: shortlist does not match discovery results")


def peak_table(rows):
    peaks, tcp = {}, {}
    for row in rows:
        if row["stage"] != "confirmed":
            continue
        key = grid.path_key(row)
        if key not in peaks or row["throughput_rps"] > peaks[key]["throughput_rps"]:
            peaks[key] = row
        if row["flavor"] == "tcp":
            tcp[grid.load_key(row)] = row["throughput_rps"]

    lines = ["", "## Confirmed peaks", "",
             "| Workload | Bytes | Flavor | Connections | In-flight | Req/s | CPU us/op | p99 us | vs matched TCP |",
             "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for row in peaks.values():
        baseline = tcp.get(grid.load_key(row))
        ratio = (f"{row['throughput_rps'] / baseline:.2f}x"
                 if baseline and row["flavor"] != "tcp" else "n/a")
        lines.append(f"| {row['workload']} | {row['payload']} | {row['flavor']} | {row['connections']} | "
                     f"{row['in_flight']} | {row['throughput_rps']:,.1f} | {row['cpu_us_per_op']:.3f} | "
                     f"{row['p99_us']:.1f} | {ratio} |")
    return lines


def rate_status(achieved, target):
    if achieved < target * 95 / 100:
        return "unsustained"
    if achieved > target * 105 / 100:
        return "above target"
    return "matched"


def rate_metrics(row, samples, target, matched):
    def cores(records):
        return statistics.median(r["cpu_seconds"] / r["duration_secs"] for r in records)

    sustained = [s for s in samples if rate_status(s["throughput_rps"], target) == "matched"]
    status = rate_status(row["throughput_rps"], target)
    # Two opposite misses can have an in-range median without a single match.
    if status == "matched" and not sustained:
        status = "mixed misses"
    row.update(target_rps=target, rate_status=status, matched_samples=len(sustained),
               p999_us=statistics.median(s["latency_us"]["p999"] for s in samples),
               cpu_cores=cores(samples))
    if matched:
        row["matched_cpu_us_per_op"] = (statistics.median(s["cpu_us_per_op"] for s in sustained)
                                        if status == "matched" else None)
        row["matched_cores"] = cores(sustained) if status == "matched" else None


def rate_table(rows, matched, repeats):
    lines = ["| Flavor | Target req/s | Achieved req/s | Status | In range | p50 us | p99 us | p99.9 us | CPU us/op | Cores |",
             "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        cpu = row["matched_cpu_us_per_op"] if matched else row["cpu_us_per_op"]
        cores = row["matched_cores"] if matched else row["cpu_cores"]
        cost = "n/a | n/a" if cpu is None else f"{cpu:.3f} | {cores:.3f}"
        lines.append(f"| {row['flavor']} | {row['target_rps']:,} | {row['throughput_rps']:,.2f} | "
                     f"{row['rate_status']} | {row['matched_samples']}/{repeats} | {row['p50_us']:.1f} | "
                     f"{row['p99_us']:.1f} | {row['p999_us']:.1f} | {cost} |")
    return lines


def generate(directory):
    plan = json.loads((directory / "plan.json").read_text())
    settings = plan["settings"]
    points = plan["points"]
    staged = settings.get("sampling") == "two-stage"
    rates = settings.get("rates", [])
    matched = len(rates) == 1
    if rates and staged:
        raise ValueError("offered rates cannot use two-stage sampling")
    selected = set()
    if staged and points:
        if settings["repeats"] < 2:
            raise ValueError("two-stage reports require at least two samples per confirmed load")
        discovery = [read_sample(directory / "results" / f"{i:05d}-1.json", point)
                     for i, point in enumerate(points)]
        indices = grid.shortlist(points, [sample["throughput_rps"] for sample in discovery])
        check_shortlist(directory / "shortlist.json", indices)
        selected = set(indices)
    rows = []
    groups = defaultdict(list)
    for index, point in enumerate(points):
        if point["threads"] != settings["threads"]:
            raise ValueError("worker count changed within a collection")
        if point.get("target_rps") not in (rates or [None]):
            raise ValueError("target_rps does not match collection rates")
        confirmed = not staged or index in selected
        samples = [discovery[index]] if staged else []
        if confirmed:
            samples.extend(read_sample(directory / "results" / f"{index:05d}-{n}.json", point)
                           for n in range(len(samples) + 1, settings["repeats"] + 1))
        row = {k: point[k] for k in LOAD}
        if staged:
            row.update(stage="confirmed" if confirmed else "discovery", samples=len(samples))
        for key in METRICS:
            row[key] = statistics.median(sample[key] for sample in samples)
        for key in ("p50", "p99"):
            row[key + "_us"] = statistics.median(sample["latency_us"][key] for sample in samples)
        if rates:
            rate_metrics(row, samples, point["target_rps"], matched)
        rows.append(row)
        if confirmed:
            groups[point["workload"], point["payload"], point["connections"], point["in_flight"]].append(row)
    exclusions = plan.get("exclusions", [])
    if not rows and not exclusions:
        raise ValueError("empty collection")

    lines = ["# Network benchmark", "",
             f"{settings['profile']} / {settings['runner']} / {settings['threads']} worker(s) per endpoint / "
             f"median of {settings['repeats']} run(s). CPU and RSS are client-side.", "",
             "Revisions: " + ", ".join(f"{k} `{v}`" for k, v in plan["revisions"].items())]
    if settings.get("mana_rearm_fix") and any(p["backend"] != "tcp" for p in plan["points"]):
        lines.extend(["", "RDMA endpoints used the private MANA CQ rearm backport "
                      "(`2e9811b6`), not the system provider."])
    if staged and points:
        lines.extend(["", f"Two-stage: {len(points)} discovery points, {len(selected)} confirmed loads. "
                      "Medians include discovery. TCP ratios use the same load, not the independent TCP peak."])
        lines.extend(peak_table(rows))
    if rates:
        title = "Matched throughput" if matched else "Loaded latency"
        lines.extend(["", f"## {title}", "",
                      "Status compares median achieved req/s to the target. In range counts repeats within +/-5%."])
        if matched:
            lines.append("CPU and cores use only in-range repeats and require an in-range median.")
        else:
            lines.append("Latency and CPU include all repeats, including missed targets.")
    for (workload, payload, connections, depth), group in groups.items():
        lines.extend(["", f"## {workload} / {payload} B / {connections} connection(s) / depth {depth}", ""])
        if rates:
            lines.extend(rate_table(group, matched, settings["repeats"]))
            continue
        lines.extend(["| Flavor | Req/s | p50 us | p99 us | CPU us/op | RSS MiB |",
                      "|---|---:|---:|---:|---:|---:|"])
        for row in group:
            lines.append(f"| {row['flavor']} | {row['throughput_rps']:,.1f} | {row['p50_us']:.1f} | "
                         f"{row['p99_us']:.1f} | {row['cpu_us_per_op']:.3f} | {row['peak_rss_kb']/1024:.2f} |")
    if exclusions:
        lines.extend(["", f"## Excluded points ({len(exclusions)})", ""])
        lines.extend("- " + exclusion(item) for item in exclusions)
    with (directory / "summary.csv").open("w", newline="") as stream:
        fields = [*LOAD, *METRICS, "p50_us", "p99_us"]
        if staged:
            fields.extend(["stage", "samples"])
        if rates:
            fields.extend(RATE_FIELDS)
            if matched:
                fields.extend(["matched_cpu_us_per_op", "matched_cores"])
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    text = "\n".join(lines) + "\n"
    (directory / "report.md").write_text(text)
    print(text, end="")
