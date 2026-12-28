"""Native RDMA, rsocket and libfabric share verbs limits, but reserve different resources."""

from dataclasses import replace
import os
import shutil
import subprocess

from host_probe import MANA_VERSION
from model import (BenchmarkPoint, DeviceLimits, EndpointSpec, FabricInfo, Flavor,
                   HostFacts, Load, ManaFix, Problem, Role, Settings)
from .base import Backend, STREAM_MODES

FRAME = 65536


def registration_checks(host, role, caps, checks, registrations, largest, locked):
    checks.extend([("max_mr", registrations, caps.max_mr), ("max_mr_size", largest, caps.max_mr_size)])
    if host.memlock_bytes is None:
        raise ValueError(f"missing {role} memlock limit")
    if host.memlock_bytes >= 0:
        checks.append(("memlock bytes", locked, host.memlock_bytes))


class Verbs(Backend):
    uses_rdma = True
    credit_limits = (4096, 32)
    ring_capacity = 0
    read_window = 0

    def plan(self, flavor: Flavor, load: Load, settings: Settings) -> BenchmarkPoint:
        sizes = {"send-recv": (0, 0), "rsocket": (0, 0), "read-ring": (4096, 43), "credit-ring": self.credit_limits}
        size, queue = sizes[flavor.transport]
        return BenchmarkPoint(load, flavor, STREAM_MODES[load.workload], size, queue,
                              ring_capacity=self.ring_capacity if queue else 0,
                              ring_recv_window=self.read_window if flavor.transport == "read-ring" else 0)

    def device(self, point: BenchmarkPoint, host: HostFacts, role: Role, local: bool) -> str | None:
        return host.device

    def provider(self, point: BenchmarkPoint, host: HostFacts, role: Role) -> ManaFix | None:
        device = self.device(point, host, role, False)
        return host.mana if device and host.drivers.get(device) == "mana" else None

    def requirements(self, point, host, role, local, caps, checks):
        raise NotImplementedError

    def check(self, point: BenchmarkPoint, host: HostFacts, role: Role, local: bool) -> Problem | None:
        device = self.device(point, host, role, local)
        if not device or device not in host.devices:
            return "device", f"no active RDMA device for {device or 'the server route'}"
        caps = host.devices[device]
        count = point.load.connections
        # A local run shares the NIC, but each process has its own memlock limit.
        qps = count * (2 if local else 1)
        checks = [("max_qp", qps, caps.max_qp)]
        problem, regions = self.requirements(point, host, role, local, caps, checks)
        if problem:
            return problem
        if regions:
            registration_checks(host, role, caps, checks, len(regions) * qps, max(regions), sum(regions) * count)
        for resource, need, limit in checks:
            if need > limit:
                return "capacity", f"{device} {resource}: need {need}, limit {limit}"
        return None


class Rsocket(Verbs):
    family = "rdma"

    def requirements(self, point, host, role, local, caps, checks):
        if (host.device and host.drivers.get(host.device) == "mana"
                and host.ibverbs_providers == MANA_VERSION and not point.mana):
            return ("compatibility", "MANA rsocket inline and control writes (youyuanwu/rust-rdma-io#116); "
                    "run just deploy"), []
        return None, []

    def endpoint(self, point: BenchmarkPoint, role: Role, address: str, *,
                 local_device: str | None = None, cert_dir: str = "certs") -> EndpointSpec:
        spec = super().endpoint(point, role, address, cert_dir=cert_dir)
        if not point.mana:
            return spec
        return replace(spec, supervisor_args=(*spec.supervisor_args, "--mana-rsocket", point.mana.rsocket_sha256))


def read_limits(caps: DeviceLimits, checks, role: Role, transport: str):
    if role == "client" or transport == "read-ring":
        checks.append(("max_qp_init_rd_atom", 1, caps.max_qp_init_rd_atom))
    if role == "server" or transport == "read-ring":
        checks.append(("max_qp_rd_atom", 1, caps.max_qp_rd_atom))


