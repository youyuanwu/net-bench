"""Write CSV and Markdown from benchmark rows, without reading raw samples."""

import csv
import json
from collections import defaultdict

import mana_counters
from archive.reader import private_mana, read_environment
from archive.validation import METRICS
from backends import RDMA_BACKENDS
from model import GRPC_BANDWIDTH_BYTES, RXE_COUNTERS
from .aggregate import ECHO_FIELDS, FD_CHANGES, LOAD, MANA_FIELDS, confirmed_peaks
from .comparison import COMPARISON_METRICS

RATE_FIELDS = ("target_rps", "rate_status", "matched_samples", "p999_us", "cpu_cores")


def write_csv(path, fields, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_markdown(path, lines):
    text = "\n".join(lines) + "\n"
    path.write_text(text)
    print(text, end="")


def workload_label(point):
    return f"{point['workload']} / {point['case']}" if "case" in point else point["workload"]


def msquic_placement(points):
    allocations = defaultdict(set)
    for p in points:
        if "server_quic_cpus" in p:
            row = (f"| {p['threads']} | {p['cpu_policy']} | {p['app_workers']} / {p['quic_workers']} | "
                   f"`{p['server_app_cpus']}` / `{p['server_quic_cpus']}` | "
                   f"`{p['client_app_cpus']}` / `{p['client_quic_cpus']}` |")
            allocations[row].add(p["connections"])
    if not allocations:
        return []
    return ["", "MsQuic placement (application / native QUIC). The CPU budget is per endpoint.", "",
            "| Budget | Policy | Workers | Server CPUs | Client CPUs | Connections |",
            "|---:|---|---|---|---|---|",
            *(f"{row} {', '.join(map(str, sorted(counts)))} |" for row, counts in allocations.items()), ""]


def infrastructure(hosts, rtt):
    placement = hosts["azure"]
    endpoints = []
    for vm, role in (("vm1", "server"), ("vm2", "client")):
        zone = placement[f"{role}_zone"]
        location = f"zone {zone}" if zone else "regional"
        endpoints.append(f"{role} {hosts[vm]['sku']} ({location})")
    times = ", ".join(f"{path} {value:g} us" for path, value in rtt.items())
    return (f"Azure: {placement['region']} / {placement['topology']}, "
            f"shared PPG: {placement['ppg_alignment'] or 'none'}. {'; '.join(endpoints)}. "
            f"Client-to-server ICMP median (5 probes per path): {times}.")


def archived_infrastructure(directory):
    if not (directory / "environment.json").is_file():
        return []
    hosts = read_environment(directory)
    if "azure" not in hosts:
        return []
    network = json.loads((directory / "network.json").read_text())
    return [infrastructure(hosts, network["icmp_median_us"]), ""]


def echo_table(rows):
    lines = ["", "## Echo diagnostics", "",
             "Worst gap, total gaps >= 100 ms and lowest peak depth across connections and repeats. "
             "Fairness is the median Jain index of measured completions. Gaps include intentional pacing.", "",
             "| Flavor | Bytes | Workers | Conns | Depth | Target req/s | Worst gap us | Gaps >= 100 ms | Min peak | Fairness |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        if "jain_fairness" in row:
            lines.append(f"| {row['flavor']} | {row['payload']} | {row['threads']} | {row['connections']} | "
                         f"{row['in_flight']} | {row.get('target_rps', '-')} | {row['max_reply_gap_us']} | "
                         f"{row['gaps_100ms']} | {row['min_peak_outstanding']} | {row['jain_fairness']:.6f} |")
    return lines


def mana_table(rows):
    lines = ["", "## MANA port 1 counters", "",
             "Whole-trial port-wide deltas summed across repeats, including setup, warmup, shutdown and "
             "unrelated traffic. Requester and responder RNRs can describe the same event; do not add them.", "",
             "| Flavor | Workload | Bytes | Workers | Conns | Depth | Target req/s | Stage | Endpoint | "
             "Requester RNR | Responder RNR | Requester timeout |",
             "|---|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|"]
    for row in rows:
        if MANA_FIELDS[0] not in row:
            continue
        for role in mana_counters.ROLES:
            cells = [row["flavor"], workload_label(row), row["payload"], row["threads"], row["connections"],
                     row["in_flight"], row.get("target_rps", "-"), row.get("stage", "-"), role]
            cells.extend(row[f"{role}_{key}"] for key in mana_counters.EVENTS)
            lines.append("| " + " | ".join(map(str, cells)) + " |")
    return lines


def exclusion(item):
    p = item["point"]
    rate = f", target={p['target_rps']} req/s" if "target_rps" in p else ""
    workers = f"threads={p['threads']}, " if p.get("case") == "peak-throughput" else ""
    return (f"Excluded {p['flavor']} {workload_label(p)} {p['payload']} B, "
            f"{workers}connections={p['connections']}, depth={p['in_flight']}{rate} "
            f"({item['role']}, {item['kind']}): {item['reason']}")


def peak_table(rows):
    lines = ["", "## Confirmed peaks", "",
             "| Workload | Bytes | Flavor | Connections | In-flight | Req/s | CPU us/op | p99 us | vs matched TCP |",
             "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for row, relative in confirmed_peaks(rows):
        ratio = f"{relative:.2f}x" if relative is not None else "n/a"
        lines.append(f"| {row['workload']} | {row['payload']} | {row['flavor']} | {row['connections']} | "
                     f"{row['in_flight']} | {row['throughput_rps']:,.1f} | {row['cpu_us_per_op']:.3f} | "
                     f"{row['p99_us']:.1f} | {ratio} |")
    return lines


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


def paired(directory, plan, rows, pairs):
    settings = plan["settings"]
    lines = ["# Local A/B benchmark", "",
             f"{settings['repeats']} pairs per load, alternating AB and BA. "
             f"Warmup {settings['warmup']} s, measured {settings['duration']} s."]
    lines.extend(msquic_placement(plan["points"]))
    for arm in "AB":
        diagnostics = plan["points"][0].get("diagnostics") or (arm == "B" and settings["compare_echo_diagnostics"])
        lines.append(f"- {arm}: `{plan['binaries'][arm]}`, echo diagnostics {'on' if diagnostics else 'off'}.")
    lines.extend(["", "Changes compare B to A. Req/s, client CPU/op and p99 are arm medians. "
                  "Paired changes are the median and range of within-pair throughput changes. "
                  "Wins count strictly higher B throughput."])
    if settings.get("rates"):
        lines.extend(["", "CPU/op uses in-range repeats only when the arm median meets the target (+/-5%). "
                      "Throughput and latency include all repeats."])
    lines.extend(["", "| Workload | Flavor | Bytes | Threads | Conns | Depth | Target req/s | Req/s A -> B | "
                  "Change | Paired change (range) | B wins | CPU us/op A -> B | p99 us A -> B |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
    diagnostics = []
    for row in rows:
        cells = [row[k] for k in ("workload", "flavor", "payload", "threads", "connections", "in_flight")]
        cells.extend([row["target_rps"] or "-", f"{row['a_throughput_rps']:,.1f} -> {row['b_throughput_rps']:,.1f}",
                      f"{row['throughput_rps_change_pct']:+.1f}%",
                      f"{row['paired_median_pct']:+.1f}% ({row['paired_min_pct']:+.1f}% to {row['paired_max_pct']:+.1f}%)",
                      f"{row['b_wins']}/{row['pairs']}"])
        for metric, precision in (("cpu_us_per_op", 3), ("p99_us", 1)):
            cells.append(" -> ".join(f"{v:.{precision}f}" if v is not None else "n/a"
                                     for v in (row["a_" + metric], row["b_" + metric])))
        lines.append("| " + " | ".join(map(str, cells)) + " |")
        for arm in "ab":
            if f"{arm}_jain_fairness" in row:
                stats = {key: row[f"{arm}_{key}"] for key in ECHO_FIELDS}
                diagnostics.append(dict(row, **stats, flavor=f"{arm.upper()} / {row['flavor']}",
                                        target_rps=row["target_rps"] or "-"))
    if diagnostics:
        lines.extend(echo_table(diagnostics))
    if plan["exclusions"]:
        lines.extend(["", "## Exclusions", "", *(exclusion(item) for item in plan["exclusions"])])
    write_csv(directory / "pairs.csv", list(pairs[0]), pairs)
    write_csv(directory / "summary.csv", list(rows[0]), rows)
    write_markdown(directory / "report.md", lines)


def comparison(directory, baseline, plan, previous, rows):
    lines = ["# Benchmark vs baseline", ""]
    for label, path, archive in (("Baseline", baseline, previous), ("Current", directory, plan)):
        revisions = ", ".join(f"{k} `{v}`" for k, v in archive["revisions"].items())
        lines.append(f"- {label}: `{path.name}`, {archive['settings']['repeats']} repeat(s). {revisions}")
        lines.extend(archived_infrastructure(path))
    lines.extend(msquic_placement(plan["points"]))
    if private_mana(plan):
        lines.append("- Both collections used the private MANA CQ rearm backport (`2e9811b6`).")
        if any(p["backend"] == "rsocket" for p in plan["points"]):
            lines.append("- Both collections used the private librdmacm for rsocket only.")
    lines.extend(["", f"{len(rows)} of {len(plan['points'])} eligible loads were confirmed in both collections. "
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
        for metric, precision in zip(COMPARISON_METRICS, (1, 3, 1)):
            values = [f"{v:,.{precision}f}" if v is not None else "n/a"
                      for v in (row["baseline_" + metric], row[metric])]
            change = row[metric + "_change_pct"]
            delta = f"{change:+.1f}%" if change is not None else "n/a"
            cells.append(f"{values[0]} -> {values[1]} ({delta})")
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    write_csv(directory / "comparison.csv", list(rows[0]), rows)
    write_markdown(directory / "comparison.md", lines)


def compaction_note(points):
    for point in points:
        if "dpdk_compact" in point:
            return ["", f"DPDK requested pre-handoff memory compaction below {point['dpdk_compact']} free "
                    "4 MiB blocks per host. See endpoint logs for individual decisions."]
    return []


def dpdk_quinn_placement(points):
    for point in points:
        if point["flavor"] == "h3-quinn-dpdk":
            threshold = point.get("idle_poll_threshold")
            polling = (f"arms RX interrupts after {threshold} consecutive idle turns"
                       if threshold is not None else "uses busy polling")
            return [f"`h3-quinn-dpdk` uses one DPDK queue and one separate Quinn/Tokio core per host. "
                    f"The queue {polling}."]
    return []


def summary(directory, plan, rows):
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
             *archived_infrastructure(directory),
             f"{settings['profile']} / {settings['runner']} / {settings['threads']} worker(s) per endpoint / "
             f"median of {settings['repeats']} run(s). CPU and RSS are client-side.", "",
             "Revisions: " + ", ".join(f"{k} `{v}`" for k, v in plan["revisions"].items())]
    lines.extend(msquic_placement(points))
    thresholds = defaultdict(set)
    if plan.get("schema_version") == 2:
        for point in points:
            if "idle_poll_threshold" in point:
                thresholds[point["flavor"]].add(point["idle_poll_threshold"])
    if any(p["backend"] == "dpdk" for p in points):
        pairing = ("DPDK runs on both hosts." if plan.get("schema_version") == 2 else
                   "Only `dpdk-both` uses DPDK on both hosts; other DPDK flavors use the kernel TCP client.")
        quinn = dpdk_quinn_placement(points)
        if quinn:
            lines.extend(["", pairing, *quinn])
        else:
            lines.extend(["", f"{pairing} Each DPDK worker owns one hardware queue."])
        for threshold in sorted(thresholds["dpdk-adaptive"]):
            lines.append(f"`dpdk-adaptive` arms RX interrupts after {threshold} consecutive idle turns.")
        lines.extend(compaction_note(points))
    if any(p["backend"] == "xdp" for p in points):
        cores = settings.get("xdp_cores")
        placement = f"CPU IDs in queue order: `{cores}`." if cores else "Linux schedules the workers."
        pairing = ("AF_XDP runs on both hosts." if plan.get("schema_version") == 2 else
                   "`xdp` uses the kernel TCP client; `xdp-both` uses AF_XDP on both hosts.")
        lines.extend(["", f"XDP uses native attachment, AF_XDP copy mode and {settings['threads']} "
                      f"queue(s) per XDP endpoint. {placement} {pairing}"])
        for threshold in sorted(thresholds["xdp-adaptive"]):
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
                      "(`rdma_ip`) versus TCP, QUIC, DPDK and XDP (`data_ip`)."])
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
    diagnostics = any("jain_fairness" in row for row in rows)
    if diagnostics:
        lines.extend(echo_table(rows))
    if exclusions:
        lines.extend(["", f"## Excluded points ({len(exclusions)})", ""])
        lines.extend("- " + exclusion(item) for item in exclusions)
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
    if diagnostics:
        fields.extend(ECHO_FIELDS)
    if any(MANA_FIELDS[0] in row for row in rows):
        fields.extend(MANA_FIELDS)
        lines.extend(mana_table(rows))
    write_csv(directory / "summary.csv", fields, rows)
    write_markdown(directory / "report.md", lines)


def peak(directory, plan, rows, winners, grpc, payload):
    settings = plan["settings"]
    fields = [*LOAD, *METRICS, "p50_us", "p99_us", "case", "backend", "stage", "samples"]
    if grpc:
        fields.extend(["payload_gbps", "cpu_s_per_gib"])
    diagnostics = any("jain_fairness" in row for row in rows)
    if diagnostics:
        fields.extend(ECHO_FIELDS)
    counters = any(MANA_FIELDS[0] in row for row in rows)
    if counters:
        fields.extend(MANA_FIELDS)
    write_csv(directory / "summary.csv", fields, winners)
    write_csv(directory / "candidates.csv", fields, rows)
    title = "Peak echo throughput"
    if grpc:
        title = "Peak gRPC payload bandwidth" if payload >= GRPC_BANDWIDTH_BYTES else "Peak gRPC throughput"
    lines = [f"# {title}", "",
             *archived_infrastructure(directory),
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
    lines.extend(msquic_placement(plan["points"]))
    if quinn := dpdk_quinn_placement(plan["points"]):
        lines.extend([*quinn, ""])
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
    if diagnostics:
        lines.extend(echo_table(winners))
    if counters:
        lines.extend(mana_table(rows))
    lines.extend(compaction_note(plan["points"]))
    if settings.get("split_networks"):
        lines.extend(["", "RDMA uses the primary network; TCP, QUIC, DPDK and XDP use the secondary data network."])
    if private_mana(plan):
        lines.extend(["", "MANA RDMA paths used the private CQ rearm backport (`2e9811b6`)."])
        if any(row["backend"] == "rsocket" for row in winners):
            lines.append("Only rsocket used the private librdmacm.")
    if plan["exclusions"]:
        lines.extend(["", "## Excluded discovery and possible refinement points", ""])
        lines.extend("- " + exclusion(item) for item in plan["exclusions"])
    write_markdown(directory / "report.md", lines)
