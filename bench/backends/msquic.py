"""Resolve MsQuic application and native worker masks before starting either endpoint."""

from dataclasses import replace

from grid import worker_counts
from host_probe import cpu_quota
from model import MsQuicCpu


def configure(args):
    if args.threads is None and args.cpu_budget is None and args.command in ("run", "sweep"):
        if args.app_workers and args.quic_workers:
            args.cpu_budget = args.app_workers + args.quic_workers
        elif args.flavor == ["h3-msquic"]:
            args.cpu_budget = "auto"
    if not any((args.cpu_budget, args.cpu_policy, args.app_workers, args.quic_workers)):
        return
    if "h3-msquic" not in (args.flavor or ()):
        raise ValueError("QUIC CPU options require --flavor h3-msquic")
    if args.cpu_budget and any(name != "tcp" and not name.startswith("h3-") for name in args.flavor):
        raise ValueError("--cpu-budget supports only HTTP/3 and TCP comparisons")
    if args.cpu_budget == "auto" and "h3-quinn-dpdk" in args.flavor:
        raise ValueError("h3-quinn-dpdk requires a fixed two-core budget")
    if bool(args.app_workers) != bool(args.quic_workers):
        raise ValueError("set --app-workers and --quic-workers together")
    if args.app_workers and args.cpu_policy == "shared":
        raise ValueError("explicit worker counts require dedicated CPUs")
    if args.cpu_budget is not None:
        # Auto is a single budget, resolved after discovery, not a peak search axis.
        count = 1 if args.cpu_budget == "auto" else args.cpu_budget
        args.threads = (count,) if args.command == "peak" else count
    if args.cpu_budget != "auto":
        for budget in worker_counts(args):
            allocation(budget, 1, args.cpu_policy or "auto", args.app_workers, args.quic_workers)


def allocation(budget, connections, policy, app, quic):
    if app is not None:
        if app + quic != budget:
            raise ValueError("--app-workers and --quic-workers must sum to the per-endpoint CPU budget")
        return MsQuicCpu("dedicated", app, quic)
    if policy == "shared" or (policy == "auto" and budget == 1):
        return MsQuicCpu("shared", budget, budget)
    if budget < 2:
        raise ValueError("dedicated MsQuic execution requires at least two CPUs per endpoint")
    native = budget // 2
    if policy == "auto":
        native = min(native, connections)
    return MsQuicCpu("dedicated", budget - native, native)


def resolve(args, points, hosts=None):
    if not any(p.flavor.name == "h3-msquic" for p in points):
        return points
    auto = args.cpu_budget == "auto"
    if hosts is not None:
        if args.local:
            server, client = hosts.get("server_cpus", []), hosts.get("client_cpus", [])
            if not auto:
                quota = cpu_quota()
                if quota is not None and 2 * max(p.load.threads for p in points) > quota:
                    raise ValueError(f"MsQuic endpoint pair exceeds local quota of {quota} CPUs")
        else:
            server, client = (hosts[vm].get("msquic_cpus", []) for vm in ("vm1", "vm2"))
        available = min(len(server), len(client))
        if not available:
            raise ValueError("no physical CPUs available for MsQuic")
        if any(len(set(ids)) != len(ids) for ids in (server, client)) or (args.local and set(server) & set(client)):
            raise ValueError("expected distinct physical CPU IDs for MsQuic")
    elif auto:
        return points

    resolved = []
    for point in points:
        if auto:
            point = replace(point, load=replace(point.load, threads=available))
        if point.flavor.name == "h3-msquic":
            budget = point.load.threads
            cpu = allocation(budget, point.load.connections, args.cpu_policy or "auto",
                             args.app_workers, args.quic_workers)
            if hosts is not None:
                if budget > available:
                    raise ValueError(f"MsQuic needs {budget} physical CPUs per endpoint, only {available} available")
                cpu = replace(cpu, server=tuple(server[-budget:]), client=tuple(client[-budget:]))
            point = replace(point, msquic_cpu=cpu)
        resolved.append(point)
    return resolved
