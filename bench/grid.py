"""Named configurations, independent of the local or SSH execution environment."""

from itertools import product

from model import BenchmarkPoint, Flavor, Load, Settings

PRIMARY = ("tcp", "rdma", "fabric")
RDMA_BACKENDS = {"rdma", "libfabric"}
NIC_BACKENDS = {"dpdk", "xdp"}
FLAVORS = {f.name: f for f in (
    Flavor("tcp", "tcp", "tcp", None),
    Flavor("xdp", "xdp", "tcp", "busy", "queue"),
    Flavor("dpdk", "dpdk", "tcp", "busy", "lcore"),
    Flavor("rdma", "rdma", "read-ring", "shared-fd"),
    Flavor("rdma-fd", "rdma", "read-ring", "fd"),
    Flavor("rdma-busy", "rdma", "read-ring", "busy-poll"),
    Flavor("rdma-send", "rdma", "send-recv", "shared-fd"),
    Flavor("rdma-send-fd", "rdma", "send-recv", "fd"),
    Flavor("rdma-send-busy", "rdma", "send-recv", "busy-poll"),
    Flavor("rdma-credit", "rdma", "credit-ring", "shared-fd"),
    Flavor("rdma-credit-fd", "rdma", "credit-ring", "fd"),
    Flavor("rdma-credit-busy", "rdma", "credit-ring", "busy-poll"),
    Flavor("fabric", "libfabric", "read-ring", "fd"),
    Flavor("fabric-busy", "libfabric", "read-ring", "busy-poll"),
    Flavor("fabric-send", "libfabric", "send-recv", "fd"),
    Flavor("fabric-send-busy", "libfabric", "send-recv", "busy-poll"),
    Flavor("fabric-credit", "libfabric", "credit-ring", "fd"),
    Flavor("fabric-credit-busy", "libfabric", "credit-ring", "busy-poll"),
)}
TCP_MODES = {"echo": "echo", "grpc": "tcp", "http1": "tcp1"}
STREAM_MODES = {"echo": "stream-echo", "grpc": "rh2", "http1": "rh1"}
PROFILES = {
    "smoke": dict(payload=(64,), connections=(1,), in_flight=(1,), warmup=1, duration=3, repeats=1),
    "standard": dict(payload=(64, 8192), connections=(1, 4, 16), in_flight=(1, 4),
                     warmup=2, duration=5, repeats=3),
}


def settings_for(args) -> Settings:
    single = args.command == "run"
    if single:
        for key in ("flavor", "workload", "payload", "connections", "in_flight", "rate"):
            if len(getattr(args, key) or []) > 1:
                raise ValueError(f"run accepts one --{key.replace('_', '-')}; use collect for sweeps")
    cores = ()
    if args.xdp_cores is not None:
        if not any(FLAVORS[name].backend == "xdp" for name in args.flavor or ()):
            raise ValueError("--xdp-cores requires an XDP flavor")
        values = [value.strip() for value in args.xdp_cores.split(",")]
        if (len(values) != args.threads or not all(value.isdecimal() for value in values)
                or len(set(map(int, values))) != args.threads):
            raise ValueError("--xdp-cores requires one distinct nonnegative CPU ID per thread")
        cores = tuple(map(int, values))
    defaults = PROFILES[args.profile]
    depths = args.in_flight or defaults["in_flight"]
    if args.rate and args.in_flight is None:
        depths = (64,) if "echo" in args.workload else (1,)
    settings = Settings(
        profile="single" if single else args.profile, runner="local" if args.local else args.runner,
        threads=args.threads, payload=tuple(args.payload or defaults["payload"]),
        connections=tuple(args.connections or defaults["connections"]), in_flight=tuple(depths),
        warmup=defaults["warmup"] if args.warmup is None else args.warmup,
        duration=args.duration or defaults["duration"], repeats=args.repeats or defaults["repeats"],
        rates=tuple(args.rate or ()), xdp_cores=cores, mana_rearm_fix=args.mana_rearm_fix,
        rust_log=args.rust_log if single or args.local else None, save_logs=not single or args.save_logs,
    )
    if settings.rates:
        if "grpc" in args.workload:
            raise ValueError("--rate supports echo and http1 only")
        if any(rate > 2**53 for rate in settings.rates):
            raise ValueError("--rate exceeds the exact integer range of the client report")
        # Each connection issues sequence n at n * connections / rate, starting at zero.
        warmup, duration = settings.warmup, settings.duration
        for count, rate in product(settings.connections, settings.rates):
            first = (warmup * rate + count - 1) // count
            if first * count >= (warmup + duration) * rate:
                raise ValueError(f"--rate {rate} with {count} connections schedules no requests in "
                                 f"the measurement window [{warmup}, {warmup + duration}) seconds")
    return settings


def plan(args) -> tuple[Settings, list[BenchmarkPoint]]:
    settings = settings_for(args)
    points = []
    for workload in args.workload:
        flavors = args.flavor or [name for name in PRIMARY if FLAVORS[name].supports(workload)]
        depths = settings.in_flight
        if workload == "http1":
            if args.in_flight is not None and args.in_flight != [1]:
                raise ValueError("http1 requires --in-flight 1")
            depths = (1,)
        for size, count, depth, rate, name in product(settings.payload, settings.connections,
                                                      depths, settings.rates or (None,), flavors):
            flavor = FLAVORS[name]
            if not flavor.supports(workload):
                raise ValueError(f"{name} does not support {workload}")
            if flavor.backend == "dpdk" and args.threads.bit_count() != 1:
                raise ValueError("dpdk requires --threads to be a power of two")
            if flavor.backend in NIC_BACKENDS and args.local:
                raise ValueError(f"{name} requires two hosts with dedicated data NICs")
            modes = TCP_MODES if flavor.transport == "tcp" else STREAM_MODES
            load = Load(workload, settings.threads, size, count, depth, settings.warmup, settings.duration, rate)
            size_limit, slots = 0, 0
            if flavor.transport == "read-ring":
                size_limit, slots = 4096, 43
            elif flavor.transport == "credit-ring":
                size_limit, slots = (65536, 8) if flavor.backend == "libfabric" else (4096, 7)
            points.append(BenchmarkPoint(load, flavor, modes[workload], size_limit, slots,
                                         settings.xdp_cores if flavor.backend == "xdp" else ()))
    return settings, points


def endpoint_args(point: BenchmarkPoint) -> list[str]:
    load, flavor = point.load, point.flavor
    args = ["--mode", point.mode, "--transport", flavor.transport]
    if flavor.completion and flavor.transport != "tcp":
        args.extend(["--completion-mode", flavor.completion])
    args.extend(["--threads", str(load.threads), "--connections", str(load.connections),
                 "--in-flight", str(load.in_flight), "--payload", str(load.payload)])
    if point.ring_queue_depth:
        args.extend(["--ring-max-msg", str(point.ring_max_msg), "--ring-queue-depth", str(point.ring_queue_depth)])
    return args


def client_args(point: BenchmarkPoint) -> list[str]:
    load = point.load
    args = ["--report", "json", "--warmup", str(load.warmup), "--duration", str(load.duration)]
    if load.target_rps is not None:
        args.extend(["--target-rps", str(load.target_rps)])
    return args


def binary_family(point: BenchmarkPoint) -> str:
    return "rdma" if point.flavor.backend == "tcp" else point.flavor.backend
