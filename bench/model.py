"""Immutable benchmark inputs. archive() preserves the flat v2 JSON format."""

from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Iterable, Literal, Mapping

from dpdk_handoff import COMPACT_BELOW
from host_probe import MANA_PROVIDER

Role = Literal["server", "client"]
Problem = tuple[str, str]
RXE_COUNTERS = ("rcvd_rnr_err", "completer_retry_err", "out_of_seq_request")
GRPC_BANDWIDTH_BYTES = 64 * 1024


def cpu_list(cpus: Iterable[int]) -> str:
    return ",".join(map(str, cpus))


@dataclass(frozen=True)
class Settings:
    profile: str
    runner: Literal["local", "ssh"]
    threads: int
    warmup: int
    duration: int
    repeats: int
    cases: tuple[str, ...] = ()
    payload: tuple[int, ...] = ()
    connections: tuple[int, ...] = ()
    in_flight: tuple[int, ...] = ()
    rates: tuple[int, ...] = ()
    xdp_cores: tuple[int, ...] = ()
    rust_log: str = "info"
    save_logs: bool = True
    split_networks: bool = False
    thread_counts: tuple[int, ...] = ()

    def archive(self) -> dict:
        data = dict(profile=self.profile, runner=self.runner, threads=self.threads,
                    warmup=self.warmup, duration=self.duration, repeats=self.repeats)
        if self.cases:
            data["cases"] = list(self.cases)
        else:
            data.update(payload=list(self.payload), connections=list(self.connections), in_flight=list(self.in_flight))
        if self.rates:
            data["rates"] = list(self.rates)
        if self.xdp_cores:
            data["xdp_cores"] = cpu_list(self.xdp_cores)
        if self.runner == "local" or self.profile == "single":
            data["rust_log"] = self.rust_log
        if self.profile == "single":
            data["save_logs"] = self.save_logs
        if self.split_networks:
            data["split_networks"] = True
        if self.thread_counts:
            data["thread_counts"] = list(self.thread_counts)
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
    case: str | None = None
    diagnostics: Literal["echo"] | None = None

    def __post_init__(self):
        if self.diagnostics == "echo" and self.workload != "echo":
            raise ValueError("--echo-diagnostics requires an echo-only workload")

    @property
    def client_timeout(self) -> int:
        return self.warmup + self.duration + 30 + self.connections

    def send_recv_pools(self, role: Role) -> tuple[int, int, int]:
        """Native and libfabric SEND/RECV: send slots, posted receives and bytes per slot."""
        recv = max(2 * self.in_flight, 8) + (3 if role == "client" else 2)
        size = min(self.payload, 65536) if self.workload == "echo" else 65536
        return self.in_flight + 1, recv, size


@dataclass(frozen=True)
class Flavor:
    name: str
    backend: str
    transport: str
    completion: str | None
    threading: str = "shared"
    idle_poll_threshold: int | None = None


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
    quinn_core: int | None = None

    def archive(self) -> dict:
        data = asdict(self)
        if self.vf is None:
            data["cores"] = cpu_list(self.cores)
        else:
            del data["cores"]
        return {k: v for k, v in data.items() if v is not None}


@dataclass(frozen=True)
class ManaFix:
    provider_sha256: str
    rsocket_sha256: str


