"""Compare planned loads with the limits of the actual endpoint devices."""

import dpdk_probe
from model import BenchmarkPoint, Exclusion, cpu_list

FRAME = 65536


def native_requirements(point: BenchmarkPoint, client: bool):
    # Mirror the pinned v3 stream queue reservations. Count only persistent
    # data registrations, not alignment, temporary tokens or provider overhead.
    transport = point.flavor.transport
    if transport == "send-recv":
        depth = point.load.in_flight
        send = depth + 1
        recv = max(2 * depth, 8) + (3 if client else 2)
        size = min(point.load.payload, FRAME) if point.load.workload == "echo" else FRAME
        return max(send, recv), [send * size, recv * size]
    queue = point.ring_queue_depth
    if transport == "read-ring":
        return queue + 2, [FRAME, FRAME]
    return max(16, 2 * queue + 3), [FRAME, queue * point.ring_max_msg]


def fabric_problem(point: BenchmarkPoint, info):
    if not info:
        return "no verbs FI_EP_MSG provider"
    if info["threading"] != "FI_THREAD_SAFE":
        return "shared scheduling requires FI_THREAD_SAFE"
    if info["max_msg_size"] < FRAME or "FI_ORDER_SAS" not in info["order"]:
        return "streams require ordered 64 KiB messages"
    if point.flavor.transport == "send-recv":
        return None
    required = {"FI_RMA", "FI_READ", "FI_WRITE", "FI_REMOTE_READ", "FI_REMOTE_WRITE"}
    if not required.issubset(info["caps"]) or info["cq_data_size"] < 4:
        return "rings require RMA and 32-bit CQ data"
    if not {"FI_ORDER_WAW", "FI_ORDER_WAS"}.issubset(info["order"]) or info["max_order_waw_size"] < FRAME:
        return "rings require ordered 64 KiB WRITEs"
    if point.flavor.transport == "read-ring":
        if info["protocol"] != "FI_PROTO_RDMA_CM_IB_RC" or not info["posted"]:
            return "read-ring requires RC with FI_RX_CQ_DATA"
        if "FI_MR_VIRT_ADDR" not in info["mr_mode"] or "FI_ORDER_SAW" not in info["order"]:
            return "read-ring requires virtual addresses and SEND-after-WRITE"
    return None


