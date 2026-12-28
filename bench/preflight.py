"""Bind both endpoints to a discovery snapshot before checking capacity."""

from dataclasses import replace

from backends import adapter
from backends.nic import nic_facts
from model import BenchmarkPoint, Exclusion, HostFacts


def facts(raw: dict) -> HostFacts:
    try:
        return HostFacts.from_discovery(raw,
                                        nic_facts(raw["dpdk"], xdp=False) if "dpdk" in raw else None,
                                        nic_facts(raw["xdp"], xdp=True) if "xdp" in raw else None)
    except (KeyError, TypeError) as exc:
        raise ValueError(f"invalid host discovery record: {exc}") from exc


def partition(points: list[BenchmarkPoint], hosts: dict, local: bool, server_device: str | None = None,
              client_device: str | None = None) -> tuple[list[BenchmarkPoint], list[Exclusion]]:
    server = facts(hosts if local else hosts["vm1"])
    client = server if local else facts(hosts["vm2"])
    allowed, excluded = [], []
    for point in points:
        backend = adapter(point)
        if not local:
            point = replace(point, server=backend.bind(point, server, "server", server_device),
                            client=backend.bind(point, client, "client", client_device))
            if point.mana_counters:
                point = replace(point, server=point.server or server.device, client=point.client or client.device)
                for role, host, device in (("server", server, point.server), ("client", client, point.client)):
                    if not isinstance(device, str) or host.drivers.get(device) != "mana":
                        raise ValueError(f"--mana-counters requires a MANA device on the {role}, got {device}")
            provider = backend.provider(point, server, "server")
            if provider != backend.provider(point, client, "client"):
                raise ValueError(f"{point.flavor.name}: RDMA libraries differ between hosts; run just deploy")
            point = replace(point, mana=provider)
        for role, host in (("server", server), ("client", client)):
            if point.load.case == "peak-throughput" and host.cores is not None and point.load.threads > host.cores:
                problem = "capacity", f"physical cores: need {point.load.threads}, limit {host.cores}"
            else:
                problem = backend.check(point, host, role, local)
            if problem:
                excluded.append(Exclusion(point, role, *problem))
                break
        else:
            allowed.append(point)
    return allowed, excluded
