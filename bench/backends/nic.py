"""Dedicated-NIC endpoints. The installed supervisor owns any privileged handoff."""

from dataclasses import replace
import json

import nic_probe
from model import (BenchmarkPoint, EndpointSpec, Flavor, HostFacts, Load, Nic, NicFacts,
                   Problem, Role, Settings, cpu_list)
from .base import Backend, client_args, load_args, server_address, tls_args


def parse_xdp_cores(value: str | None, threads: int, flavors: list[Flavor]) -> tuple[int, ...]:
    if value is None:
        return ()
    if not any(f.backend == "xdp" for f in flavors):
        raise ValueError("--xdp-cores requires an XDP flavor")
    values = [cpu.strip() for cpu in value.split(",")]
    if (len(values) != threads or not all(cpu.isdecimal() for cpu in values)
            or len(set(map(int, values))) != threads):
        raise ValueError("--xdp-cores requires one distinct nonnegative CPU ID per thread")
    return tuple(map(int, values))


def nic_facts(raw: dict, xdp: bool) -> NicFacts:
    vf = raw["vf"] if xdp else None
    rss = raw.get("rss")
    binding = Nic(ip=raw["ip"], peer=raw["peer"], management_ip=raw["management_ip"],
                  gateway=raw["gateway"], pci=raw["pci"], mac=raw["mac"], pmd=raw["pmd"], vf=vf,
                  rss=json.dumps(rss, sort_keys=True, separators=(",", ":")) if xdp else None)
    return NicFacts(binding=binding, interface=raw["interface"], queues=raw["queues"], cpus=tuple(raw["cpus"]),
                    version=raw.get("version"), required_pages=raw.get("required_pages"),
                    free_pages=raw.get("free_pages"),
                    qualified_rss=xdp and nic_probe.qualified_xdp_rss(vf, rss, raw["queues"]))


class NicBackend(Backend):
    privileged = True

    def plan(self, flavor: Flavor, load: Load, settings: Settings) -> BenchmarkPoint:
        if settings.runner == "local":
            raise ValueError(f"{flavor.name} requires two hosts with dedicated data NICs")
        return super().plan(flavor, load, settings)

    def device_args(self, point: BenchmarkPoint, device: Nic, bind: str) -> tuple[list[str], list[str]]:
        raise NotImplementedError

    def endpoint(self, point: BenchmarkPoint, role: Role, address: str, *,
                 local_device: str | None = None, cert_dir: str = "/usr/local/libexec/net-bench") -> EndpointSpec:
        server, device = point.nic("server"), point.nic(role)
        if address != server_address(server.ip):
            raise ValueError(f"{self.family.upper()} server address changed after data NIC discovery")
        if role == "client" and (device.peer != server.ip or server.peer != device.ip):
            raise ValueError(f"{self.family.upper()} client and server data routes disagree")
        handoff, args = self.device_args(point, device, address if role == "server" else device.ip)
        if point.mode == "h3":
            if device.quinn_core is None or len(device.cores) != 1 or device.quinn_core in device.cores:
                raise ValueError("DPDK Quinn requires separate polling and application CPUs")
            args.extend(["--quinn-core", str(device.quinn_core), *tls_args(role, cert_dir)])
            if role == "server":
                args.extend(["--in-flight", str(point.load.in_flight)])
        elif point.load.workload == "grpc":
            args.extend(["--mode", point.mode, *tls_args(role, cert_dir)])
        if point.flavor.idle_poll_threshold is not None:
            args.extend(["--idle-poll-threshold", str(point.flavor.idle_poll_threshold)])
        if role == "client":
            args.extend(["--connect", address, *load_args(point.load), *client_args(point.load)])
        return EndpointSpec(f"{self.family}-bench-{role}", tuple(args), ("--" + self.family, *handoff))


