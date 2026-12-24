"""Named configurations, independent of the local or SSH execution environment."""

from dataclasses import dataclass
from itertools import product


@dataclass(frozen=True)
class Flavor:
    backend: str
    transport: str
    completion: str | None
    threading: str = "shared"

    def supports(self, workload):
        return workload == "echo" or (
            self.backend in ("tcp", "rdma") and self.completion != "busy-poll"
        )


PRIMARY = ("tcp", "rdma", "fabric")
RDMA_BACKENDS = {"rdma", "libfabric"}
NIC_BACKENDS = {"dpdk", "xdp"}
FLAVORS = {
    "tcp": Flavor("tcp", "tcp", None),
    "xdp": Flavor("xdp", "tcp", "busy", "queue"),
    "dpdk": Flavor("dpdk", "tcp", "busy", "lcore"),
    "rdma": Flavor("rdma", "read-ring", "shared-fd"),
    "rdma-fd": Flavor("rdma", "read-ring", "fd"),
    "rdma-busy": Flavor("rdma", "read-ring", "busy-poll"),
    "rdma-send": Flavor("rdma", "send-recv", "shared-fd"),
    "rdma-send-fd": Flavor("rdma", "send-recv", "fd"),
    "rdma-send-busy": Flavor("rdma", "send-recv", "busy-poll"),
    "rdma-credit": Flavor("rdma", "credit-ring", "shared-fd"),
    "rdma-credit-fd": Flavor("rdma", "credit-ring", "fd"),
    "rdma-credit-busy": Flavor("rdma", "credit-ring", "busy-poll"),
    "fabric": Flavor("libfabric", "read-ring", "fd"),
    "fabric-busy": Flavor("libfabric", "read-ring", "busy-poll"),
    "fabric-send": Flavor("libfabric", "send-recv", "fd"),
    "fabric-send-busy": Flavor("libfabric", "send-recv", "busy-poll"),
    "fabric-credit": Flavor("libfabric", "credit-ring", "fd"),
    "fabric-credit-busy": Flavor("libfabric", "credit-ring", "busy-poll"),
}
TCP_MODES = {"echo": "echo", "grpc": "tcp", "http1": "tcp1"}
STREAM_MODES = {"echo": "stream-echo", "grpc": "rh2", "http1": "rh1"}
PROFILES = {
    "smoke": dict(payload=[64], connections=[1], in_flight=[1], warmup=1, duration=3, repeats=1),
    "standard": dict(payload=[64, 8192], connections=[1, 4, 16], in_flight=[1, 4],
                     warmup=2, duration=5, repeats=3),
}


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
    if args.rate:
        if "grpc" in args.workload:
            raise ValueError("--rate supports echo and http1 only")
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
            if flavor.backend == "dpdk" and args.threads.bit_count() != 1:
                raise ValueError("dpdk requires --threads to be a power of two")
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
            if flavor.transport == "read-ring":
                point.update(ring_max_msg=4096, ring_queue_depth=43)
            elif flavor.transport == "credit-ring":
                size_limit, slots = (65536, 8) if flavor.backend == "libfabric" else (4096, 7)
                point.update(ring_max_msg=size_limit, ring_queue_depth=slots)
            points.append(point)
    return settings, points


def endpoint_args(point):
    args = []
    for key in ("mode", "transport", "completion_mode", "threads", "connections",
                "in_flight", "payload", "ring_max_msg", "ring_queue_depth"):
        if key in point:
            args.extend(["--" + key.replace("_", "-"), str(point[key])])
    return args


def client_args(point):
    args = ["--report", "json", "--warmup", str(point["warmup"]), "--duration", str(point["duration"])]
    if "target_rps" in point:
        args.extend(["--target-rps", str(point["target_rps"])])
    return args


def client_timeout(point):
    return point["warmup"] + point["duration"] + 30 + point["connections"]


def binary_family(point):
    return "rdma" if point["backend"] == "tcp" else point["backend"]