def endpoint_problem(point: BenchmarkPoint, host, client: bool, local: bool):
    if point.flavor.backend == "xdp":
        device = host["xdp"]
        if device["pmd"] != "mana":
            return "compatibility", "Native XDP currently requires a dedicated MANA VF"
        workers = point.load.threads
        if workers > 1:
            if workers > device["queues"]:
                return "capacity", f"XDP VF channels: need {workers}, limit {device['queues']}"
            if workers > host["cores"]:
                return "capacity", f"XDP physical cores: need {workers}, limit {host['cores']}"
            if not dpdk_probe.qualified_xdp_rss(device["vf"], device["rss"], device["queues"]):
                return "compatibility", "Multi-queue XDP requires round-robin MANA Toeplitz RSS"
        if point.xdp_cores and not set(point.xdp_cores).issubset(device["cpus"]):
            return "capacity", f"XDP CPUs {cpu_list(point.xdp_cores)} unavailable; allowed: {device['cpus']}"
        # RSS can still overload an individual worker below the aggregate ceiling.
        if not client and point.load.connections > workers * (128 - 8):
            return "capacity", "XDP supports 120 connections per queue (128 sockets minus 8 listeners)"
        return None
    if point.flavor.backend == "dpdk":
        device = host["dpdk"]
        if client and point.load.threads > 1 and device["pmd"] != "mana":
            return "compatibility", "Multi-queue DPDK clients require NetVSC/MANA reply steering"
        if device["pmd"] == "mana":
            if point.load.threads > 1 and device["version"] != "25.11.3":
                return "compatibility", "MANA multi-queue RSS requires DPDK 25.11.3. Use --threads 1"
        for resource, need, limit in (("queues", point.load.threads, device["queues"]),
                                      ("cores", point.load.threads, len(device["cpus"])),
                                      ("free 2 MiB hugepages", device["required_pages"], device["free_pages"])):
            if need > limit:
                return "capacity", f"{device['interface']} {resource}: need {need}, limit {limit}"
        return None
    limits = host["limits"]
    device = limits["device"]
    backend = point.flavor.backend
    if backend == "libfabric" and not local:
        device = point.client if client else point.server
    caps = limits["devices"].get(device)
    if not caps:
        return "device", f"no active RDMA device for {device or 'the server route'}"

    mana = host.get("rdma", {}).get(device, {}).get("driver") == "mana"
    if mana and host.get("ibverbs_providers") == "61.0-2ubuntu3":
        if (backend == "libfabric" and point.flavor.completion == "fd"
                and host.get("mana", {}).get("file") != "libmana-2e9811b6-rdmav59.so"):
            return "compatibility", "MANA idle CQ rearm (youyuanwu/rust-libfabric-io#3); see --mana-rearm-fix"

    count = point.load.connections
    # A local run shares the NIC, but each process has its own memlock limit.
    qps = count * (2 if local else 1)
    checks = [("max_qp", qps, caps["max_qp"])]
    transport = point.flavor.transport
    if transport == "read-ring" or (backend == "rdma" and transport == "credit-ring"):
        if client or transport == "read-ring":
            checks.append(("max_qp_init_rd_atom", 1, caps["max_qp_init_rd_atom"]))
        if not client or transport == "read-ring":
            checks.append(("max_qp_rd_atom", 1, caps["max_qp_rd_atom"]))

    regions = []
    if backend == "rdma":
        depth, regions = native_requirements(point, client)
        mode = point.flavor.completion
        shared = mode in ("shared-fd", "busy-poll")
        cq_limit = min(caps["max_cqe"], 1024) if mode == "busy-poll" else caps["max_cqe"]
        pairs = (2 if local else 1) if shared else qps
        checks.extend([("max_qp_wr", depth, caps["max_qp_wr"]),
                       ("max_cq", 2 * pairs, caps["max_cq"]),
                       (f"{mode} CQ entries", depth * (count if shared else 1), cq_limit)])
    elif backend == "libfabric":
        info = caps.get("fabric")
        problem = fabric_problem(point, info)
        if problem:
            return "provider", problem
        depth = min(info["tx"], info["rx"], 128)
        queue = point.ring_queue_depth
        required = {"read-ring": queue + 2, "credit-ring": 2 * queue + 3, "send-recv": 1}[transport]
        entries = 2 * depth + (128 if transport != "send-recv" and not info["posted"] else 0)
        checks.extend([("verbs queue depth", required, depth), ("max_qp_wr", required, caps["max_qp_wr"]),
                       ("max_cq", qps, caps["max_cq"]), ("max_cqe", entries, caps["max_cqe"])])
        if transport == "read-ring":
            regions = [FRAME, 8]
            if "FI_MR_LOCAL" in info["mr_mode"]:
                # DEPTH - 1 one-byte notifications, a READ sample and at least
                # one reusable WRITE slot. Additional WRITEs are allocated lazily.
                regions.extend([1] * (required - 1) + [4, point.ring_max_msg])
        elif transport == "credit-ring":
            regions = [queue * FRAME + 1] + [FRAME] * queue
        elif "FI_MR_LOCAL" in info["mr_mode"]:
            regions = [FRAME] * (2 * min(depth, 8))

    if regions:
        checks.extend([("max_mr", len(regions) * qps, caps["max_mr"]),
                       ("max_mr_size", max(regions), caps["max_mr_size"])])
        if limits["memlock_bytes"] >= 0:
            checks.append(("memlock bytes", sum(regions) * count, limits["memlock_bytes"]))
    for resource, need, limit in checks:
        if need > limit:
            return "capacity", f"{device} {resource}: need {need}, limit {limit}"
    return None


def partition(points, hosts, local):
    allowed, excluded = [], []
    for point in points:
        if point.flavor.backend == "tcp":
            allowed.append(point)
            continue
        for name, role in (("vm1", "server"), ("vm2", "client")):
            problem = endpoint_problem(point, hosts if local else hosts[name], role == "client", local)
            if problem:
                kind, reason = problem
                excluded.append(Exclusion(point, role, kind, reason))
                break
        else:
            allowed.append(point)
    return allowed, excluded
