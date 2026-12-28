"""Peak search policy shared by preview, collection and offline replay."""

from collections import defaultdict
from itertools import pairwise


def neighbors(axis, value):
    for low, high in pairwise(axis):
        if high - low > 1 and value in (low, high):
            yield (low + high) // 2


def adjacent(settings, count, depth):
    for mid in neighbors(settings["connections"], count):
        yield mid, depth
    for mid in neighbors(settings["in_flight"], depth):
        yield count, mid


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


def timing(stage: str, settings: dict) -> dict[str, int]:
    """Probes use the plan's short windows; only finalists use full timing."""
    if stage == "confirmation":
        return {"warmup": settings["warmup"], "duration": settings["duration"]}
    return {}


def select(settings, points, evaluate):
    """Evaluate each stage in order; results are keyed by eligible point index."""
    nearby = neighborhoods(settings, points)
    probes = evaluate("discovery", list(nearby), 1)
    refine = [index for i in best(points, probes, 1) for index in nearby[i]]
    probes.update(evaluate("refinement", refine, 1))
    finalists = best(points, probes, 2)
    confirmed = evaluate("confirmation", finalists, settings["repeats"])
    winners = [confirmed[i] for i in best(points, confirmed, 1)]
    return sorted(winners, key=lambda row: row["throughput_rps"], reverse=True)
