"""Validate endpoint output and report medians for matching loads only."""

import csv
import json
import math
import statistics
from collections import defaultdict

LOAD = ("workload", "payload", "connections", "in_flight", "threads", "flavor")
METRICS = ("throughput_rps", "cpu_us_per_op", "peak_rss_kb")


def read_sample(path, point, *, archived=True):
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a benchmark result")
    expected = {k: point[k] for k in ("mode", "transport", "connections", "threads", "in_flight")}
    expected.update(payload_bytes=point["payload"], duration_secs=point["duration"], errors=0,
                    completion_mode=point.get("completion_mode"), api_version=point.get("api_version"),
                    target_rps=None)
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
    for key in ("throughput_rps", "total_requests", "p50", "p99", "cpu_us_per_op", "peak_rss_kb"):
        value = latency.get(key) if key in ("p50", "p99") else data.get(key)
        if (type(value) not in (float, int) or not math.isfinite(value) or value < 0
                or (key in ("throughput_rps", "total_requests") and value == 0)):
            raise ValueError(f"{path}: invalid {key}={value}")
    return data


def exclusion(item):
    p = item["point"]
    return (f"Excluded {p['flavor']} {p['workload']} {p['payload']} B, "
            f"connections={p['connections']}, depth={p['in_flight']} "
            f"({item['role']}, {item['kind']}): {item['reason']}")


def generate(directory):
    plan = json.loads((directory / "plan.json").read_text())
    settings = plan["settings"]
    rows = []
    groups = defaultdict(list)
    for index, point in enumerate(plan["points"]):
        if point["threads"] != settings["threads"]:
            raise ValueError("worker count changed within a collection")
        samples = [read_sample(directory / "results" / f"{index:05d}-{n}.json", point)
                   for n in range(1, settings["repeats"] + 1)]
        row = {k: point[k] for k in LOAD}
        for key in METRICS:
            row[key] = statistics.median(sample[key] for sample in samples)
        for key in ("p50", "p99"):
            row[key + "_us"] = statistics.median(sample["latency_us"][key] for sample in samples)
        rows.append(row)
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
    for (workload, payload, connections, depth), group in groups.items():
        lines.extend(["", f"## {workload} / {payload} B / {connections} connection(s) / depth {depth}", "",
                      "| Flavor | Req/s | p50 us | p99 us | CPU us/op | RSS MiB |",
                      "|---|---:|---:|---:|---:|---:|"])
        for row in group:
            lines.append(f"| {row['flavor']} | {row['throughput_rps']:,.1f} | {row['p50_us']:.1f} | "
                         f"{row['p99_us']:.1f} | {row['cpu_us_per_op']:.3f} | {row['peak_rss_kb']/1024:.2f} |")
    if exclusions:
        lines.extend(["", f"## Excluded points ({len(exclusions)})", ""])
        lines.extend("- " + exclusion(item) for item in exclusions)
    with (directory / "summary.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[*LOAD, *METRICS, "p50_us", "p99_us"])
        writer.writeheader()
        writer.writerows(rows)
    text = "\n".join(lines) + "\n"
    (directory / "report.md").write_text(text)
    print(text, end="")