class Rdma(Verbs):
    family = "rdma"
    ring_capacity = 128 * 1024
    read_window = 128

    def plan(self, flavor: Flavor, load: Load, settings: Settings) -> BenchmarkPoint:
        if flavor.transport == "rrsocket":
            return BenchmarkPoint(load, flavor, STREAM_MODES[load.workload], ring_capacity=self.ring_capacity,
                                  rrsocket_send_depth=384, rrsocket_recv_window=384)
        return super().plan(flavor, load, settings)

    def endpoint(self, point: BenchmarkPoint, role: Role, address: str, *,
                 local_device: str | None = None, cert_dir: str = "certs") -> EndpointSpec:
        spec = super().endpoint(point, role, address, cert_dir=cert_dir)
        if point.flavor.transport != "rrsocket":
            return spec
        return replace(spec, arguments=(*spec.arguments, "--rrsocket-send-depth", str(point.rrsocket_send_depth),
                                       "--rrsocket-recv-window", str(point.rrsocket_recv_window)))

    def supports(self, flavor: Flavor, workload: str) -> bool:
        return super().supports(flavor, workload) or (workload == "http1" and flavor.completion != "busy-poll")

    def requirements(self, point: BenchmarkPoint, host, role: Role, local: bool, caps: DeviceLimits, checks):
        # Count persistent registrations, not temporary tokens or provider overhead.
        load, transport = point.load, point.flavor.transport
        if transport == "send-recv":
            send, recv, size = load.send_recv_pools(role)
            depth, regions = max(send, recv), [send * size, recv * size]
        elif transport == "rrsocket":
            if caps.max_sge is None:
                return ("device", "missing max_sge for rrsocket wrapped WRITEs"), []
            checks.append(("max_sge", 2, caps.max_sge))
            # SGL and CTRL consume physical receives but not advertised DATA credits.
            controls = 4
            recv = point.rrsocket_recv_window + controls
            depth = max(point.rrsocket_send_depth, recv)
            # Send/receive storage, peer descriptor table, control pool and notifications.
            regions = [point.ring_capacity, point.ring_capacity, 2 * 16, controls * 16, recv]
        else:
            read_limits(caps, checks, role, transport)
            queue = point.ring_queue_depth
            if transport == "read-ring":
                depth = max(queue + 1, point.ring_recv_window + 2)
                # Both payload rings, control words, feedback, notifications and retained FIN/READY slot.
                regions = [point.ring_capacity, point.ring_capacity, 12, 8, point.ring_recv_window + 1, 32]
            else:
                depth, regions = max(16, 2 * queue + 3), [point.ring_capacity, queue * point.ring_max_msg]
        mode = point.flavor.completion
        shared = mode in ("shared-fd", "busy-poll")
        cq_limit = min(caps.max_cqe, 1024) if mode == "busy-poll" else caps.max_cqe
        pairs = (2 if local else 1) * (1 if shared else load.connections)
        checks.extend([("max_qp_wr", depth, caps.max_qp_wr), ("max_cq", 2 * pairs, caps.max_cq),
                       (f"{mode} CQ entries", depth * (load.connections if shared else 1), cq_limit)])
        return None, regions


def fabric_problem(transport: str, info: FabricInfo) -> str | None:
    if info.threading != "FI_THREAD_SAFE":
        return "shared scheduling requires FI_THREAD_SAFE"
    if info.max_msg_size < FRAME or "FI_ORDER_SAS" not in info.order:
        return "streams require ordered 64 KiB messages"
    if transport == "send-recv":
        return None
    required = {"FI_RMA", "FI_READ", "FI_WRITE", "FI_REMOTE_READ", "FI_REMOTE_WRITE"}
    if not required.issubset(info.caps) or info.cq_data_size < 4:
        return "rings require RMA and 32-bit CQ data"
    if not {"FI_ORDER_WAW", "FI_ORDER_WAS"}.issubset(info.order) or info.max_order_waw_size < FRAME:
        return "rings require ordered 64 KiB WRITEs"
    if transport == "read-ring":
        if info.protocol != "FI_PROTO_RDMA_CM_IB_RC" or not info.posted:
            return "read-ring requires RC with FI_RX_CQ_DATA"
        if "FI_MR_VIRT_ADDR" not in info.mr_mode or "FI_ORDER_SAW" not in info.order:
            return "read-ring requires virtual addresses and SEND-after-WRITE"
    return None


