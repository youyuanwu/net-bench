"""Validate endpoint output and report medians for matching loads only."""

import csv
import json
import math
import statistics
from collections import defaultdict

from backends import BACKENDS, NIC_BACKENDS, RDMA_BACKENDS
from host_probe import MANA_PROVIDER
from local import RXE_COUNTERS

LOAD = ("workload", "payload", "connections", "in_flight", "threads", "flavor")
METRICS = ("throughput_rps", "cpu_us_per_op", "peak_rss_kb")
RATE_FIELDS = ("target_rps", "rate_status", "matched_samples", "p999_us", "cpu_cores")
FD_CHANGES = {"throughput_rps": "throughput_vs_fd_pct", "cpu_us_per_op": "cpu_us_per_op_vs_fd_pct"}


def read_sample(path, point, *, archived=True):
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a benchmark result")
    if not archived or "result_version" in data:
        version = data.get("result_version")
        if type(version) is not int or version != 1:
            raise ValueError(f"{path}: expected result_version=1, got {version!r}")
    expected = {k: point[k] for k in ("mode", "transport", "connections", "threads", "in_flight")}
    expected.update(payload_bytes=point["payload"], duration_secs=point["duration"], errors=0,
                    completion_mode=point.get("completion_mode"), api_version=point.get("api_version"),
                    target_rps=point.get("target_rps"))
    if archived:
        expected.update(point)
    else:
        expected["backend"] = point["backend"]
        if point["backend"] in NIC_BACKENDS:
            expected["flavor"] = point["flavor"]
            expected["idle_poll_threshold"] = point.get("idle_poll_threshold")
        elif point["backend"] == "libfabric":
            expected["threading"] = point["threading"]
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


def workload_label(point):
    return f"{point['workload']} / {point['case']}" if "case" in point else point["workload"]


def exclusion(item):
    p = item["point"]
    rate = f", target={p['target_rps']} req/s" if "target_rps" in p else ""
    workers = f"threads={p['threads']}, " if p.get("case") == "peak-throughput" else ""
    return (f"Excluded {p['flavor']} {workload_label(p)} {p['payload']} B, "
            f"{workers}connections={p['connections']}, depth={p['in_flight']}{rate} "
            f"({item['role']}, {item['kind']}): {item['reason']}")


def load_key(point):
    return tuple(point[k] for k in LOAD if k != "flavor")


def path_key(point):
    return point["workload"], point["payload"], point["threads"], point["flavor"]


def legacy_shortlist(path, points, discovery):
    groups = defaultdict(list)
    for i, point in enumerate(points):
        groups[path_key(point)].append(i)
    selected = set()
    for group in groups.values():
        selected.update(sorted(group, key=lambda i: discovery[i]["throughput_rps"], reverse=True)[:2])
    loads = {load_key(points[i]) for i in selected}
    selected.update(i for i, p in enumerate(points) if p["flavor"] == "tcp" and load_key(p) in loads)
    indices = json.loads(path.read_text())
    if indices != sorted(selected) or any(type(i) is not int for i in indices):
        raise ValueError(f"{path}: shortlist does not match discovery results")
    return selected


