# DPDK driver limitations and debugging

See the deployment guide for [Azure host preparation](deployment.md#azure-dpdk-host-preparation)
and [deployment and collection](deployment.md#dpdk-tcp-echo).
`dpdk` and `dpdk-adaptive` run remote TCP echo or TLS gRPC with a DPDK client and server.
[`h3-quinn-dpdk`](transports.md#http3-over-quic) uses the same DPDK pair for
gRPC over HTTP/3. Its two-core budget covers one adaptively polled queue and one
Quinn/Tokio thread. Like `dpdk-adaptive`, it arms RX interrupts after eight
consecutive idle turns. It does not use the TCP multi-queue steering described below.

## DPDK client

`dpdk` uses one busy-polling queue per endpoint by default. With
multiple workers, the client requires NetVSC/MANA reply steering.
The [active-open RSS policy](../dpdk-net/docs/Design/TcpActiveOpen.md)
selects a source port whose reverse TCP tuple maps to the worker that owns
the socket. The [benchmark client](../crates/dpdk-bench/src/client.rs) supplies
`RssProfile::new(c"net_netvsc").with_validator(...)`. At startup and before
each connect it requires matching NetVSC and MANA VF MACs and RX queue counts,
the standard 40-byte Microsoft key, and only the nonfragmented IPv4 TCP hash
flag on both ports. NetVSC must report a 128-entry round-robin table:
entry `i` maps to queue `i % N` for `N` configured workers.
Changed or unreadable configuration stops new connections rather than
falling back. Multi-queue mlx5 clients are not qualified.

MANA has no RETA query. Its ordered receive work queues must match NetVSC
steering; readback cannot prove this or protect against live VF changes.
On Azure F2als_v7 with DPDK 25.11.3 and Linux 7.0.0-1024-azure, an independent
Toeplitz calculation matched all 1,751 client ingress packets from a Linux
TCP peer (17 connections, split 9/8), including SYN-ACKs and FINs. Against
a DPDK peer, all 1,648 client ingress packets matched (16 connections, 8/8).
Both used the private on-link data subnet and busy polling.

For placement diagnostics, use `just bench run --flavor dpdk --threads 2
--connections 16 --rate 800 --rust-log info,dpdk_net::device::dpdk_device=trace
--save-logs`. Check `TCP wire ingress` entries in `client.log` against the
reverse tuple, including SYN-ACKs and FINs. Per-packet tracing affects
throughput; do not use these runs for performance comparisons.

## Azure MANA

Use a power-of-two `--threads` count for both DPDK TCP flavors.
[Preflight](../bench/preflight.py) checks available cores, RX/TX queues and
hugepages on each DPDK endpoint. It does not reduce the requested worker count.
**Counts above two are unverified on hardware.** Check both TCP reply
placement and ARP ingress before relying on results from a larger configuration.

The [default reservation](deployment.md#azure-dpdk-host-preparation) is
256 MiB per VM. On the F2als_v7 pair with DPDK 25.11.3, sampling free
2 MiB hugepages every 20 ms showed peak use of 24 MiB with one queue and
44 MiB with two on each host (64-byte echo, 16 connections, depth 4).
These are observed values, not limits. Leave ordinary memory available:
the [NetVSC channel rings](bench/azure-mana-f2als-v7/archive/2026-12-29/peak-throughput.md#nic-failures-and-recovery)
need contiguous kernel allocations outside the hugepage pool.
On Linux 7.0 each additional UIO subchannel needs a single 4 MiB block.
If NetVSC reports `open subchannel failed: -2`, check the kernel log for
`vmbus_open subchannel failed: -12` and an order-10 allocation failure.
Neither `MemAvailable` nor a count of free hugepages rules this out. See
the [allocator dump and preflight limitations](bench/azure-mana-f2als-v7/investigations/matched-echo.md#why-available-memory-did-not-predict-startup).

- **Multiple queues:** Use DPDK 25.11.3 on the build controller and DPDK
  hosts. Each endpoint selects the last RX queue to distribute ARP replies.
  With two queues on the tested F2als_v7 pair, replies arrived on queue 1 and both queues
  received TCP traffic. This is not a general NIC steering guarantee. See
  [youyuanwu/rust-dpdk-net#68](https://github.com/youyuanwu/rust-dpdk-net/issues/68).
- **Port discovery:** Both DPDK flavors use the [same device profile](../crates/dpdk-bench/src/lib.rs).
  Each endpoint enumerates all valid ports, including the VF owned by NetVSC.
  It identifies `net_netvsc` and `net_mana` by driver and the dedicated data
  MAC, not by port number. NetVSC handles packet I/O in both modes.
- **Adaptive polling:** NetVSC forwards RX interrupt configuration to the
  MANA VF but does not expose the VF's queue descriptors itself. With
  `dpdk-adaptive` both endpoints recheck the pairing after NetVSC starts
  the VF and register interrupts on the `net_mana` port. The RX queue counts
  must match and each queue needs its own interrupt descriptor. Registration
  or arming failures stop the run rather than switching to busy polling.
  The pairing must remain stable; hot removal is not supported.

`latency` selects `dpdk-adaptive` with eight consecutive idle reactor turns
before arming. This is a spin count, not a time budget. After arming, workers
recheck the queue before sleeping. A 10 ms safety timer covers missed wakes.
`latency-busy` and the other default DPDK loads keep continuous polling.
In the [23-flavor study](bench/azure-mana-f2als-v7/archive/2026-12-29/matched-flavors.md#lifecycle-checks),
all 24 two-queue DPDK trials used one connection per queue on both hosts.
Placement is not guaranteed: in an [earlier adaptive trial](bench/azure-mana-f2als-v7/investigations/matched-echo.md#partial-rerun)
both connections landed on the same server queue. MANA preflight requires
DPDK 25.11.3 for adaptive polling even with one queue.
On a direct port such as mlx5, the data port itself must provide RX interrupts.

### Conditional memory compaction

Use `--dpdk-compact` only on dedicated hosts. It is off by default and
requires an SSH `run`, `collect`, `sweep` or `peak` containing only `dpdk`
and/or `dpdk-adaptive`, with MANA on both endpoints. Update the root-owned
supervisor and handoff code on both hosts with `just deploy-dpdk` first.
Neither `--dry-run` nor `--preflight` triggers compaction.

For each sample, after locking and validating the dedicated NIC but
**before** taking either link down, each installed supervisor independently:

1. Reads `/proc/buddyinfo` and counts free 4 MiB blocks in Normal and
   DMA32 across nodes. Larger blocks count by how many 4 MiB blocks they
   can supply. The protected DMA zone and smaller blocks do not count.
2. If the total is below four, writes `1` to `/proc/sys/vm/compact_memory`
   once and reads the counts again. This is a synchronous, system-wide
   operation that can affect other applications. It does not change the
   persistent VM settings or hugepage reservation.
3. Warns and proceeds if the count remains below four. Unreadable or
   malformed allocator data or a failed write stops that endpoint before
   handoff. There is no automatic retry.

Four is a warning threshold, not an allocation guarantee. Counts do not
account for every zone watermark or migration restriction and can change
during handoff. In the [manual qualification](bench/azure-mana-f2als-v7/investigations/matched-echo.md#manual-compaction-follow-up)
one trial succeeded with just two DMA32 blocks and none in Normal. In the
[automated follow-up](bench/azure-mana-f2als-v7/investigations/matched-echo.md#automated-compaction-follow-up)
the client compacted before the first handoff and skipped the second.

`dpdk_compact: 4` in the plan and results records the policy, not whether
the kernel moved pages. The controller prints each endpoint's decision
after a successful run. Endpoint logs contain the counts and, when
triggered, the elapsed time for the write. Use `--save-logs` with `run`
to keep them. Failed attempts retain their logs under `failures/`.

### NIC handoff and recovery

**Use a dedicated VM pair.** Linux must release the secondary data port on
both hosts.
Other Linux applications cannot use that interface during the sample.
Management and data ports can share a PCI function, so the shared MANA PCI
driver stays bound throughout.

1. The [supervisor](../bench/ssh_endpoint.py) locks the handoff and
   [rechecks the route, MAC and PCI identity](../bench/nic_probe.py).
   It refuses to release a default-route interface.
2. The [DPDK handoff](../bench/dpdk_handoff.py) brings down the data interface and its virtual function (VF), then
   temporarily assigns only the data interface's Hyper-V channel to
   `uio_hv_generic`. NetVSC steers traffic to the MAC-selected MANA VF.
   Each [DPDK endpoint](../crates/dpdk-bench/src/lib.rs) requires nonzero
   VF RX and TX counters before accepting a run.
3. On exit the supervisor restores `hv_netvsc`, brings both links up and
   checks the data route before the next sample. It defers termination
   signals during cleanup. The server deadline includes the DPDK client's
   startup and recovery. The SSH runner allows a minute each for server
   startup and recovery.

A forced kill, host failure or stalled driver can still prevent restoration.
After a hard interruption, verify the data interface, `hv_netvsc` binding
and peer route before resuming. See also
[Microsoft's MANA and DPDK guide](https://learn.microsoft.com/azure/virtual-network/setup-dpdk-mana).

## mlx5

Multi-queue receive-side scaling (RSS) is **not verified**. A pair of
mlx5 endpoints must use one worker because multi-queue clients require
verified NetVSC/MANA reply steering.

### Manual mlx5 debugging

`just build-dpdk` builds both endpoints. Use each data VF's PCI address and
lowercase MAC reported by `just prepare-dpdk`, never the SSH interface.
Set `DATA_IP` to the local private secondary address on each host and
`SERVER_IP` to the server's data address on the client.

```sh
# vm1, with the privileges required for the data VF and hugepages
./dpdk-bench-server --bind "$DATA_IP:50051" --gateway 10.0.2.1 \
    --pci "$DATA_PCI" --mac "$DATA_MAC" --cores 0

# vm2, after the server emits the ready event for all queues
./dpdk-bench-client --bind "$DATA_IP" --gateway 10.0.2.1 \
    --pci "$DATA_PCI" --mac "$DATA_MAC" --cores 0 \
    --connect "$SERVER_IP:50051" --connections 1 --payload 64 --in-flight 1 \
    --warmup 1 --duration 3 --report json
```

Stop the server with SIGINT or SIGTERM after the client exits.
