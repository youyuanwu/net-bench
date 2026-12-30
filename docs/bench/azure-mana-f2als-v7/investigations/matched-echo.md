# Azure MANA: matched 64-byte echo and the interrupted 23-flavor rerun

2026-12-28 UTC | [Environment](../archive/2026-12-29/README.md#test-environment) | [DPDK failure](#dpdk-startup-failure) | [Completed five-flavor study](#completed-five-flavor-study)

For the subsequent complete comparison, see the [23-flavor scoreboard](../archive/2026-12-29/matched-flavors.md).
It uses 276 fresh trials, not the samples below.

**The expanded run stopped on attempt 12 of 276.** Eleven flavors completed
one depth-4 echo trial each. The DPDK client then failed during setup, before
it could send a request. No depth-32 or TLS gRPC trials ran in this campaign.
The earlier [30-trial comparison](#completed-five-flavor-study) below is a
separate dataset, not a source of replacement samples.

## Partial rerun

The plan covered 23 flavors: kernel TCP, two reference `rsocket` modes,
three native Rust `rrsocket` modes, nine other native RDMA modes, six
libfabric modes and two DPDK modes. [XDP remained excluded](../archive/2026-12-29/README.md#af_xdp-kernel-warning).
All 92 combinations of flavor, workload (echo or TLS gRPC) and depth
(4 or 32) passed preflight. Each was scheduled once in each of three rounds.

The table follows **execution order, not rank**. Each row is one unpaced
64-byte echo run, with two workers per endpoint, two connections total,
four outstanding requests per connection configured, one second of warmup
and three seconds measured. The 11 samples contain 752,797 measured echoes
and zero client request errors. They are insufficient to establish a
performance difference between `rsocket` and `rrsocket` or rank the flavors.

| Attempt | Flavor | Echoes/s | p99 us | Client CPU us/echo |
|---:|---|---:|---:|---:|
| 1 | `dpdk-adaptive` | 22,476 | 403 | 3.26 |
| 2 | `rsocket` | 21,632 | 395 | 7.70 |
| 3 | `rdma-read-busy` | 23,115 | 390 | 83.06 |
| 4 | `fabric-credit` | 25,715 | 330 | 15.68 |
| 5 | `rdma-send` | 22,887 | 393 | 9.18 |
| 6 | `rdma-read` | 24,451 | 345 | 5.32 |
| 7 | `tcp` | 20,177 | 439 | 5.78 |
| 8 | `rdma-send-fd` | 22,869 | 373 | 8.75 |
| 9 | `rrsocket` | 23,778 | 359 | 6.31 |
| 10 | `rdma-credit` | 21,439 | 398 | 9.48 |
| 11 | `rdma-send-busy` | 22,393 | 370 | 85.59 |
| 12 | `dpdk` | No sample | - | - |

This rerun used the same TCP and verbs binaries as the completed study
and the [installed DPDK pair](../archive/2026-12-29/README.md#measured-software) from the gRPC
efficiency study (`dpdk-net` `6c8cfe0`, DPDK 25.11.3). Echo diagnostics
were disabled for every flavor to match those older DPDK clients. The
table therefore reports configured depth, not achieved depth. Only the
reference `rsocket` used the [patched librdmacm](../../../../infra/mana_rsocket.patch).

- On attempt 1 each DPDK client queue established one connection, but both
  arrived on server queue 1. This was not a balanced server workload.
- After attempt 2 the controller paused because both peers sent disconnect
  requests. Each counted two duplicate DREQs and two DREP retries. Linux
  [counts direct replies to late requests as retries](https://github.com/torvalds/linux/blob/v7.0/drivers/infiniband/core/cm.c#L3817-L3831).
  The endpoint exits, request counts, shutdown event and hardware counters
  passed validation. The original sample was retained once, not rerun.
- The nine RDMA trials used whole-trial MANA port 1 snapshots. During
  `fabric-credit`, the client counted two requester RNRs and the server two
  corresponding responder RNRs, not four independent events. These readings
  cannot distinguish setup from measured traffic. Neither host recorded a
  requester timeout, retry exhaustion or fatal hardware error. The TCP
  server logged two peer resets.

## DPDK startup failure

At 22:55 UTC the client failed to open the second NetVSC channel. The
kernel logged an order-10 page allocation failure in `vmbus_alloc_ring`
via `hv_uio_new_channel`, followed by `vmbus_open subchannel failed: -12`
(`ENOMEM`). The Normal and DMA32 zones both reported zero free 4 MiB
blocks. The ring needs **4 MiB of physically contiguous kernel memory**;
the 107 free 2 MiB hugepages out of 128 reserved at that instant could
not satisfy the request. This matches the [previous NetVSC failure](../archive/2026-12-29/peak-throughput.md#nic-failures-and-recovery).
Passing the hugepage and free-memory checks does not guarantee a ring
allocation will succeed.

The NetVSC driver reported `open subchannel failed: -2` (`ENOENT`).
The server had signaled ready, but accepted zero connections and failed
its bidirectional VF traffic check during shutdown. Both endpoints exited
with status 101. There was no client result, so the failure is neither a
zero-throughput measurement nor a completed trial. The logs were retained;
the failed configuration was not retried and the other 264 trials were
not started.

Both secondary NICs returned to Linux with their original routes, VFs and
queue counts. All 128 hugepages per host were free again. Aggregate RDMA
resources, boot IDs, kernel taint (server 0, client 512) and installed
hashes matched the baseline. Temporary binaries were removed. Neither
host was rebooted or reconfigured to work around the failure.

### Why available memory did not predict startup

Immediately before the successful two-queue `dpdk-adaptive` trial the
client reported 2,548 MiB available. Before the failed two-queue `dpdk`
trial it reported 2,532 MiB. All 128 hugepages were free before both
handoffs. Neither reading measures the largest contiguous block available
to the kernel. The failure occurred before busy polling started.

[NetVSC requests one subchannel per queue beyond the first](https://github.com/DPDK/dpdk/blob/v25.11.3/drivers/net/netvsc/hn_ethdev.c#L900-L911).
The Linux 7.0 [UIO callback](https://github.com/torvalds/linux/blob/v7.0/drivers/uio/uio_hv_generic.c#L168-L190)
requests 2 MiB in each direction. [VMBus allocates both together](https://github.com/torvalds/linux/blob/v7.0/drivers/hv/channel.c#L168-L187)
with `GFP_KERNEL | __GFP_ZERO`, first on the target node and then with
the same order from the general allocator. There is no fallback to
smaller blocks. The primary channel already had its own ring. The failed
subchannel never published its ring in sysfs, so [DPDK's lookup retries](https://github.com/DPDK/dpdk/blob/v25.11.3/drivers/net/netvsc/hn_ethdev.c#L577-L592)
could not recover it. Changing the DPDK descriptor count would not change
this allocation.

The client's allocator dump at failure showed:

| Zone | Free 2 MiB blocks | Free 4 MiB blocks | Why the request failed |
|---|---:|---:|---|
| Normal | 2 | 0 | About 551 MiB free, but no order-10 block |
| DMA32 | 4 | 0 | No order-10 block |
| DMA | 2 | 2 | 3,712 free base pages, below the 3,890-page reserve for a Normal-zone request |

The DMA blocks were not available to this ordinary allocation under
[Linux's watermark and reserve checks](https://github.com/torvalds/linux/blob/v7.0/mm/page_alloc.c#L3641-L3664).
Summing all zones would incorrectly suggest two rings could fit.
Applying the [Linux fragmentation index](https://github.com/torvalds/linux/blob/v7.0/mm/vmstat.c#L1063-L1123)
to the Normal-zone dump (141,128 free base pages across 39,006 blocks)
gives **997/1000** at order 10. This is a reconstructed indicator of
fragmentation, not a failure probability or proof of which pages could
move.

### Preflight and compaction

For a future diagnostic run, record per-zone `/proc/buddyinfo` and
`/proc/zoneinfo` just before handoff and after binding UIO, before
starting the endpoint. The latter is when the primary ring has already
been allocated but the second queue still needs another block. Record
`compact_*` counters from `/proc/vmstat` across the same boundaries.
Keep these readings per attempt, not in the immutable resume identity.
The current archive has the failure dump, not these earlier snapshots.

Use the free-block count as a warning, not a pass/fail guarantee. Handoff
can free or consume blocks, and Linux can attempt [direct compaction](https://github.com/torvalds/linux/blob/v7.0/mm/page_alloc.c#L4852-L4895).
The dump does not establish whether compaction ran or why it could not
produce a usable block. [Manual compaction](https://github.com/torvalds/linux/blob/v7.0/Documentation/admin-guide/sysctl/vm.rst#L113-L133)
moves pages across the system, can perturb latency and cannot guarantee
success. No forced compaction was performed during the interrupted rerun.

### Manual compaction follow-up

After the interrupted rerun, each idle host received **one** manual
compaction request. The table shows free 4 MiB blocks immediately before
and after the request. Elapsed time includes the local `sudo` and `tee`
processes, not SSH latency.

| Host | Normal before / after | DMA32 before / after | Elapsed ms |
|---|---:|---:|---:|
| Server | 62 / 65 | 214 / 214 | 79.98 |
| Client | 0 / 0 | 1 / 2 | 69.83 |

The client still had zero Normal and two DMA32 blocks about 80 seconds
later, just before handoff. The two additional DMA blocks were still
protected. One two-queue busy-poll `dpdk` echo trial then completed at
the failed load: 74,912 echoes in three measured seconds, 24,971 echoes/s,
p99 346 us, client CPU 79.56 us/echo and zero request errors. Each queue
on both hosts handled one connection.

After restoration, both Normal and DMA32 had zero free 4 MiB blocks on
the client. Both NICs, hugepage counts and aggregate RDMA resources
returned to baseline. This was a **separate startup check**, not a
replacement for attempt 12. One successful trial does not establish
that compaction caused the success or that another launch would succeed.
It did not test the subsequently added `--dpdk-compact` supervisor option.

### Automated compaction follow-up

The [conditional compaction policy](../../../dpdk.md#conditional-memory-compaction)
was tested separately with the controller, installed supervisor and
handoff helper from `a37e52c`. Only the two Python files changed on each
host. The DPDK executables were the same as in the interrupted rerun.
The two trials used the same 64-byte depth-4 echo load, busy first and
adaptive second, with `--dpdk-compact` enabled.

| Trial | Server decision | Client decision | Echoes | Echoes/s | p99 us | Client CPU us/echo |
|---|---|---|---:|---:|---:|---:|
| `dpdk` | Skipped (281 blocks) | Compacted: 0 to 22 blocks | 74,948 | 24,983 | 343 | 79.66 |
| `dpdk-adaptive` | Skipped (277 blocks) | Skipped (20 blocks) | 70,152 | 23,384 | 365 | 3.42 |

The client spent 55.394 ms writing the compaction request before the
first handoff. Immediately afterward it had three 4 MiB blocks in Normal
and 19 in DMA32. By the second handoff it had zero in Normal and 20 in
DMA32. Checking Normal alone would have triggered a second compaction.

Both trials completed with zero request errors and one connection per
queue on both hosts. The NICs and peer routes were restored, all 128
hugepages per host were free, and aggregate RDMA resources and kernel
taint were unchanged. Offline replay reproduced both report files.
These checks exercised the trigger and skip paths, not the low-count
warning path. They do not establish the reliability of the four-block
threshold or a performance difference between polling modes.

## Completed five-flavor study

**At depth 32, all four busy-poll RDMA paths beat kernel TCP on throughput
in each of three rounds. TCP used less client CPU per echo in every
comparison.** Native SEND/RECV had the highest median at 198,779 echoes/s,
20.9% above TCP, with median p99 of 356 vs 468 us. Its client CPU cost was
8.90 vs 6.34 us/echo. These are matched loads, not peaks or fixed-rate CPU
measurements.

There was no consistent winner among the RDMA paths. At depth 32, native
SEND/RECV led round one, native read-ring led round two, and libfabric
read-ring led round three. All four throughput ranges overlap. Three
repeats do not establish a stable ranking between protocols or libraries.

### Measurement

Each endpoint used two workers and **two total connections**. Depth is
outstanding application requests per connection. Rates, p99, client CPU
time per completed echo and Jain fairness are medians of three runs.
The range shows all three runs' minimum and maximum rates. Worst gap is
the longest interval between complete replies on any connection across
all repeats, including the first interval, warmup and existing stream
drain. Fairness measures how evenly the two connections split measured
replies; 1 means equal counts.

### Depth 4

| Flavor | Echoes/s | Range | p99 us | CPU us/echo | Worst gap us | Fairness |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 21,541 | 20,328-24,379 | 404 | 6.23 | 7,069 | 0.9993 |
| `rdma-send-busy` | 27,976 | 23,093-29,075 | 319 | 67.56 | 2,459 | 0.9975 |
| `rdma-read-busy` | 28,475 | 24,802-29,076 | 336 | 67.19 | 1,772 | 0.9848 |
| `fabric-send-busy` | 25,980 | 24,400-27,590 | 350 | 76.34 | 1,776 | 0.9746 |
| `fabric-read-busy` | 23,366 | 22,694-32,548 | 353 | 85.02 | 4,242 | 0.9999 |

### Depth 32

| Flavor | Echoes/s | Range | p99 us | CPU us/echo | Worst gap us | Fairness |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 164,418 | 159,862-179,388 | 468 | 6.34 | 2,357 | 0.9963 |
| `rdma-send-busy` | 198,779 | 192,222-230,156 | 356 | 8.90 | 6,507 | 0.9933 |
| `rdma-read-busy` | 183,524 | 182,702-229,722 | 375 | 9.75 | 2,699 | 0.9894 |
| `fabric-send-busy` | 187,582 | 182,041-199,976 | 392 | 10.54 | 3,548 | 0.9866 |
| `fabric-read-busy` | 185,973 | 176,328-241,214 | 359 | 10.66 | 11,900 | 0.9992 |

The busy-poll paths used 10.8-13.6 times TCP's median client CPU per
echo at depth 4, but only 1.4-1.7 times at depth 32. The deeper pipeline
completed more work per second while polling. These ratios use unrounded
medians at each path's own achieved rate and exclude server CPU.

### Validation of the 30 completed trials

- All 30 planned trials completed without replacements: 9,837,638 measured
  echoes, zero client request errors and successful server lifecycle events.
  All 60 connections reached the requested depth. No gap reached 100 ms.
- TCP servers logged seven peer resets across five of six trials. The raw
  TCP client stops reading at cutoff rather than draining pending replies.
  Successful measurements and orderly server process exits do not imply
  every TCP connection closed cleanly.
- All 672 readings (24 RDMA trials, two hosts, before and after, seven
  counters) matched independent snapshots. Neither host recorded an
  increase in requester or responder RNRs, requester timeouts, retry
  exhaustion, fatal errors or general hardware errors. These port-wide
  readings include setup and shutdown; they do not isolate traffic phases.
  TCP used a different port and is not covered by those RDMA results.
- Connection management counters matched 48 RDMA connections. Both hosts
  returned to their initial aggregate resource counts, with unchanged kernel
  taint and no new kernel warnings. Temporary binaries were removed and
  installed hashes were unchanged. Offline replay reproduced both Markdown
  reports and both CSVs byte for byte.

### Reproducing the five-flavor study

The [UK South VM pair](../archive/2026-12-29/README.md#test-environment) used the secondary
network for kernel TCP and `roceP30832p0s0/1` on the primary network for
RDMA. This compares end-to-end paths, not just APIs. Both RDMA families
used the private MANA CQ rearm backport, depth-sized SEND/RECV pools and
the current read-ring protocols (native tag 8 and libfabric LFR2).

The following commands reproduce the grids on prepared hosts with matching
binaries. All runs used unpaced echo, one second of warmup and three
seconds measured. Only the RDMA grid used `--mana-counters`.

```sh
just bench sweep --profile smoke --flavor tcp \
    --threads 2 --connections 2 --payload 64 --in-flight 4,32 \
    --warmup 1 --duration 3 --repeats 3 --echo-diagnostics
just bench sweep --profile smoke \
    --flavor rdma-send-busy,rdma-read-busy,fabric-send-busy,fabric-read-busy \
    --threads 2 --connections 2 --payload 64 --in-flight 4,32 \
    --warmup 1 --duration 3 --repeats 3 --echo-diagnostics --mana-counters
```

Unlike two sequential sweeps, the study interleaved the grids and checked
host health around every trial. T = TCP, S/R = native SEND/RECV/read-ring,
F/L = libfabric SEND/RECV/read-ring. The suffix is the depth. Each cell
appeared once per round; its three positions summed to 16 or 17 to limit
time-order bias.

```text
T4  L32 F4  S32 L4  R32 S4  T32 R4  F32
R32 S4  T32 R4  F32 T4  L32 F4  S32 L4
F32 L4  R4  S32 F4  T32 S4  L32 T4  R32
```

Controller and staged release binaries: net-bench `a0996e5`, rdma-io
`6473a70`, libfabric-io `cedfc20`, Rust 1.100.1. SHA-256 digests:

```text
38488e848180a6dcb7afc33a15b6a47cb8b1803521d8c7574bfe258fa99072de  rdma-bench-server
30b5f336a2952569e11cefe728de2f353b91850a4fc9e6db1d795481afa27d3a  rdma-bench-client
eb150006865c06af0d0fad4fc024e907f0e85ef0961edef8e8dd8d021329683d  libfabric-bench-server
175e6fbab79917f1b2342857fb4f71d910ee8fb145764bb68b25eb0c357681e4  libfabric-bench-client
```
