"""Match compatible archive inputs and calculate changes for confirmed loads."""

from archive.reader import private_mana, read_environment
from backends import BACKENDS, NIC_BACKENDS, RDMA_BACKENDS
from host_probe import MANA_PROVIDER
from .aggregate import LOAD, percent_change, summarize

COMPARISON_METRICS = ("throughput_rps", "cpu_us_per_op", "p99_us")


def archived_family(plan, point, role):
    if plan.get("schema_version", 1) == 1:
        if role == "client" and point["backend"] in NIC_BACKENDS and not point["flavor"].endswith("-both"):
            return "rdma"
    if point["backend"] not in BACKENDS:
        raise ValueError(f"unknown archived backend: {point['backend']}")
    return BACKENDS[point["backend"]].family


def comparison_input(directory):
    plan, rows = summarize(directory, compare_rates=True)
    settings = plan["settings"]
    env = read_environment(directory)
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
    rows = []
    for key, row in current.items():
        prior = old[key]
        if any(r.get("stage") == "discovery" for r in (prior, row)):
            continue
        result = {k: row[k] for k in LOAD}
        if "case" in row:
            result["case"] = row["case"]
        result["target_rps"] = row.get("target_rps")
        for metric in COMPARISON_METRICS:
            field = "matched_cpu_us_per_op" if metric == "cpu_us_per_op" and "target_rps" in row else metric
            result["baseline_" + metric] = prior[field]
            result[metric] = row[field]
            result[metric + "_change_pct"] = percent_change(row[field], prior[field])
        rows.append(result)
    if not rows:
        raise ValueError("no loads confirmed in both collections")
    return plan, previous, rows
