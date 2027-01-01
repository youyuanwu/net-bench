"""Named configurations, independent of the local or SSH execution environment."""

from dataclasses import replace
from itertools import product

from backends import BACKENDS, NIC_BACKENDS
from backends.nic import parse_xdp_cores
from model import BenchmarkPoint, Flavor, Load, Settings

ADAPTIVE_IDLE_TURNS = 8
REGULAR = ("tcp", "rdma-read", "fabric-read", "rsocket")
LATENCY_FLAVORS = {
    "latency": (*REGULAR, "dpdk-adaptive", "xdp-adaptive"),
    "latency-busy": ("rdma-read-busy", "fabric-read-busy", "rsocket-busy", "dpdk", "xdp"),
}
PRIMARY = (*REGULAR, "dpdk", "xdp")
H3_TRANSPORTS = ("quinn", "msquic", "s2n", "quiche")
FLAVORS = {f.name: f for f in (
    Flavor("tcp", "tcp", "tcp", None),
    *(Flavor(f"h3-{transport}", "h3", transport, None) for transport in H3_TRANSPORTS),
    Flavor("h3-quinn-dpdk", "dpdk", "quinn", "adaptive", "bridge", idle_poll_threshold=ADAPTIVE_IDLE_TURNS),
    Flavor("rsocket", "rsocket", "rsocket", "blocking", "blocking"),
    Flavor("rsocket-busy", "rsocket", "rsocket", "busy-poll"),
    Flavor("xdp", "xdp", "tcp", "busy", "queue"),
    Flavor("xdp-interrupt", "xdp", "tcp", "interrupt", "queue"),
    Flavor("xdp-adaptive", "xdp", "tcp", "adaptive", "queue", idle_poll_threshold=ADAPTIVE_IDLE_TURNS),
    Flavor("dpdk", "dpdk", "tcp", "busy", "lcore"),
    Flavor("dpdk-adaptive", "dpdk", "tcp", "adaptive", "lcore", idle_poll_threshold=ADAPTIVE_IDLE_TURNS),
    Flavor("rdma-read", "rdma", "read-ring", "shared-fd"),
    Flavor("rdma-read-fd", "rdma", "read-ring", "fd"),
    Flavor("rdma-read-busy", "rdma", "read-ring", "busy-poll"),
    Flavor("rdma-send", "rdma", "send-recv", "shared-fd"),
    Flavor("rdma-send-fd", "rdma", "send-recv", "fd"),
    Flavor("rdma-send-busy", "rdma", "send-recv", "busy-poll"),
    Flavor("rrsocket", "rdma", "rrsocket", "shared-fd"),
    Flavor("rrsocket-fd", "rdma", "rrsocket", "fd"),
    Flavor("rrsocket-busy", "rdma", "rrsocket", "busy-poll"),
    Flavor("fabric-read", "libfabric", "read-ring", "fd"),
    Flavor("fabric-read-busy", "libfabric", "read-ring", "busy-poll"),
    Flavor("fabric-send", "libfabric", "send-recv", "fd"),
    Flavor("fabric-send-busy", "libfabric", "send-recv", "busy-poll"),
)}
CASES = {
    # Payload bytes, connections, in-flight requests per connection.
    "latency": (64, 1, 1),
    "latency-busy": (64, 1, 1),
    "efficiency": (64, 16, 4),
}
PROFILES = {
    "smoke": dict(payload=(64,), connections=(1,), in_flight=(1,), warmup=1, duration=3, repeats=1),
    "standard": dict(payload=(64, 8192), connections=(1, 4, 16), in_flight=(1, 4),
                     warmup=2, duration=5, repeats=3),
}


def worker_counts(args) -> tuple[int, ...]:
    if args.threads is not None:
        return tuple(args.threads) if args.command == "peak" else (args.threads,)
    if "h3-quinn-dpdk" in (args.flavor or ()):
        return (2,)
    return (1, 2) if args.command == "peak" else (1,)


