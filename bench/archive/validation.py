"""Check the client result contract independently of aggregation or rendering."""

import math

import mana_counters
from backends import NIC_BACKENDS, RDMA_BACKENDS
from model import RXE_COUNTERS

METRICS = ("throughput_rps", "cpu_us_per_op", "peak_rss_kb")


def sample(path, data, point, *, archived):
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
        if point["backend"] == "h3":
            expected["flavor"] = point["flavor"]
        elif point["backend"] in NIC_BACKENDS:
            expected["flavor"] = point["flavor"]
            expected["idle_poll_threshold"] = point.get("idle_poll_threshold")
        elif point["backend"] == "libfabric":
            expected["threading"] = point["threading"]
    for key in ("backend", "threading", "provider", "flavor", "workload", "dpdk_compact"):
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
    if point.get("diagnostics") == "echo":
        echo_diagnostics(path, data, point)
    elif "echo_diagnostics" in data:
        raise ValueError(f"{path}: unexpected echo_diagnostics")
    if archived:
        observations(path, data, point)


def observations(path, data, point):
    """Check controller observations after capture and again on archive reads."""
    if "mana_counters" in point:
        if point["backend"] not in RDMA_BACKENDS:
            raise ValueError(f"{path}: MANA counters require an RDMA backend")
        mana_counters.deltas(point, data)
    elif "mana_snapshots" in data or "mana_counters" in data:
        raise ValueError(f"{path}: unexpected MANA observations")
    if "arm" in point:
        if data.get("diagnostics") != point.get("diagnostics"):
            raise ValueError(f"{path}: unexpected A/B diagnostics setting")
        if point["backend"] in RDMA_BACKENDS:
            rxe(point["flavor"], data)


def echo_diagnostics(path, data, point):
    stats = data.get("echo_diagnostics")
    if point["workload"] != "echo" or not isinstance(stats, dict):
        raise ValueError(f"{path}: expected echo_diagnostics for echo")
    connections = stats.get("connections")
    if not isinstance(connections, list) or not connections or len(connections) != point["connections"]:
        raise ValueError(f"{path}: invalid echo_diagnostics connection count")
    counts = []
    for i, conn in enumerate(connections):
        fields = ("completed", "peak_outstanding", "max_reply_gap_us", "gaps_100ms")
        if not isinstance(conn, dict) or any(type(conn.get(k)) is not int or conn[k] < 0 for k in fields):
            raise ValueError(f"{path}: invalid echo_diagnostics connection {i}")
        peak = conn["peak_outstanding"]
        if peak > point["in_flight"] or (not peak and (conn["completed"] or conn["max_reply_gap_us"])):
            raise ValueError(f"{path}: invalid peak_outstanding for connection {i}")
        if (conn["max_reply_gap_us"] >= 100_000) != (conn["gaps_100ms"] > 0):
            raise ValueError(f"{path}: inconsistent reply gaps for connection {i}")
        counts.append(conn["completed"])
    total = sum(counts)
    if type(data["total_requests"]) is not int or total != data["total_requests"]:
        raise ValueError(f"{path}: echo_diagnostics counts do not match total_requests")
    fairness = stats.get("jain_fairness")
    expected = total**2 / (len(counts) * sum(n**2 for n in counts))
    if type(fairness) not in (int, float) or not 0 < fairness <= 1 or not math.isclose(fairness, expected):
        raise ValueError(f"{path}: invalid jain_fairness")


def rxe(flavor, sample):
    counters = sample.get("rxe")
    if not isinstance(counters, dict) or any(type(counters.get(k)) is not int or counters[k] < 0
                                            for k in RXE_COUNTERS):
        raise ValueError(f"{flavor}: invalid RXE counters")
    worst = sample["latency_us"].get("max")
    if type(worst) not in (int, float) or not math.isfinite(worst) or worst < 0:
        raise ValueError(f"{flavor}: invalid maximum latency")
