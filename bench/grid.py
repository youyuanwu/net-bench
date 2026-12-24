"""Named configurations, independent of the local or SSH execution environment."""

from itertools import product

from backends import BACKENDS
from backends.nic import parse_xdp_cores
from model import BenchmarkPoint, Flavor, Load, Settings

PRIMARY = ("tcp", "rdma-read", "fabric")
FLAVORS = {f.name: f for f in (
    Flavor("tcp", "tcp", "tcp", None),
    Flavor("xdp", "xdp", "tcp", "busy", "queue"),
    Flavor("dpdk", "dpdk", "tcp", "busy", "lcore"),
    Flavor("rdma-read", "rdma", "read-ring", "shared-fd"),
    Flavor("rdma-read-fd", "rdma", "read-ring", "fd"),
    Flavor("rdma-read-busy", "rdma", "read-ring", "busy-poll"),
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
    cores = parse_xdp_cores(args.xdp_cores, args.threads, [FLAVORS[name] for name in args.flavor or PRIMARY])
    defaults = PROFILES[args.profile]
    depths = args.in_flight or defaults["in_flight"]
    if args.rate and args.in_flight is None:
        depths = (64,) if "echo" in args.workload else (1,)
    settings = Settings(
        profile="single" if single else args.profile, runner="local" if args.local else "ssh",
        threads=args.threads, payload=tuple(args.payload or defaults["payload"]),
        connections=tuple(args.connections or defaults["connections"]), in_flight=tuple(depths),
        warmup=defaults["warmup"] if args.warmup is None else args.warmup,
        duration=args.duration or defaults["duration"], repeats=args.repeats or defaults["repeats"],
        rates=tuple(args.rate or ()), xdp_cores=cores, mana_rearm_fix=args.mana_rearm_fix,
        rust_log=args.rust_log if single or args.local else "info", save_logs=not single or args.save_logs,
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
        flavors = [FLAVORS[name] for name in args.flavor or PRIMARY]
        depths = settings.in_flight
        if workload == "http1":
            if args.in_flight is not None and args.in_flight != [1]:
                raise ValueError("http1 requires --in-flight 1")
            depths = (1,)
        for size, count, depth, rate, flavor in product(settings.payload, settings.connections,
                                                        depths, settings.rates or (None,), flavors):
            backend = BACKENDS[flavor.backend]
            if not backend.supports(flavor, workload):
                if args.flavor:
                    raise ValueError(f"{flavor.name} does not support {workload}")
                continue
            load = Load(workload, settings.threads, size, count, depth, settings.warmup, settings.duration, rate)
            points.append(backend.plan(flavor, load, settings))
    return settings, points
