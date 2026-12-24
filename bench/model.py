"""Immutable benchmark inputs. archive() preserves the flat v2 JSON format."""

from dataclasses import asdict, dataclass
from typing import Literal

Role = Literal["server", "client"]


def cpu_list(cpus: tuple[int, ...]) -> str:
    return ",".join(map(str, cpus))


@dataclass(frozen=True)
class Settings:
    profile: str
    runner: str
    threads: int
    payload: tuple[int, ...]
    connections: tuple[int, ...]
    in_flight: tuple[int, ...]
    warmup: int
    duration: int
    repeats: int
    rates: tuple[int, ...] = ()
    xdp_cores: tuple[int, ...] = ()
    rust_log: str | None = None
    save_logs: bool = True
    mana_rearm_fix: bool = False
    split_networks: bool = False

    def archive(self) -> dict:
        data = dict(profile=self.profile, runner=self.runner, threads=self.threads,
                    payload=list(self.payload), connections=list(self.connections),
                    in_flight=list(self.in_flight), warmup=self.warmup, duration=self.duration,
                    repeats=self.repeats)
        if self.rates:
            data["rates"] = list(self.rates)
        if self.xdp_cores:
            data["xdp_cores"] = cpu_list(self.xdp_cores)
        if self.rust_log is not None:
            data["rust_log"] = self.rust_log
        if self.profile == "single":
            data["save_logs"] = self.save_logs
        if self.mana_rearm_fix:
            data["mana_rearm_fix"] = True
        if self.split_networks:
            data["split_networks"] = True
        return data


@dataclass(frozen=True)
class Load:
    workload: str
    threads: int
    payload: int
    connections: int
    in_flight: int
    warmup: int
    duration: int
    target_rps: int | None

    @property
    def client_timeout(self) -> int:
        return self.warmup + self.duration + 30 + self.connections


@dataclass(frozen=True)
class Flavor:
    name: str
    backend: str
    transport: str
    completion: str | None
    threading: str = "shared"

    def supports(self, workload: str) -> bool:
        return workload == "echo" or (
            self.backend in ("tcp", "rdma") and self.completion != "busy-poll"
        )


@dataclass(frozen=True)
class Nic:
    ip: str
    peer: str
    management_ip: str
    gateway: str
    pci: str
    mac: str
    pmd: str
    cores: tuple[int, ...] = ()
    vf: str | None = None
    rss: str | None = None

    def archive(self) -> dict:
        data = asdict(self)
        if self.vf is None:
            data["cores"] = cpu_list(self.cores)
        else:
            del data["cores"]
        return {k: v for k, v in data.items() if v is not None}


@dataclass(frozen=True)
class BenchmarkPoint:
    load: Load
    flavor: Flavor
    mode: str
    ring_max_msg: int = 0
    ring_queue_depth: int = 0
    xdp_cores: tuple[int, ...] = ()
    server: Nic | str | None = None
    client: Nic | str | None = None

    def nic(self, role: Role) -> Nic:
        binding = self.server if role == "server" else self.client
        if not isinstance(binding, Nic):
            raise ValueError(f"{self.flavor.name}: missing {role} NIC")
        return binding

    def archive(self) -> dict:
        f = self.flavor
        data = dict(flavor=f.name, backend=f.backend, transport=f.transport, threading=f.threading,
                    mode=self.mode, **asdict(self.load))
        if self.load.target_rps is None:
            del data["target_rps"]
        if self.ring_queue_depth:
            data.update(ring_max_msg=self.ring_max_msg, ring_queue_depth=self.ring_queue_depth)
        if f.completion:
            data["poll_mode" if f.transport == "tcp" else "completion_mode"] = f.completion
        if f.backend == "xdp":
            data.update(xdp_mode="native", xdp_io="copy")
            if self.xdp_cores:
                data["xdp_cores"] = cpu_list(self.xdp_cores)
        if f.backend == "rdma":
            data["api_version"] = "v3"
        if f.backend == "libfabric":
            data["provider"] = "verbs"
        for role, binding in (("server", self.server), ("client", self.client)):
            if isinstance(binding, Nic):
                prefix = ("" if role == "server" else "client_") + f.backend + "_"
                data.update({prefix + key: value for key, value in binding.archive().items()})
            elif binding is not None:
                data[f"{role}_device"] = binding
        return data


@dataclass(frozen=True)
class Exclusion:
    point: BenchmarkPoint
    role: Role
    kind: str
    reason: str

    def archive(self) -> dict:
        return dict(point=self.point.archive(), role=self.role, kind=self.kind, reason=self.reason)
