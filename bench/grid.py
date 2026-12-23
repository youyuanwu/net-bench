"""Named configurations, independent of the local or SSH execution environment."""

from dataclasses import dataclass
from itertools import product


@dataclass(frozen=True)
class Flavor:
    backend: str
    transport: str
    completion: str | None = "fd"
    threading: str = "shared"

    def supports(self, workload):
        return workload == "echo" or (
            self.backend in ("tcp", "rdma") and self.completion != "busy-poll"
        )


PRIMARY = ("tcp", "rdma", "fabric", "rsocket")
FLAVORS = {
    "tcp": Flavor("tcp", "tcp", None),
    "rdma": Flavor("rdma", "read-ring"),
    "fabric": Flavor("libfabric", "read-ring"),
    "rsocket": Flavor("rsocket", "rsocket", "blocking", "blocking"),
    "rdma-send": Flavor("rdma", "send-recv"),
    "rdma-credit": Flavor("rdma", "credit-ring"),
    "rdma-shared-fd": Flavor("rdma", "read-ring", "shared-fd"),
    "rdma-busy": Flavor("rdma", "read-ring", "busy-poll"),
    "fabric-send": Flavor("libfabric", "send-recv"),
    "fabric-send-busy": Flavor("libfabric", "send-recv", "busy-poll"),
    "fabric-credit": Flavor("libfabric", "credit-ring"),
    "fabric-local": Flavor("libfabric", "read-ring", threading="local"),
    "fabric-busy": Flavor("libfabric", "read-ring", "busy-poll"),
}
TCP_MODES = {"echo": "echo", "grpc": "tcp", "http1": "tcp1"}
STREAM_MODES = {"echo": "stream-echo", "grpc": "rh2", "http1": "rh1"}
PROFILES = {
    "smoke": dict(payload=[64], connections=[1], in_flight=[1], warmup=1, duration=3, repeats=1),
    "standard": dict(payload=[64, 8192], connections=[1, 4, 16], in_flight=[1, 4],
                     warmup=2, duration=5, repeats=3),
    "full": dict(payload=[64, 8192], connections=[1, 4, 16, 64], in_flight=[1, 4, 16],
                 warmup=2, duration=5, repeats=3),
}


def plan(args):
    settings = {key: getattr(args, key) if getattr(args, key) is not None else default
                for key, default in PROFILES[args.profile].items()}
    settings.update(profile=args.profile, threads=args.threads, runner="local" if args.local else "ssh")
    if args.sampling == "two-stage":
        if settings["repeats"] < 2:
            raise ValueError("two-stage sampling requires --repeats >= 2, including discovery")
        settings["sampling"] = args.sampling
    points = []
    for workload in args.workload:
        flavors = args.flavor or [name for name in PRIMARY if FLAVORS[name].supports(workload)]
        depths = settings["in_flight"]
        if workload == "http1":
            if args.in_flight is not None and args.in_flight != [1]:
                raise ValueError("http1 requires --in-flight 1")
            depths = [1]
        for size, count, depth, name in product(settings["payload"], settings["connections"],
                                                 depths, flavors):
            flavor = FLAVORS[name]
            if not flavor.supports(workload):
                raise ValueError(f"{name} does not support {workload}")
            if flavor.threading == "local" and args.threads != 1:
                raise ValueError("fabric-local requires --threads 1")
            modes = TCP_MODES if flavor.backend == "tcp" else STREAM_MODES
            point = dict(flavor=name, workload=workload, backend=flavor.backend,
                         transport=flavor.transport, threading=flavor.threading,
                         mode=modes[workload],
                         threads=args.threads, payload=size, connections=count, in_flight=depth,
                         warmup=settings["warmup"], duration=settings["duration"])
            if flavor.completion:
                point["completion_mode"] = flavor.completion
            if flavor.backend == "rdma":
                point["api_version"] = "v3"
            if flavor.backend == "libfabric":
                point["provider"] = "verbs"
            if flavor.transport == "read-ring":
                point.update(ring_max_msg=4096, ring_queue_depth=43)
            elif flavor.transport == "credit-ring":
                size_limit, slots = (65536, 8) if flavor.backend == "libfabric" else (4096, 7)
                point.update(ring_max_msg=size_limit, ring_queue_depth=slots)
            points.append(point)
    return settings, points


def path_key(point):
    return point["workload"], point["payload"], point["threads"], point["flavor"]


def load_key(point):
    return point["workload"], point["payload"], point["threads"], point["connections"], point["in_flight"]


def candidate_groups(points):
    groups = {}
    for index, point in enumerate(points):
        groups.setdefault(path_key(point), []).append(index)
    return groups


def shortlist(points, rates):
    selected = set()
    for indices in candidate_groups(points).values():
        # Stable sort keeps plan order on ties.
        selected.update(sorted(indices, key=rates.__getitem__, reverse=True)[:2])
    loads = {load_key(points[i]) for i in selected}
    selected.update(i for i, p in enumerate(points) if p["flavor"] == "tcp" and load_key(p) in loads)
    return sorted(selected)


def sample_limit(points, repeats):
    # Each non-TCP winner can add at most one control from its own workload.
    groups = candidate_groups(points)
    winners = {}
    for (workload, payload, threads, flavor), indices in groups.items():
        if flavor != "tcp":
            key = workload, payload, threads
            winners[key] = winners.get(key, 0) + min(2, len(indices))
    controls = sum(min(len(indices), 2 + winners.get(key[:3], 0))
                   for key, indices in groups.items() if key[3] == "tcp")
    return len(points) + (sum(winners.values()) + controls) * (repeats - 1)


def endpoint_args(point):
    args = []
    for key in ("mode", "transport", "completion_mode", "threads", "connections",
                "in_flight", "payload", "ring_max_msg", "ring_queue_depth"):
        if key in point:
            args.extend(["--" + key.replace("_", "-"), str(point[key])])
    if point["backend"] == "libfabric":
        args.extend(["--threading", point["threading"]])
    return args


def client_args(point):
    return ["--report", "json", "--warmup", str(point["warmup"]), "--duration", str(point["duration"])]


def client_timeout(point):
    return point["warmup"] + point["duration"] + 30 + point["connections"]


def binary_family(point):
    # TCP and rsocket use the native benchmark crate, not the RDMA stream API.
    return "libfabric" if point["backend"] == "libfabric" else "rdma"