class Dpdk(NicBackend):
    family = "dpdk"

    def supports(self, flavor: Flavor, workload: str) -> bool:
        if flavor.transport == "quinn":
            return workload == "grpc"
        return super().supports(flavor, workload)

    def plan(self, flavor: Flavor, load: Load, settings: Settings) -> BenchmarkPoint:
        point = super().plan(flavor, load, settings)
        if flavor.transport == "quinn":
            if load.threads != 2:
                raise ValueError("h3-quinn-dpdk requires --threads 2 (one DPDK core and one Quinn core)")
            return replace(point, mode="h3")
        if load.threads.bit_count() != 1:
            raise ValueError("dpdk requires --threads to be a power of two")
        return point

    def bind(self, point, host: HostFacts, role, device) -> Nic:
        if not host.dpdk:
            raise ValueError(f"missing {role} DPDK facts")
        if point.dpdk_compact and host.dpdk.binding.pmd != "mana":
            raise ValueError(f"--dpdk-compact requires a MANA device on the {role}")
        cpus = host.dpdk.cpus
        if point.mode == "h3":
            return replace(host.dpdk.binding, cores=cpus[:1], quinn_core=cpus[1] if len(cpus) >= 2 else None)
        return replace(host.dpdk.binding, cores=cpus[:point.load.threads])

    def check(self, point: BenchmarkPoint, host: HostFacts, role: Role, local: bool) -> Problem | None:
        nic = host.dpdk
        if not nic or nic.required_pages is None or nic.free_pages is None:
            raise ValueError(f"missing {role} DPDK hugepage information")
        queues = 1 if point.mode == "h3" else point.load.threads
        if role == "client" and queues > 1 and nic.binding.pmd != "mana":
            return "compatibility", "Multi-queue DPDK clients require NetVSC/MANA reply steering"
        if nic.binding.pmd == "mana" and nic.version != "25.11.3":
            if point.flavor.completion == "adaptive":
                return "compatibility", "MANA adaptive RX interrupts require DPDK 25.11.3"
            if queues > 1:
                return "compatibility", "MANA multi-queue RSS requires DPDK 25.11.3. Use --threads 1"
        for resource, need, limit in (("queues", queues, nic.queues), ("cores", point.load.threads, len(set(nic.cpus))),
                                      ("free 2 MiB hugepages", nic.required_pages, nic.free_pages)):
            if need > limit:
                return "capacity", f"{nic.interface} {resource}: need {need}, limit {limit}"
        return None

    def device_args(self, point, device: Nic, bind: str) -> tuple[list[str], list[str]]:
        handoff = ["--mana-handoff", device.management_ip, device.peer] if device.pmd == "mana" else []
        if point.dpdk_compact:
            handoff.append("--dpdk-compact")
        args = ["--bind", bind, "--pci", device.pci, "--mac", device.mac,
                "--gateway", device.gateway, "--cores", cpu_list(device.cores)]
        return handoff, args


class Xdp(NicBackend):
    family = "xdp"

    def plan(self, flavor: Flavor, load: Load, settings: Settings) -> BenchmarkPoint:
        return replace(super().plan(flavor, load, settings), xdp_cores=settings.xdp_cores)

    def bind(self, point, host: HostFacts, role, device) -> Nic:
        if not host.xdp:
            raise ValueError(f"missing {role} XDP facts")
        nic = host.xdp.binding
        return nic if point.load.threads > 1 else replace(nic, rss=None)

    def check(self, point: BenchmarkPoint, host: HostFacts, role: Role, local: bool) -> Problem | None:
        nic = host.xdp
        if not nic:
            raise ValueError(f"missing {role} XDP facts")
        if nic.binding.pmd != "mana":
            return "compatibility", "Native XDP currently requires a dedicated MANA VF"
        workers = point.load.threads
        if workers > 1:
            if workers > nic.queues:
                return "capacity", f"XDP VF channels: need {workers}, limit {nic.queues}"
            if host.cores is None:
                raise ValueError(f"missing {role} physical core count")
            if workers > host.cores:
                return "capacity", f"XDP physical cores: need {workers}, limit {host.cores}"
            if not nic.qualified_rss:
                return "compatibility", "Multi-queue XDP requires round-robin MANA Toeplitz RSS"
        if not set(point.xdp_cores).issubset(nic.cpus):
            return "capacity", f"XDP CPUs {cpu_list(point.xdp_cores)} unavailable; allowed: {list(nic.cpus)}"
        # RSS can still overload an individual worker below the aggregate ceiling.
        if role == "server" and point.load.connections > workers * (128 - 8):
            return "capacity", "XDP supports 120 connections per queue (128 sockets minus 8 listeners)"
        return None

    def device_args(self, point: BenchmarkPoint, device: Nic, bind: str) -> tuple[list[str], list[str]]:
        if not device.vf:
            raise ValueError("missing XDP interface")
        args = ["--queues", str(point.load.threads)]
        if point.flavor.completion in ("interrupt", "adaptive"):
            args.extend(["--poll-mode", point.flavor.completion])
        if point.xdp_cores:
            args.extend(["--cores", cpu_list(point.xdp_cores)])
        if point.load.threads > 1:
            if not device.rss:
                raise ValueError("missing multi-queue XDP RSS readback")
            args.extend(["--mana-rss", device.rss])
        args.extend(["--interface", device.vf, "--bind", bind])
        return [device.management_ip, device.peer, device.mac, device.pci], args
