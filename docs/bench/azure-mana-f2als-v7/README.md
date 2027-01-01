# Azure MANA on Standard_F2als_v7

- [HTTP/3 on a same-zone PPG pair](current/http3.md): QUIC providers, adaptive DPDK Quinn and HTTP/2 TCP.
- [Current campaigns](current/README.md): echo and TLS gRPC measurements.
- [Investigations](investigations/README.md): transport experiments, failures
  and recovery procedures.
- [December 24-29, 2026 archive](archive/2026-12-29/README.md): results,
  exact host settings, endpoint revisions and binary hashes.

## Test environment

The UK South setup uses two VMs, one server and one client. Each has two
physical AMD EPYC 9V45 cores, no SMT, one NUMA node and 3,905 MiB of guest
RAM. The December collection ran Ubuntu 26.04.1 LTS on `7.0.0-1024-azure`.
Recheck both hosts before a new collection rather than assuming the same
kernel, drivers or limits.

| Traffic | Network |
|---|---|
| SSH and RDMA (native, libfabric and both rsocket implementations) | Primary NIC; MANA RoCEv2 port `roceP30832p0s0/1` for RDMA |
| Kernel TCP and DPDK | Dedicated secondary NIC `eth1` with accelerated VF `ens1d1` |

Both NICs share a MANA PCI function. Comparisons measure different network
paths as well as different APIs. Never hand the management NIC to DPDK.

## RDMA limits and providers

Both VMs reported the following limits on the selected RoCE device during
the [depth-32 study](archive/2026-12-29/matched-depth32.md#reproduction).
These are device limits, not the queue sizes requested by each flavor.

| Resource | Limit |
|---|---:|
| Queue pairs | 256 |
| Work requests per queue pair | 2,048 |
| Completion queues | 1,024 |
| Entries per completion queue | 2,048 |
| Memory regions | 8,192 |
| Scatter/gather entries | 15 |

The December hosts used rdma-core `61.0-2ubuntu3` and libfabric 2.1.0.
All verbs paths used the [MANA CQ rearm backport](../../deployment.md#azure-mana-smoke-checks)
(`2e9811b6`). Only reference `rsocket` used the
[patched librdmacm](../../../infra/mana_rsocket.patch), not Rust `rrsocket`.
Record provider hashes and queue settings for each campaign. For connection
setup failures, see the [CM port reuse investigation](investigations/setup-retries.md).

## DPDK prerequisites

Follow [Azure DPDK host preparation](../../deployment.md#azure-dpdk-host-preparation)
and verify both data routes, VFs and queue counts. The two-worker setup
uses DPDK 25.11.3 and two queues per host. Check for at least 128 free
2 MiB hugepages per VM with the default configuration, especially after
a reboot.

NetVSC also needs contiguous 4 MiB kernel allocations **outside** the
hugepage pool. The [optional compaction check](../../dpdk.md#conditional-memory-compaction)
counts blocks that may be reserved for CMA. The
[DPDK follow-up](archive/2026-12-29/matched-depth32.md#dpdk-follow-up)
checked for at least four ordinary candidates per host before each
handoff. This is a precaution, not a guarantee. Verify NIC restoration
after every run.

## AF_XDP kernel warning

Keep XDP out of comparisons until both hosts have the MANA page-pool
fix and repeat runs produce clean kernel logs. Zero socket drops did not
rule out kernel warnings in the [original measurements](archive/2026-12-29/README.md#af_xdp-kernel-warning).
See [net-bench #15](https://github.com/youyuanwu/net-bench/issues/15).