def settings_for(args) -> Settings:
    single = args.command == "run"
    if single:
        for key in ("flavor", "workload", "payload", "connections", "in_flight", "rate"):
            if len(getattr(args, key) or []) > 1:
                raise ValueError(f"run accepts one --{key.replace('_', '-')}; use sweep for multiple values")
    defaults = PROFILES[args.profile]
    settings = Settings(
        profile="single" if single else args.profile, runner="local" if args.local else "ssh",
        threads=worker_counts(args)[0],
        warmup=defaults["warmup"] if args.warmup is None else args.warmup,
        duration=args.duration or defaults["duration"], repeats=args.repeats or defaults["repeats"],
        rates=tuple(args.rate or ()),
        rust_log=args.rust_log if single or args.local else "info", save_logs=not single or args.save_logs,
    )
    if args.command == "collect":
        cases = tuple(args.case or LATENCY_FLAVORS)
        if "efficiency" in cases and len(cases) != 1:
            raise ValueError("run --case efficiency separately from unpaced cases")
        if cases == ("efficiency",):
            if len(settings.rates) != 1:
                raise ValueError("--case efficiency requires exactly one --rate; use sweep for multiple rates")
        elif settings.rates:
            raise ValueError("collect --rate requires --case efficiency; use sweep for custom loads")
        return replace(settings, cases=cases)

    depths = args.in_flight or defaults["in_flight"]
    if args.rate and args.in_flight is None:
        depths = (64,) if any(w in ("echo", "grpc") for w in args.workload) else (1,)
    return replace(settings, payload=tuple(args.payload or defaults["payload"]),
                   connections=tuple(args.connections or defaults["connections"]), in_flight=tuple(depths))


def validate_rate(load: Load):
    rate = load.target_rps
    if rate is None:
        return
    if rate > 2**53:
        raise ValueError("--rate exceeds the exact integer range of the client report")
    # Each connection issues sequence n at n * connections / rate, starting at zero.
    count, warmup, duration = load.connections, load.warmup, load.duration
    first = (warmup * rate + count - 1) // count
    if first * count >= (warmup + duration) * rate:
        raise ValueError(f"--rate {rate} with {count} connections schedules no requests in "
                         f"the measurement window [{warmup}, {warmup + duration}) seconds")


def loads(args, settings: Settings):
    if settings.cases:
        rate = settings.rates[0] if settings.rates else None
        for name in settings.cases:
            size, count, depth = CASES[name]
            yield Load("echo", settings.threads, size, count, depth, settings.warmup, settings.duration, rate, name,
                       diagnostics=args.diagnostics)
        return

    for workload in args.workload:
        depths = settings.in_flight
        if workload == "http1":
            if args.in_flight is not None and args.in_flight != [1]:
                raise ValueError("http1 requires --in-flight 1")
            depths = (1,)
        for size, count, depth, rate in product(settings.payload, settings.connections, depths, settings.rates or (None,)):
            yield Load(workload, settings.threads, size, count, depth, settings.warmup, settings.duration, rate,
                       diagnostics=args.diagnostics)


def flavors_for(args, settings: Settings, case: str | None) -> list[Flavor]:
    if not args.flavor:
        return [FLAVORS[name] for name in LATENCY_FLAVORS.get(case, PRIMARY)
                if not args.local or FLAVORS[name].backend not in NIC_BACKENDS]

    flavors = [FLAVORS[name] for name in args.flavor]
    if case not in LATENCY_FLAVORS:
        return flavors
    selected = []
    for flavor in flavors:
        target = "latency-busy" if flavor.completion in ("busy", "busy-poll") else "latency"
        if target not in settings.cases:
            raise ValueError(f"{flavor.name} requires --case {target} instead of {case}")
        if target == case:
            selected.append(flavor)
    return selected


def plan(args) -> tuple[Settings, list[BenchmarkPoint]]:
    settings = settings_for(args)
    by_case = {case: flavors_for(args, settings, case) for case in settings.cases or (None,)}
    flavors = [flavor for group in by_case.values() for flavor in group]
    settings = replace(settings, cases=tuple(case for case in settings.cases if by_case[case]),
                       xdp_cores=parse_xdp_cores(args.xdp_cores, settings.threads, flavors))
    points = []
    for load in loads(args, settings):
        validate_rate(load)
        for flavor in by_case[load.case]:
            backend = BACKENDS[flavor.backend]
            if not backend.supports(flavor, load.workload):
                if args.flavor:
                    raise ValueError(f"{flavor.name} does not support {load.workload}")
                continue
            points.append(backend.plan(flavor, load, settings))
    return settings, points