@dataclass(frozen=True)
class MsQuicCpu:
    policy: str
    app_workers: int
    quic_workers: int
    server: tuple[int, ...] = ()
    client: tuple[int, ...] = ()

    def masks(self, role: Role) -> tuple[str, str]:
        cpus = self.server if role == "server" else self.client
        return cpu_list(cpus[:self.app_workers]), cpu_list(cpus[-self.quic_workers:])

    def archive(self) -> dict:
        data = dict(cpu_policy=self.policy, app_workers=self.app_workers, quic_workers=self.quic_workers)
        if self.server:
            for role in ("server", "client"):
                data[f"{role}_app_cpus"], data[f"{role}_quic_cpus"] = self.masks(role)
        return data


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
    mana: ManaFix | None = None
    ring_capacity: int = 0
    rrsocket_send_depth: int = 0
    rrsocket_recv_window: int = 0
    ring_recv_window: int = 0
    mana_counters: bool = False
    dpdk_compact: bool = False
    msquic_cpu: MsQuicCpu | None = None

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
        if self.load.case is None:
            del data["case"]
        if self.load.diagnostics is None:
            del data["diagnostics"]
        if self.ring_queue_depth:
            data.update(ring_max_msg=self.ring_max_msg, ring_queue_depth=self.ring_queue_depth)
        if self.ring_capacity:
            data["ring_capacity"] = self.ring_capacity
        if self.ring_recv_window:
            recv = self.ring_recv_window + 2
            data.update(ring_recv_window=self.ring_recv_window, ring_refresh_low=self.ring_recv_window // 4,
                        ring_recv_depth=recv)
            if f.backend == "libfabric":
                data.update(ring_protocol="LFR2", ring_send_depth=recv, ring_cq_entries=2 * recv)
            else:
                count = 1 if f.completion == "fd" else self.load.connections
                send = self.ring_queue_depth + 1
                data.update(ring_protocol="tag-8", ring_send_depth=send,
                            ring_send_cq_entries=send * count, ring_recv_cq_entries=recv * count)
        if f.transport == "rrsocket":
            data.update(rrsocket_send_depth=self.rrsocket_send_depth, rrsocket_recv_window=self.rrsocket_recv_window)
        if f.completion:
            data["poll_mode" if f.backend in ("dpdk", "xdp") else "completion_mode"] = f.completion
        if f.idle_poll_threshold is not None:
            data["idle_poll_threshold"] = f.idle_poll_threshold
        if f.backend == "xdp":
            data.update(xdp_mode="native", xdp_io="copy")
            if self.xdp_cores:
                data["xdp_cores"] = cpu_list(self.xdp_cores)
        if f.backend == "rdma":
            data["api_version"] = "v3"
        if f.backend == "libfabric":
            data["provider"] = "verbs"
            if f.transport == "send-recv":
                send, client_recv, size = self.load.send_recv_pools("client")
                _, server_recv, _ = self.load.send_recv_pools("server")
                data.update(send_slots=send, slot_bytes=size, client_recv_slots=client_recv,
                            server_recv_slots=server_recv, client_cq_entries=send + client_recv,
                            server_cq_entries=send + server_recv)
        if self.mana:
            data["mana_provider"] = MANA_PROVIDER
        if self.mana_counters:
            data["mana_counters"] = "port-1"
        if self.dpdk_compact:
            data["dpdk_compact"] = COMPACT_BELOW
        if self.msquic_cpu:
            data.update(self.msquic_cpu.archive())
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


@dataclass(frozen=True)
class EndpointSpec:
    binary: str
    arguments: tuple[str, ...]
    supervisor_args: tuple[str, ...] = ()


@dataclass(frozen=True)
class NicFacts:
    binding: Nic
    interface: str
    queues: int
    cpus: tuple[int, ...]
    version: str | None = None
    required_pages: int | None = None
    free_pages: int | None = None
    qualified_rss: bool = False


@dataclass(frozen=True)
class FabricInfo:
    tx: int
    rx: int
    threading: str
    max_msg_size: int
    order: frozenset[str]
    mr_mode: frozenset[str]
    caps: frozenset[str]
    cq_data_size: int
    max_order_waw_size: int
    protocol: str
    posted: bool


@dataclass(frozen=True)
class DeviceLimits:
    max_qp: int
    max_qp_wr: int
    max_cq: int
    max_cqe: int
    max_mr: int
    max_mr_size: int
    max_qp_rd_atom: int
    max_qp_init_rd_atom: int
    fabric: FabricInfo | None = None
    max_sge: int | None = None


@dataclass(frozen=True)
class HostFacts:
    """Only the facts used for admission. Keep the full discovery record for resume."""

    cores: int | None
    dpdk: NicFacts | None
    xdp: NicFacts | None
    device: str | None
    libfabric_device: str | None
    devices: Mapping[str, DeviceLimits]
    drivers: Mapping[str, str | None]
    memlock_bytes: int | None
    ibverbs_providers: str | None
    mana: ManaFix | None

    @classmethod
    def from_discovery(cls, raw: dict, dpdk: NicFacts | None, xdp: NicFacts | None) -> "HostFacts":
        limits = raw.get("limits", {})
        devices = {}
        for name, values in limits.get("devices", {}).items():
            fields = values.copy()
            info = fields.pop("fabric", None)
            if info:
                flags = {key: frozenset(info[key]) for key in ("order", "mr_mode", "caps")}
                fields["fabric"] = FabricInfo(**{**info, **flags})
            devices[name] = DeviceLimits(**fields)
        drivers = {name: device.get("driver") for name, device in raw.get("rdma", {}).items()}
        info = raw.get("mana", {})
        mana = None
        if info.get("file") == MANA_PROVIDER:
            mana = ManaFix(info["sha256"], info["rsocket_sha256"])
        return cls(cores=raw.get("cores"), dpdk=dpdk, xdp=xdp, device=limits.get("device"),
                   libfabric_device=raw.get("libfabric_device"), devices=MappingProxyType(devices),
                   drivers=MappingProxyType(drivers), memlock_bytes=limits.get("memlock_bytes"),
                   ibverbs_providers=raw.get("ibverbs_providers"), mana=mana)
