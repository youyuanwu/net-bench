# Peak throughput: 64-byte echo

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md)

**Busy-poll DPDK completed 8.87 million echoes/s** with two workers per
endpoint, 64 connections and 256 requests in flight per connection.
Reducing depth to 192 retained **97.9% of the rate** (8.69 million/s)
and cut p99 by 20%, from 2,065 to 1,651 us.

These are the best **confirmed loads we tested**, not hardware ceilings.
DPDK and several RDMA searches required smaller grids after runtime
failures. AF_XDP did not reach confirmation and is not ranked. For CPU
cost at the same rate, see [client CPU efficiency](efficiency.md).

## Best confirmed loads

All winners used **two workers on each VM**. Connections are totals across
workers. Depth is per connection, not the RDMA read-ring depth of 43.
Each metric is the median of three fresh runs. Latency and CPU are
client-side; p99 is the median of the runs' p99s, not a pooled percentile.

| Flavor | Connections | Depth | Req/s | p50 (us) | p99 (us) | CPU (us/op) |
|---|---:|---:|---:|---:|---:|---:|
| `dpdk` | 64 | 256 | 8,874,615.4 | 1,854 | 2,065 | 0.225 |
| `rsocket-busy` | 64 | 256 | 4,431,367.0 | 3,393 | 6,855 | 0.441 |
| `rdma-read-fd` | 64 | 32 | 2,155,819.4 | 823 | 1,224 | 0.925 |
| `rdma-read-busy` | 22 | 32 | 1,875,397.8 | 374 | 470 | 1.052 |
| `fabric-read-busy` | 48 | 32 | 1,773,843.4 | 869 | 1,285 | 1.125 |
| `fabric-read` | 64 | 32 | 1,734,788.6 | 1,187 | 1,962 | 1.151 |
| `tcp` | 64 | 16 | 372,097.8 | 2,695 | 4,049 | 5.348 |

- DPDK and busy rsocket selected the same load. DPDK reached twice the
  rsocket rate and 23.9 times the **independently tuned** TCP rate. The
  TCP winner allowed 1,024 outstanding requests versus 16,384 for DPDK.
  RDMA used the primary NIC; DPDK and TCP used the secondary. DPDK ran
  later with a smaller hugepage reservation. These were not paired runs.
- At 48 connections, busy rsocket retained 99.9% of its winning rate
  with a lower p99 (5,103 us). The repeat ranges overlap.
- Native dedicated FD led the read-ring flavors. Its 48-connection finalist
  gave up 1.1% throughput for a p99 of 959 us. Native busy polling had the
  lowest p99 among the winners, but its shared CQ budget capped connections
  at 22 (45 receive entries each, 1,024 available).
- DPDK and all five RDMA winners reached their search's maximum depth. Only TCP
  completed the entire default grid. The data do not establish whether
  deeper pipelines or more connections would improve these results.

## Confirmation runs

Rates are completed request/reply pairs per second. Rows are in execution
order, not paired trials. Both finalists are shown for each completed
search, including the first, shallower native busy search.

| Flavor | Workers | Connections | Depth | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 2 | 4 | 64 | 288,514.0 | 328,039.6 | 293,591.8 |
| `tcp` | 2 | 64 | 16 | 377,744.0 | 369,999.0 | 372,097.8 |
| `rdma-read-busy` | 2 | 22 | 16 | 1,019,516.0 | 1,018,262.2 | 1,043,011.8 |
| `rdma-read-busy` | 1 | 22 | 16 | 948,598.2 | 952,493.6 | 930,442.8 |
| `fabric-read-busy` | 2 | 48 | 32 | 1,780,941.4 | 1,773,843.4 | 1,769,063.0 |
| `fabric-read-busy` | 2 | 32 | 32 | 1,155,004.2 | 1,722,613.0 | 1,504,531.6 |
| `fabric-read` | 2 | 64 | 32 | 1,734,788.6 | 1,728,518.4 | 1,742,700.4 |
| `fabric-read` | 2 | 48 | 32 | 1,696,179.2 | 1,691,457.6 | 1,712,593.0 |
| `rdma-read-fd` | 2 | 64 | 32 | 2,159,508.4 | 2,152,435.0 | 2,155,819.4 |
| `rdma-read-fd` | 2 | 48 | 32 | 2,138,409.2 | 2,131,674.4 | 2,114,190.2 |
| `rsocket-busy` | 2 | 48 | 256 | 4,443,382.0 | 4,421,753.8 | 4,425,884.0 |
| `rsocket-busy` | 2 | 64 | 256 | 4,414,125.8 | 4,431,367.0 | 4,431,912.0 |
| `rdma-read-busy` | 2 | 22 | 32 | 1,881,657.4 | 1,875,397.8 | 1,844,851.2 |
| `rdma-read-busy` | 2 | 20 | 32 | 1,742,919.6 | 1,742,354.0 | 1,800,135.6 |
| `dpdk` | 2 | 64 | 256 | 8,874,615.4 | 8,873,158.0 | 8,947,112.6 |
| `dpdk` | 2 | 64 | 192 | 8,689,577.8 | 8,602,426.2 | 8,741,545.4 |

