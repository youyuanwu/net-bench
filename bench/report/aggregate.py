"""Aggregate validated repetitions without depending on a report format."""

import statistics
from collections import defaultdict

import mana_counters
from archive import reader, sample_path, validation
from archive.validation import METRICS
from backends import RDMA_BACKENDS
from model import RXE_COUNTERS

LOAD = ("workload", "payload", "connections", "in_flight", "threads", "flavor")
ECHO_FIELDS = ("max_reply_gap_us", "gaps_100ms", "min_peak_outstanding", "jain_fairness")
MANA_FIELDS = tuple(f"{role}_{key}" for role in mana_counters.ROLES for key in mana_counters.EVENTS)
FD_CHANGES = {"throughput_rps": "throughput_vs_fd_pct", "cpu_us_per_op": "cpu_us_per_op_vs_fd_pct"}


def peak_row(point, samples, stage):
    row = median_row(point, samples)
    row.update(stage="confirmed" if stage == "confirmation" else stage, samples=len(samples), backend=point["backend"])
    if point["workload"] == "grpc":
        # A fixed request size makes the RPC/s and payload bandwidth rankings identical.
        row["payload_gbps"] = row["throughput_rps"] * point["payload"] * 8 / 1e9
        row["cpu_s_per_gib"] = row["cpu_us_per_op"] * 2**30 / (point["payload"] * 1e6)
    return row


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
    reader.check_selection(path, sorted(selected), "shortlist does not match discovery results")
    return selected


def confirmed_peaks(rows):
    peaks, tcp = {}, {}
    for row in rows:
        if row["stage"] != "confirmed":
            continue
        key = path_key(row)
        if key not in peaks or row["throughput_rps"] > peaks[key]["throughput_rps"]:
            peaks[key] = row
        if row["flavor"] == "tcp":
            tcp[load_key(row)] = row["throughput_rps"]
    for row in peaks.values():
        baseline = tcp.get(load_key(row))
        ratio = row["throughput_rps"] / baseline if baseline and row["flavor"] != "tcp" else None
        yield row, ratio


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
        validation.rxe(row["flavor"], sample)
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
    if "mana_counters" in point:
        deltas = [mana_counters.deltas(point, sample) for sample in samples]
        row.update({key: sum(d[key] for d in deltas) for key in MANA_FIELDS})
    if point.get("diagnostics") == "echo":
        stats = [sample["echo_diagnostics"] for sample in samples]
        connections = [conn for run in stats for conn in run["connections"]]
        row.update(max_reply_gap_us=max(c["max_reply_gap_us"] for c in connections),
                   gaps_100ms=sum(c["gaps_100ms"] for c in connections),
                   min_peak_outstanding=min(c["peak_outstanding"] for c in connections),
                   jain_fairness=statistics.median(run["jain_fairness"] for run in stats))
    return row


def summarize(directory, *, plan=None, compare_rates=False):
    if plan is None:
        plan = reader.read_plan(directory)
    if plan.get("schema_version", 1) not in (1, 2):
        raise ValueError(f"{directory}: unsupported benchmark plan version")
    settings = plan["settings"]
    if settings.get("profile") == "peak":
        raise ValueError("peak searches select different loads; use sweep for matched baseline comparisons")
    if settings.get("comparison") == "ab":
        raise ValueError("A/B experiments have their own paired report; use report without --baseline")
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
        discovery = [reader.read_sample(sample_path(directory, i, 1), point)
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
            samples.extend(reader.read_repeats(directory, point, index, settings["repeats"], first=len(samples) + 1))
        row = median_row(point, samples)
        if staged:
            row.update(stage="confirmed" if confirmed else "discovery", samples=len(samples))
        if rates:
            rate_metrics(row, samples, point["target_rps"], matched or compare_rates)
        if rxe and point["backend"] in RDMA_BACKENDS:
            rxe_metrics(row, samples)
        rows.append(row)
    if not rows and not plan.get("exclusions"):
        raise ValueError("empty collection")
    if paired:
        fd_metrics(points, rows)
    if rxe:
        native_changes(points, rows)
    return plan, rows