class Libfabric(Verbs):
    family = "libfabric"
    drains = True
    credit_limits = (65536, 8)
    read_window = 256

    def local_env(self, facts: dict) -> dict[str, str]:
        return {"FI_MR_CACHE_MONITOR": facts["mr_cache_monitor"]}

    def bind(self, point, host: HostFacts, role: Role, device) -> str | None:
        selected = device or host.libfabric_device or host.device
        if not selected and not host.devices:
            return None
        name = "vm1" if role == "server" else "vm2"
        if not isinstance(selected, str) or not selected.strip():
            raise ValueError(f"set --{role}-device or {name}'s libfabric_device; "
                             f"detected devices: {sorted(host.drivers)}")
        return selected

    def device(self, point: BenchmarkPoint, host: HostFacts, role: Role, local: bool) -> str | None:
        if local:
            return host.device
        binding = point.server if role == "server" else point.client
        return binding if isinstance(binding, str) else None

    def requirements(self, point: BenchmarkPoint, host: HostFacts, role: Role, local: bool,
                     caps: DeviceLimits, checks):
        device = self.device(point, host, role, local)
        if (device and host.drivers.get(device) == "mana" and host.ibverbs_providers == MANA_VERSION
                and point.flavor.completion == "fd" and not point.mana):
            return ("compatibility", "MANA idle CQ rearm (youyuanwu/rust-libfabric-io#3); run just deploy"), []
        info = caps.fabric
        if not info:
            return ("provider", "no verbs FI_EP_MSG provider"), []
        transport = point.flavor.transport
        problem = fabric_problem(transport, info)
        if problem:
            return ("provider", problem), []
        qps = point.load.connections * (2 if local else 1)
        if transport == "send-recv":
            send, recv, size = point.load.send_recv_pools(role)
            entries = send + recv
            checks.extend([("verbs transmit depth", send, info.tx), ("verbs receive depth", recv, info.rx),
                           ("max_qp_wr", max(send, recv), caps.max_qp_wr), ("max_cq", qps, caps.max_cq),
                           ("max_cqe", entries, caps.max_cqe)])
            if "FI_MR_LOCAL" in info.mr_mode:
                # One MR per slot. A local client and server share the device, not memlock.
                slots = entries
                if local:
                    other = "server" if role == "client" else "client"
                    slots += send + point.load.send_recv_pools(other)[1]
                registration_checks(host, role, caps, checks, slots * point.load.connections, size,
                                    entries * size * point.load.connections)
            return None, []
        if transport == "read-ring":
            read_limits(caps, checks, role, transport)
        queue = point.ring_queue_depth
        required = {"read-ring": point.ring_recv_window + 2, "credit-ring": 2 * queue + 3}[transport]
        depth = min(info.tx, info.rx, required if transport == "read-ring" else 128)
        entries = 2 * depth + (128 if not info.posted else 0)
        checks.extend([("verbs queue depth", required, depth), ("max_qp_wr", required, caps.max_qp_wr),
                       ("max_cq", qps, caps.max_cq), ("max_cqe", entries, caps.max_cqe)])
        regions = []
        if transport == "read-ring":
            regions = [FRAME, 12]
            if "FI_MR_LOCAL" in info.mr_mode:
                # One notification pool, a READ sample and one reusable WRITE slot.
                regions.extend([required - 1, 8, point.ring_max_msg])
        elif transport == "credit-ring":
            regions = [queue * FRAME + 1] + [FRAME] * queue
        return None, regions

    def endpoint(self, point: BenchmarkPoint, role: Role, address: str, *,
                 local_device: str | None = None, cert_dir: str = "certs") -> EndpointSpec:
        spec = super().endpoint(point, role, address, cert_dir=cert_dir)
        device = local_device or (point.server if role == "server" else point.client)
        if not isinstance(device, str) or not device:
            raise ValueError(f"missing {role} libfabric domain")
        return replace(spec, arguments=("--device", device, *spec.arguments),
                       supervisor_args=(*spec.supervisor_args, "--libfabric"))


def local_fabric_facts() -> dict:
    facts = {"mr_cache_monitor": os.getenv("FI_MR_CACHE_MONITOR", "disabled")}
    if shutil.which("fi_info"):
        facts["fi_info"] = subprocess.check_output(["fi_info", "--version"], text=True).strip()
    return facts