## Reproduction

The [peak controller](../../../../../README.md#peak-discovery) ran unpaced
echo without TLS, with the same flavor on both hosts. Discovery measured
each eligible load once (1 s warmup, 1 s measured). Refinement tried
adjacent midpoints on one axis at a time at the fastest worker count.
The two fastest probes advanced to three **new** runs each (2 s warmup,
5 s measured). Only confirmation medians determined the ranking. For
native busy, the higher of the two completed searches' medians is shown.
No probe or aborted search contributed to a median.

Run once per row below, substituting the listed axes:

```sh
just bench peak --flavor rdma-read-fd --payload 64 --threads 1,2 \
    --connections 4,16,32,64 --in-flight 4,16,32
just bench peak --flavor dpdk --payload 64 --threads 2 \
    --connections 16,32,64,96,128 --in-flight 16,64,128,256
```

Archive IDs omit the shared `20261225T` prefix. Midpoints are
`connections/depth`; all were tested with two workers. The TCP defaults
were connections `1,4,16,32,64,128,256,512,1024` and depths `1,4,16,64,256`.

| Archive (UTC) | Flavor | Workers | Connections | Depths | Midpoints | Accepted |
|---|---|---|---|---|---|---:|
| `022331.145423Z` | `tcp` | 1,2 | default | default | 2/64, 10/64, 4/40, 4/160 | 100 |
| `023814.179817Z` | `rdma-read-busy` | 1,2 | 1,4,16,22 | 1,4,16 | 19/16, 22/10 | 32 |
| `025311.130539Z` | `fabric-read-busy` | 1,2 | 4,16,32,64 | 4,16,32 | 24/32, 48/32, 32/24 | 33 |
| `025751.091312Z` | `fabric-read` | 1,2 | 4,16,32,64 | 4,16,32 | 48/32, 64/24 | 32 |
| `030225.670915Z` | `rdma-read-fd` | 1,2 | 4,16,32,64 | 4,16,32 | 48/32, 64/24 | 32 |
| `031443.801664Z` | `rsocket-busy` | 1,2 | 4,16,32,64 | 16,64,256 | 48/256, 64/160 | 32 |
| `032058.076900Z` | `rdma-read-busy` | 2 | 16,19,22 | 16,32 | 20/32, 22/24 | 14 |
| `045000.380464Z` | `dpdk` | 2 | 16,32,64,96,128 | 16,64,128,256 | 48/256, 80/256, 64/192 | 29 |

The [host and binary identities](README.md) matched the latency deployment.
The original searches used the uncommitted peak implementation on `0502c6f`.
The DPDK-only searches used clean revision `6b1459e`. Both had the same
Python controller fingerprint:
`94b1248dd15003337b28112535033cddc5cda272b060b4e4c3a42fd77bc475ad`
(`LC_ALL=C` sorted paths under `bench/`, Python sources excluding tests,
`sha256sum` of the `sha256sum` listing from the repository root).

## Failures and validation

**Eight completed searches:** 236 discovery, 20 refinement and 48
confirmation samples, **972,953,647 requests with zero reported client
errors**. No hardware exclusions on these grids. Offline regeneration
reproduced all eight reports and both CSVs per search byte for byte.
Server readiness and shutdown events were present for each accepted sample.

- Two native FD attempts failed during connection setup (completion status
  12, vendor `0x1c6`): discovery at 32/4 and the second confirmation at
  64/32, both with two workers. Strict resume succeeded at both loads.
  The table measures successful runs, not connection reliability.
- TCP servers logged 16,487 peer resets, including 203 across the six
  confirmations. Each confirmation's resets clustered within 1.3 ms
  before server drain, consistent with closing pipelined connections with
  outstanding replies. The clients reported no request errors.

**Seven interrupted single-flavor searches:** 236 accepted probes and ten
failed attempts, all outside the ranking. The following failures motivated
the revised grids; they were not counted as zero throughput.

| Archive (UTC) | Flavor | Failed load (workers, connections, depth) | Observation |
|---|---|---|---|
| `023447.023573Z` | `rdma-read-busy` | 1, 16, 64 | A stream completed no measured requests, including on retry |
| `024207.562792Z` | `fabric-read-busy` | 2, 16, 256 | A stream completed no measured requests |
| `024543.734829Z` | `fabric-read-busy` | 1, 128, 16 | `fi_mr_reg` protocol error 71 |
| `025130.921553Z` | `fabric-read-busy` | 2, 16, 64 | A stream completed no measured requests |
| `030800.368178Z` | `rsocket-busy` | 2, 64, 1 and 1, 128, 4 | Client timeouts; the first passed on resume |
| `031852.509880Z` | `rdma-read-busy` | 1, 22, 32 | A stream completed no measured requests; followed up with two workers only |
| `043242.829984Z` | `dpdk` | 1, 128, 256 | A stream completed no measured requests, including on strict resume |

Across the single-flavor campaign, **including failures**, MANA requester
timeouts rose by 74 on the server and 577 on the client. Client retry
exhaustion and fatal error counters each rose by four; neither increased
on the server. Both ports recorded receiver-not-ready notifications.
These are port-wide counters, not errors attributable to individual
confirmed runs. RDMA resources returned to the idle baseline.

### NIC failures and recovery

The initial `just bench peak` archive `014759.711889Z` admitted 525 of
720 discovery loads. Preflight excluded 100 for queue-pair limits, 40
for native busy CQ capacity, 20 for libfabric memory-region limits and
35 for XDP socket capacity. It stopped after 123 accepted probes, before
refinement. None of those probes entered the independent searches.

**DPDK:** All 16 NetVSC subchannel failures (`ENOENT`, ten server and six
client) coincided with order-10 allocation failures on the same host.
The [UIO driver](https://github.com/torvalds/linux/blob/v7.0/drivers/uio/uio_hv_generic.c#L169-L190)
opens the subchannel before publishing its ring. When
[`vmbus_alloc_ring`](https://github.com/torvalds/linux/blob/v7.0/drivers/hv/channel.c#L168-L186)
could not allocate 4 MiB of physically contiguous memory, the ring never
appeared and [NetVSC exhausted its retries](https://github.com/DPDK/dpdk/blob/v25.11.3/drivers/net/netvsc/hn_ethdev.c#L577-L592).
The final failure was earlier, at primary channel bind on the server.
The kernel reported zero free 4 MiB blocks in both Normal and DMA32,
despite all 1,024 reserved 2 MiB hugepages being free. Those pages are
not available to the normal kernel allocator. One queue avoids the
subchannel, not the primary allocation.

**AF_XDP:** Both hosts recorded [MANA page-pool warnings](README.md#af_xdp-kernel-warning)
in all 15 probes, with one and two queues, despite zero reported AF_XDP
RX drops or ring-full events. Client SSH temporarily stalled. The logs
do not establish that XDP caused the DPDK allocation failures or the SSH
stall. AF_XDP stayed paused for the follow-up.

Both VMs recovered without a reboot or redeployment. The data NICs had
their original `hv_netvsc` driver, addresses, routes, two VF channels and
RSS tables, no XDP attachment, and all 1,024 hugepages free per host.

**DPDK follow-up:** After reducing the reservation to 128 pages per VM,
the default DPDK-only grid passed 58 probes before the one-worker stall
above. Both attempts established 128 connections but at least one stream
made no measured progress. This was not a channel startup failure.
The fastest probes used two workers, so a new search covered those loads
and confirmed both finalists. All 29 samples passed on the first attempt,
totaling 422,281,165 requests. All accepted samples showed bidirectional
VF traffic. DPDK reported no free 1 GiB pages; the pool used 2 MiB pages.
Neither host logged a new kernel warning or page allocation failure during
the DPDK follow-up. Both NICs returned to their original state with all
128 pages free.
