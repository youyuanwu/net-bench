"""Check the client result contract independently of aggregation or rendering."""

import math

from backends import NIC_BACKENDS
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


def rxe(flavor, sample):
    counters = sample.get("rxe")
    if not isinstance(counters, dict) or any(type(counters.get(k)) is not int or counters[k] < 0
                                            for k in RXE_COUNTERS):
        raise ValueError(f"{flavor}: invalid RXE counters")
    worst = sample["latency_us"].get("max")
    if type(worst) not in (int, float) or not math.isfinite(worst) or worst < 0:
        raise ValueError(f"{flavor}: invalid maximum latency")
