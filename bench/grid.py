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
RDMA_BACKENDS = {"rdma", "libfabric", "rsocket"}
NIC_BACKENDS = {"dpdk", "xdp"}
FLAVORS = {
    "tcp": Flavor("tcp", "tcp", None),
    "xdp": Flavor("xdp", "tcp", "busy", "queue"),
    "xdp-both": Flavor("xdp", "tcp", "busy", "queue"),
    "dpdk": Flavor("dpdk", "tcp", "busy", "lcore"),
    "dpdk-both": Flavor("dpdk", "tcp", "busy", "lcore"),
    "dpdk-interrupt": Flavor("dpdk", "tcp", "interrupt", "lcore"),
    "dpdk-adaptive": Flavor("dpdk", "tcp", "adaptive", "lcore"),
    "rdma": Flavor("rdma", "read-ring"),
    "fabric": Flavor("libfabric", "read-ring"),
    "rsocket": Flavor("rsocket", "rsocket", "blocking", "blocking"),
    "rsocket-busy": Flavor("rsocket", "rsocket", "busy-poll"),
    "rdma-send": Flavor("rdma", "send-recv"),
    "rdma-send-shared-fd": Flavor("rdma", "send-recv", "shared-fd"),
    "rdma-send-busy": Flavor("rdma", "send-recv", "busy-poll"),
    "rdma-credit": Flavor("rdma", "credit-ring"),
    "rdma-credit-shared-fd": Flavor("rdma", "credit-ring", "shared-fd"),
    "rdma-credit-busy": Flavor("rdma", "credit-ring", "busy-poll"),
    "rdma-shared-fd": Flavor("rdma", "read-ring", "shared-fd"),
    "rdma-busy": Flavor("rdma", "read-ring", "busy-poll"),
    "fabric-send": Flavor("libfabric", "send-recv"),
    "fabric-send-busy": Flavor("libfabric", "send-recv", "busy-poll"),
    "fabric-credit": Flavor("libfabric", "credit-ring"),
    "fabric-credit-busy": Flavor("libfabric", "credit-ring", "busy-poll"),
    "fabric-busy": Flavor("libfabric", "read-ring", "busy-poll"),
    "fabric-local": Flavor("libfabric", "read-ring", threading="local"),
    "fabric-local-busy": Flavor("libfabric", "read-ring", "busy-poll", "local"),
    "fabric-send-local": Flavor("libfabric", "send-recv", threading="local"),
    "fabric-send-local-busy": Flavor("libfabric", "send-recv", "busy-poll", "local"),
    "fabric-credit-local": Flavor("libfabric", "credit-ring", threading="local"),
    "fabric-credit-local-busy": Flavor("libfabric", "credit-ring", "busy-poll", "local"),
}
FD_PAIRS = {
    "read-ring": ("rdma", "rdma-shared-fd"),
    "send-recv": ("rdma-send", "rdma-send-shared-fd"),
    "credit-ring": ("rdma-credit", "rdma-credit-shared-fd"),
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


def fd_flavors(requested):
    transports = {}
    for name in requested or ():
        transport = FLAVORS[name].transport
        if name not in FD_PAIRS.get(transport, ()):
            raise ValueError("fd-compare accepts only native FD or SharedFd flavors")
        transports[transport] = FD_PAIRS[transport]
    return [name for pair in (transports or FD_PAIRS).values() for name in pair]


def fd_pairs(points):
    if len(points) % 2:
        raise ValueError("fd-compare requires complete FD/SharedFd pairs")
    for index in range(0, len(points), 2):
        fd, shared = points[index:index + 2]
        names = FD_PAIRS.get(fd["transport"])
        if (not names or fd["backend"] != "rdma" or fd.get("completion_mode") != "fd"
                or fd["flavor"] != names[0]
                or shared != dict(fd, flavor=names[1], completion_mode="shared-fd")):
            raise ValueError(f"fd-compare requires matching FD/SharedFd loads at index {index}")
        yield fd, shared


def plan(args):
    settings = {key: getattr(args, key) if getattr(args, key) is not None else default
                for key, default in PROFILES[args.profile].items()}
    settings.update(profile=args.profile, threads=args.threads, runner="local" if args.local else args.runner)
    if args.local:
        settings["rust_log"] = args.rust_log
    requested = args.flavor
    if args.xdp_cores is not None:
        if not any(FLAVORS[name].backend == "xdp" for name in requested or ()):
            raise ValueError("--xdp-cores requires an XDP flavor")
        cores = [value.strip() for value in args.xdp_cores.split(",")]
        if (len(cores) != args.threads or not all(value.isdecimal() for value in cores)
                or len(set(map(int, cores))) != args.threads):
            raise ValueError("--xdp-cores requires one distinct nonnegative CPU ID per thread")
        settings["xdp_cores"] = ",".join(str(int(cpu)) for cpu in cores)
    if args.command == "run":
        for key in ("flavor", "workload", "payload", "connections", "in_flight", "rate"):
            if len(getattr(args, key) or []) > 1:
                raise ValueError(f"run accepts one --{key.replace('_', '-')}; use collect for sweeps")
        settings.update(profile="single", rust_log=args.rust_log, save_logs=args.save_logs)
    elif args.comparison == "fd-compare":
        if args.rate or args.sampling != "exhaustive":
            raise ValueError("fd-compare requires exhaustive sampling without --rate")
        requested = fd_flavors(requested)
        settings["comparison"] = args.comparison
    if args.rate:
        if "grpc" in args.workload:
            raise ValueError("--rate supports echo and http1 only")
        if args.sampling == "two-stage":
            raise ValueError("--rate cannot be combined with two-stage peak sampling")
        if any(rate > 2**53 for rate in args.rate):
            raise ValueError("--rate exceeds the exact integer range of the client report")
        # Each connection issues sequence n at n * connections / rate, starting at zero.
        warmup, duration = settings["warmup"], settings["duration"]
        for count, rate in product(settings["connections"], args.rate):
            first = (warmup * rate + count - 1) // count
            if first * count >= (warmup + duration) * rate:
                raise ValueError(f"--rate {rate} with {count} connections schedules no requests in "
                                 f"the measurement window [{warmup}, {warmup + duration}) seconds")
        settings["rates"] = args.rate
        if args.in_flight is None:
            settings["in_flight"] = [64] if "echo" in args.workload else [1]
    if args.sampling == "two-stage":
        if settings["repeats"] < 2:
            raise ValueError("two-stage sampling requires --repeats >= 2, including discovery")
        settings["sampling"] = args.sampling
    points = []
    for workload in args.workload:
        flavors = requested or [name for name in PRIMARY if FLAVORS[name].supports(workload)]
        depths = settings["in_flight"]
        if workload == "http1":
            if args.in_flight is not None and args.in_flight != [1]:
                raise ValueError("http1 requires --in-flight 1")
            depths = [1]
        for size, count, depth, rate, name in product(settings["payload"], settings["connections"],
                                                      depths, args.rate or [None], flavors):
            flavor = FLAVORS[name]
            if not flavor.supports(workload):
                raise ValueError(f"{name} does not support {workload}")
            if name == "dpdk-both" and args.threads.bit_count() != 1:
                raise ValueError("dpdk-both requires --threads to be a power of two")
            if flavor.threading == "local" and args.threads != 1:
                raise ValueError(f"{name} requires --threads 1")
            if flavor.backend in NIC_BACKENDS and args.local:
                raise ValueError(f"{name} requires two hosts with dedicated data NICs")
            modes = TCP_MODES if flavor.transport == "tcp" else STREAM_MODES
            point = dict(flavor=name, workload=workload, backend=flavor.backend,
                         transport=flavor.transport, threading=flavor.threading,
                         mode=modes[workload],
                         threads=args.threads, payload=size, connections=count, in_flight=depth,
                         warmup=settings["warmup"], duration=settings["duration"])
            if rate is not None:
                point["target_rps"] = rate
            if flavor.backend in NIC_BACKENDS:
                point["poll_mode"] = flavor.completion
                if flavor.backend == "xdp":
                    point.update(xdp_mode="native", xdp_io="copy")
                    if "xdp_cores" in settings:
                        point["xdp_cores"] = settings["xdp_cores"]
            elif flavor.completion:
                point["completion_mode"] = flavor.completion
            if flavor.backend == "rdma":
                point["api_version"] = "v3"
            if flavor.backend == "libfabric":
                point["provider"] = "verbs"
            if (args.native_ring_sizing == "adaptive" and flavor.backend == "rdma"
                    and flavor.transport in ("read-ring", "credit-ring")):
                limit = max(4096, size + (0 if workload == "echo" else 1024))
                if limit > 16384:
                    raise ValueError(f"adaptive native ring message size {limit} exceeds 16384 bytes")
                queue = max(16, 2 * depth) if flavor.transport == "read-ring" else 7
                point.update(ring_max_msg=limit, ring_queue_depth=queue)
                settings["native_ring_sizing"] = args.native_ring_sizing
            elif flavor.transport == "read-ring":
                point.update(ring_max_msg=4096, ring_queue_depth=43)
            elif flavor.transport == "credit-ring":
                size_limit, slots = (65536, 8) if flavor.backend == "libfabric" else (4096, 7)
                point.update(ring_max_msg=size_limit, ring_queue_depth=slots)
            points.append(point)
    if args.native_ring_sizing == "adaptive" and "native_ring_sizing" not in settings:
        raise ValueError("--native-ring-sizing adaptive requires a native read-ring or credit-ring flavor")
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
    args = ["--report", "json", "--warmup", str(point["warmup"]), "--duration", str(point["duration"])]
    if "target_rps" in point:
        args.extend(["--target-rps", str(point["target_rps"])])
    return args


def client_timeout(point):
    return point["warmup"] + point["duration"] + 30 + point["connections"]


def binary_family(point, role="server"):
    if point["backend"] in NIC_BACKENDS and (role == "server" or point["flavor"].endswith("-both")):
        return point["backend"]
    # TCP and rsocket use the native benchmark crate, not the RDMA stream API.
    return "libfabric" if point["backend"] == "libfabric" else "rdma"