def peak_table(rows):
    peaks, tcp = {}, {}
    for row in rows:
        if row["stage"] != "confirmed":
            continue
        key = path_key(row)
        if key not in peaks or row["throughput_rps"] > peaks[key]["throughput_rps"]:
            peaks[key] = row
        if row["flavor"] == "tcp":
            tcp[load_key(row)] = row["throughput_rps"]

    lines = ["", "## Confirmed peaks", "",
             "| Workload | Bytes | Flavor | Connections | In-flight | Req/s | CPU us/op | p99 us | vs matched TCP |",
             "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for row in peaks.values():
        baseline = tcp.get(load_key(row))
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


def percent_change(current, baseline):
    return (current / baseline - 1) * 100 if baseline and current is not None else None


def fd_metrics(points, rows):
    names = {"read-ring": "rdma", "send-recv": "rdma-send", "credit-ring": "rdma-credit"}
    if len(points) % 2:
        raise ValueError("fd-compare requires complete FD/SharedFd pairs")
    for index in range(0, len(points), 2):
        base, other = points[index:index + 2]
        name = names.get(base["transport"])
        if (not name or base["backend"] != "rdma" or base.get("completion_mode") != "fd"
                or base["flavor"] != name
                or other != dict(base, flavor=name + "-shared-fd", completion_mode="shared-fd")):
            raise ValueError(f"fd-compare requires matching FD/SharedFd loads at index {index}")
        fd, shared = rows[index:index + 2]
        for metric, field in FD_CHANGES.items():
            shared[field] = percent_change(shared[metric], fd[metric])


def rxe_metrics(row, samples):
    for sample in samples:
        counters = sample.get("rxe")
        if not isinstance(counters, dict) or any(type(counters.get(k)) is not int or counters[k] < 0
                                                for k in RXE_COUNTERS):
            raise ValueError(f"{row['flavor']}: invalid RXE counters")
        worst = sample["latency_us"].get("max")
        if type(worst) not in (int, float) or not math.isfinite(worst) or worst < 0:
            raise ValueError(f"{row['flavor']}: invalid maximum latency")
    row["max_us"] = max(s["latency_us"]["max"] for s in samples)
    for key in RXE_COUNTERS:
        row[key] = sum(s["rxe"][key] for s in samples)


def native_changes(points, rows):
    def key(point):
        return load_key(point), point["transport"], point["completion_mode"]

    native = {key(p): row["throughput_rps"] for p, row in zip(points, rows) if p["backend"] == "rdma"}
    for point, row in zip(points, rows):
        if point["backend"] == "libfabric":
            row["throughput_vs_native_pct"] = percent_change(row["throughput_rps"], native.get(key(point)))


def median_row(point, samples):
    row = {k: point[k] for k in LOAD}
    if "case" in point:
        row["case"] = point["case"]
    for key in METRICS:
        row[key] = statistics.median(sample[key] for sample in samples)
    for key in ("p50", "p99"):
        row[key + "_us"] = statistics.median(sample["latency_us"][key] for sample in samples)
    return row


def summarize(directory, *, compare_rates=False):
    plan = json.loads((directory / "plan.json").read_text())
    if plan.get("schema_version", 1) not in (1, 2):
        raise ValueError(f"{directory}: unsupported benchmark plan version")
    settings = plan["settings"]
    if settings.get("profile") == "peak":
        raise ValueError("peak searches select different loads; use sweep for matched baseline comparisons")
    points = plan["points"]
    staged = settings.get("sampling") == "two-stage"
    paired = settings.get("comparison") == "fd-compare"
    rates = settings.get("rates", [])
    matched = len(rates) == 1
    rxe = settings["runner"] == "local" and not (staged or paired or rates)
    if paired and (rates or staged):
        raise ValueError("fd-compare requires exhaustive sampling without offered rates")
    if rates and staged:
        raise ValueError("offered rates cannot use two-stage sampling")
    selected = set()
    if staged and points:
        if settings["repeats"] < 2:
            raise ValueError("two-stage reports require at least two samples per confirmed load")
        discovery = [read_sample(directory / "results" / f"{i:05d}-1.json", point)
                     for i, point in enumerate(points)]
        selected = legacy_shortlist(directory / "shortlist.json", points, discovery)
    rows = []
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
        row = median_row(point, samples)
        if staged:
            row.update(stage="confirmed" if confirmed else "discovery", samples=len(samples))
        if rates:
            rate_metrics(row, samples, point["target_rps"], matched or compare_rates)
        if rxe and point["backend"] != "tcp":
            rxe_metrics(row, samples)
        rows.append(row)
    if not rows and not plan.get("exclusions"):
        raise ValueError("empty collection")
    if paired:
        fd_metrics(points, rows)
    if rxe:
        native_changes(points, rows)
    return plan, rows


def archived_family(plan, point, role):
    if plan.get("schema_version", 1) == 1:
        if role == "client" and point["backend"] in NIC_BACKENDS and not point["flavor"].endswith("-both"):
            return "rdma"
    if point["backend"] not in BACKENDS:
        raise ValueError(f"unknown archived backend: {point['backend']}")
    return BACKENDS[point["backend"]].family


def private_mana(plan):
    # Older archives recorded an explicit flag instead of resolved provider metadata.
    return plan["settings"].get("mana_rearm_fix", False) or any("mana_provider" in p for p in plan["points"])


def comparison_input(directory):
    plan, rows = summarize(directory, compare_rates=True)
    settings = plan["settings"]
    env = json.loads((directory / "environment.json").read_text())
    # Endpoint revisions can change, but runtime libraries and providers cannot.
    if not isinstance(env, dict):
        raise ValueError(f"{directory}: invalid environment")
    runner = settings["runner"]
    if runner == "local" and not isinstance(settings.get("rust_log"), str):
        raise ValueError(f"{directory}: local archive has no recorded RUST_LOG filter for comparison")
    for name, role in (("vm1", "server"), ("vm2", "client")):
        families = {archived_family(plan, point, role) for point in plan["points"]}
        host = env if runner == "local" else env.get(name)
        if not isinstance(host, dict) or not isinstance(host.get("sha256"), dict):
            raise ValueError(f"{directory}: missing {role} environment or hashes")
        for family in ("rdma", "libfabric", "dpdk", "xdp"):
            binary = f"{family}-bench-{role}"
            digest = host["sha256"].pop(binary, None)
            if family in families and not digest:
                raise ValueError(f"{directory}: missing hash for {binary}")
    context = (runner, private_mana(plan), settings.get("rust_log", "info"), env)
    indexed = {}
    for point, row in zip(plan["points"], rows, strict=True):
        if settings.get("mana_rearm_fix") and point["backend"] in RDMA_BACKENDS:
            point = dict(point, mana_provider=MANA_PROVIDER)
        # A named case and an identical custom sweep measure the same load.
        identity = tuple(sorted((k, v) for k, v in point.items() if k != "case"))
        key = archived_family(plan, point, "client"), identity
        if key in indexed:
            raise ValueError(f"{directory}: duplicate load in plan")
        indexed[key] = row
    return plan, context, indexed


def compare(directory, baseline):
    plan, context, current = comparison_input(directory)
    previous, old_context, old = comparison_input(baseline)
    if context != old_context:
        raise ValueError("baseline requires the same runner, logging, hardware and provider environment")
    if current.keys() != old.keys():
        raise ValueError("baseline requires the same eligible loads, timing and transport settings")
    metrics = ("throughput_rps", "cpu_us_per_op", "p99_us")
    rows = []
    for key, row in current.items():
        prior = old[key]
        if any(r.get("stage") == "discovery" for r in (prior, row)):
            continue
        result = {k: row[k] for k in LOAD}
        if "case" in row:
            result["case"] = row["case"]
        result["target_rps"] = row.get("target_rps")
        for metric in metrics:
            field = "matched_cpu_us_per_op" if metric == "cpu_us_per_op" and "target_rps" in row else metric
            result["baseline_" + metric] = prior[field]
            result[metric] = row[field]
            result[metric + "_change_pct"] = percent_change(row[field], prior[field])
        rows.append(result)
    if not rows:
        raise ValueError("no loads confirmed in both collections")

    lines = ["# Benchmark vs baseline", ""]
    for label, path, archive in (("Baseline", baseline, previous), ("Current", directory, plan)):
        revisions = ", ".join(f"{k} `{v}`" for k, v in archive["revisions"].items())
        lines.append(f"- {label}: `{path.name}`, {archive['settings']['repeats']} repeat(s). {revisions}")
    if private_mana(plan):
        lines.append("- Both collections used the private MANA CQ rearm backport (`2e9811b6`).")
        if any(p["backend"] == "rsocket" for p in plan["points"]):
            lines.append("- Both collections used the private librdmacm for rsocket only.")
    lines.extend(["", f"{len(rows)} of {len(current)} eligible loads were confirmed in both collections. "
                  "Cells show baseline -> current medians (change). Higher throughput and lower client "
                  "CPU/op and p99 are better."])
    if plan["settings"].get("rates"):
        lines.extend(["", "At offered rates, CPU/op uses only in-range repeats when the median meets the target."])
    lines.extend(["", "| Workload | Bytes | Threads | Conns | Depth | Flavor | Target req/s | "
                  "Req/s | CPU us/op | p99 us |",
                  "|---|---:|---:|---:|---:|---|---:|---:|---:|---:|"])
    for row in rows:
        cells = [workload_label(row), row["payload"], row["threads"], row["connections"], row["in_flight"], row["flavor"]]
        cells.append(row["target_rps"] or "-")
        for metric, precision in zip(metrics, (1, 3, 1)):
            values = [f"{v:,.{precision}f}" if v is not None else "n/a"
                      for v in (row["baseline_" + metric], row[metric])]
            change = row[metric + "_change_pct"]
            delta = f"{change:+.1f}%" if change is not None else "n/a"
            cells.append(f"{values[0]} -> {values[1]} ({delta})")
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    with (directory / "comparison.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    text = "\n".join(lines) + "\n"
    (directory / "comparison.md").write_text(text)
    print(text, end="")


def generate(directory):
    plan, rows = summarize(directory)
    settings = plan["settings"]
    points = plan["points"]
    exclusions = plan.get("exclusions", [])
    staged = settings.get("sampling") == "two-stage"
    paired = settings.get("comparison") == "fd-compare"
    rates = settings.get("rates", [])
    matched = len(rates) == 1
    groups = defaultdict(list)
    rxe = any("max_us" in row for row in rows)
    for row in rows:
        if row.get("stage") != "discovery":
            groups[workload_label(row), row["payload"], row["connections"], row["in_flight"]].append(row)

    lines = ["# Dedicated FD vs SharedFd" if paired else "# Network benchmark", "",
             f"{settings['profile']} / {settings['runner']} / {settings['threads']} worker(s) per endpoint / "
             f"median of {settings['repeats']} run(s). CPU and RSS are client-side.", "",
             "Revisions: " + ", ".join(f"{k} `{v}`" for k, v in plan["revisions"].items())]
    thresholds = defaultdict(set)
    if plan.get("schema_version") == 2:
        for point in points:
            if "idle_poll_threshold" in point:
                thresholds[point["backend"]].add(point["idle_poll_threshold"])
    if any(p["backend"] == "dpdk" for p in points):
        pairing = ("DPDK runs on both hosts." if plan.get("schema_version") == 2 else
                   "Only `dpdk-both` uses DPDK on both hosts; other DPDK flavors use the kernel TCP client.")
        lines.extend(["", f"{pairing} Each DPDK worker owns one hardware queue."])
        for threshold in sorted(thresholds["dpdk"]):
            lines.append(f"`dpdk-adaptive` arms RX interrupts after {threshold} consecutive idle turns.")
    if any(p["backend"] == "xdp" for p in points):
        cores = settings.get("xdp_cores")
        placement = f"CPU IDs in queue order: `{cores}`." if cores else "Linux schedules the workers."
        pairing = ("AF_XDP runs on both hosts." if plan.get("schema_version") == 2 else
                   "`xdp` uses the kernel TCP client; `xdp-both` uses AF_XDP on both hosts.")
        lines.extend(["", f"XDP uses native attachment, AF_XDP copy mode and {settings['threads']} "
                      f"queue(s) per XDP endpoint. {placement} {pairing}"])
        for threshold in sorted(thresholds["xdp"]):
            lines.append(f"`xdp-adaptive` waits for AF_XDP socket readiness after {threshold} consecutive idle rounds.")
        if any(p["backend"] == "xdp" and p.get("poll_mode") == "interrupt" for p in points):
            lines.append("`xdp-interrupt` waits for AF_XDP socket readiness after the first idle round.")
        if any(p["backend"] == "xdp" and p.get("poll_mode", "busy") == "busy" for p in points):
            lines.append("`xdp` uses busy polling.")
    if any(p["backend"] == "rdma" for p in points):
        modes = dict.fromkeys(f"`{p['flavor']}`: {p['completion_mode']}" for p in points if p["backend"] == "rdma")
        lines.extend(["", "Native RDMA completion: " + ", ".join(modes) + "."])
    if settings.get("split_networks"):
        lines.extend(["", "The server inventory specifies different addresses for RDMA transports "
                      "(`rdma_ip`) versus TCP, DPDK and XDP (`data_ip`)."])
    if private_mana(plan) and any(p["backend"] in RDMA_BACKENDS for p in points):
        lines.extend(["", "RDMA endpoints used the private MANA CQ rearm backport "
                      "(`2e9811b6`), not the system provider."])
        if any(p["backend"] == "rsocket" for p in points):
            lines.append("Only rsocket used the private librdmacm with zero inline and initialized control writes.")
    if settings.get("native_ring_sizing") == "adaptive":
        lines.extend(["", "Native rings used adaptive sizing based on payload and in-flight depth. "
                      "Libfabric settings are unchanged; see `plan.json` for each load."])
    if staged and points:
        confirmed = sum(row["stage"] == "confirmed" for row in rows)
        lines.extend(["", f"Two-stage: {len(points)} discovery points, {confirmed} confirmed loads. "
                      "Medians include discovery. TCP ratios use the same load, not the independent TCP peak."])
        lines.extend(peak_table(rows))
    if paired:
        lines.extend(["", "Changes compare SharedFd to dedicated FD at the same load and transport. "
                      "Higher req/s and lower CPU us/op are better."])
    if rxe:
        lines.extend(["", "Libfabric req/s changes use native RDMA at the same load, transport and completion mode. "
                      "Worst latency is the maximum across repeats. RXE counters are link-wide totals "
                      "including setup, warmup and unrelated traffic."])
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
        extra = " Req/s vs FD | CPU/op vs FD |" if paired else ""
        if rxe:
            extra = " Req/s vs native | Worst us | RNR | Retries | Out of seq |"
        lines.extend(["| Flavor | Req/s | p50 us | p99 us | CPU us/op | RSS MiB |" + extra,
                      "|---|---:|---:|---:|---:|---:|" + "---:|" * extra.count("|")])
        for row in group:
            line = (f"| {row['flavor']} | {row['throughput_rps']:,.1f} | {row['p50_us']:.1f} | "
                    f"{row['p99_us']:.1f} | {row['cpu_us_per_op']:.3f} | {row['peak_rss_kb']/1024:.2f} |")
            if paired:
                for field in FD_CHANGES.values():
                    value = row.get(field)
                    line += f" {value:+.1f}% |" if value is not None else " n/a |"
            if rxe:
                change = row.get("throughput_vs_native_pct")
                line += f" {change:+.1f}% |" if change is not None else " n/a |"
                line += "".join(f" {row.get(k, 'n/a')} |" for k in ("max_us", *RXE_COUNTERS))
            lines.append(line)
    if exclusions:
        lines.extend(["", f"## Excluded points ({len(exclusions)})", ""])
        lines.extend("- " + exclusion(item) for item in exclusions)
    with (directory / "summary.csv").open("w", newline="") as stream:
        fields = [*LOAD, *METRICS, "p50_us", "p99_us"]
        if settings.get("cases"):
            fields.append("case")
        if staged:
            fields.extend(["stage", "samples"])
        if paired:
            fields.extend(FD_CHANGES.values())
        if rxe:
            fields.extend(["throughput_vs_native_pct", "max_us", *RXE_COUNTERS])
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
