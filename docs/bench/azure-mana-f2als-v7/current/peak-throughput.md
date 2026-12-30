# Peak throughput: 64-byte echo

2026-12-30 UTC | [Azure MANA environment](../README.md) | [Interrupted searches](#interrupted-searches) | [Reproduction](#reproduction)

**Adaptive DPDK reached 8.76 million echoes/s** with two workers, 64
connections and depth 128. Continuous DPDK reached 8.70 million/s at
depth 192. The median difference was only 0.72%, and the repeat ranges
overlapped. At the same depth of 192, adaptive DPDK reached 8.65 million/s.

**17 of 18 flavors have confirmed results.** Four original searches
stopped early. Three shared-FD flavors completed [fresh two-worker
searches](#two-worker-shared-fd-follow-up). The reference rsocket busy
poller remains unranked after a fatal port error during confirmation.

## Best confirmed loads

Each flavor was tuned independently. Workers are per endpoint, connections
are totals and depth is the configured maximum per connection. Each metric
is the median of three fresh runs at the winning load. The range spans
the three rates. Latency and CPU are client-side. These are best tested
loads, not hardware limits; several winners reached a grid boundary.

| Flavor | Workers | Connections | Depth | Echoes/s | Min-max echoes/s | p99 us | CPU us/op |
|---|---:|---:|---:|---:|---:|---:|---:|
| `dpdk-adaptive` | 2 | 64 | 128 | 8,762,291 | 8,706,405-8,765,167 | 1,125 | 0.227 |
| `dpdk` | 2 | 64 | 192 | 8,699,772 | 8,458,956-8,723,606 | 1,714 | 0.228 |
| `rsocket` | 2 | 48 | 256 | 3,968,521 | 3,743,015-4,134,985 | 7,775 | 0.499 |
| `rrsocket-fd` | 2 | 64 | 64 | 2,616,338 | 2,616,226-2,629,185 | 2,749 | 0.759 |
| `rrsocket` | 2 | 5 | 256 | 2,298,598 | 2,293,016-2,299,377 | 556 | 0.861 |
| `rdma-read-fd` | 2 | 64 | 32 | 2,218,786 | 2,198,671-2,219,746 | 1,216 | 0.894 |
| `fabric-read` | 2 | 64 | 32 | 1,655,621 | 1,618,662-1,657,801 | 2,143 | 1.200 |
| `rdma-read` | 2 | 15 | 128 | 1,632,194 | 1,627,216-1,651,979 | 469 | 1.206 |
| `fabric-read-busy` | 2 | 32 | 32 | 1,600,671 | 1,202,503-1,693,727 | 1,237 | 1.239 |
| `rdma-send-fd` | 2 | 64 | 32 | 1,582,469 | 1,574,089-1,592,628 | 1,679 | 1.250 |
| `rdma-send` | 2 | 22 | 32 | 1,512,192 | 1,491,156-1,522,318 | 574 | 1.295 |
| `rdma-send-busy` | 2 | 15 | 32 | 1,324,765 | 1,315,846-1,340,545 | 458 | 1.460 |
| `rrsocket-busy` | 1 | 2 | 256 | 1,226,003 | 1,206,228-1,239,466 | 465 | 0.816 |
| `rdma-read-busy` | 2 | 7 | 192 | 911,210 | 887,688-933,537 | 395 | 2.015 |
| `fabric-send` | 2 | 16 | 16 | 533,756 | 527,805-537,659 | 619 | 3.698 |
| `fabric-send-busy` | 2 | 48 | 16 | 530,268 | 485,246-538,655 | 645 | 3.753 |
| `tcp` | 2 | 64 | 16 | 365,745 | 347,717-367,321 | 4,415 | 5.414 |

- Adaptive DPDK reached 23.96 times the independently tuned kernel TCP
  rate. Its winning load allowed eight times as many outstanding requests.
  See [matched throughput](matched-throughput.md) for equal loads.
- Blocking reference `rsocket` was the fastest confirmed verbs flavor.
  Rust `rrsocket-fd` beat native `rdma-read-fd` by 17.92%, but at twice
  the depth and with over twice the p99. At 48 rather than 64 connections,
  native dedicated FD retained 98.86% of its rate and reduced p99 from
  1,216 to 976 us.
- Native busy read-ring had the lowest p99 among winners. Its 1,024-entry
  shared CQ fits seven connections at 130 receive entries each, not the
  22 connections in the [earlier search](../archive/2026-12-29/peak-throughput.md).
  Rust rsocket busy polling fits two at 388 entries each. The dedicated
  FD variants do not share that budget across connections.

## Interrupted searches

None of the four incomplete searches contributed to the ranking. Their
probes were preserved, not counted as zero throughput or reused in the
follow-up. Attempt numbers below refer to the original run and are one-based.

| Flavor | Workers | Connections | Depth | Attempts | Outcome |
|---|---:|---:|---:|---|---|
| `rdma-read` | 1 | 15 | 256 | 31, 32 | Discovery: at least one connection completed no measured requests, including on identical retry |
| `rdma-send` | 1 | 30 | 16 | 122, 123 | Same discovery failure and identical retry |
| `rsocket-busy` | 2 | 48 | 256 | 239 | First confirmation: client I/O error, retry exhaustion and fatal port error; not retried |
| `rrsocket` | 1 | 5 | 256 | 266, 267 | Same discovery failure and identical retry |

The three zero-completion loads used shared FD. The client requires every
connection to complete at least one echo in the one-second measurement
window. All six attempts had clean port counters and reconciled connection
counts. Without echo diagnostics, these failures do not establish why a
connection made no measured progress.

### Reference rsocket busy-poll fault

At attempt 239 the client recorded 49 CM requests including one retry,
48 replies and 48 ready-to-use (RTU) messages. The client RTU count
paused at 33: the interval between observed increases was 5.043 s, with
no monitor sampling gap over 256 ms. The earlier 48-connection probe at
the same depth and worker count (attempt 237) spanned just 1.008 s from
first to last observed RTU increase, with no request retry. The echo
client connects all streams before starting warmup.

After the last RTU, server/client requester timeouts rose by 8/9, and
client `requester_retries_exceeded` and `total_fatal_error` each rose by
one. This resembles the [earlier MANA setup failures](../investigations/setup-retries.md#recognizing-the-issue),
but the port counters and client I/O error do not identify a connection,
completion status or source port. They cannot establish source-port reuse
or attribute the failure to echo depth. The server shut down successfully.
Both hosts returned to idle. Only the five untouched Rust rsocket and
DPDK searches ran in the original campaign after fresh stability checks;
no new faults were observed.

## Two-worker shared-FD follow-up

Fresh searches kept the original connection and depth axes but used
**two workers only**. The one-worker failures remain unresolved. At the
three previously interrupted connection/depth combinations, the fresh
one-second probes completed 1,631,110 echoes for `rdma-read` (15/256),
1,303,219 for `rdma-send` (30/16) and 2,312,607 for `rrsocket` (5/256).
These are discovery counts, not confirmation medians.

| Flavor | Connections | Depth | Confirmation 1 | Confirmation 2 | Confirmation 3 | Median p99 us |
|---|---:|---:|---:|---:|---:|---:|
| `rdma-read` | 15 | 128 | 1,632,194.0 | 1,627,215.6 | 1,651,978.6 | 469 |
| `rdma-read` | 15 | 256 | 1,678,012.8 | 1,614,883.4 | 1,593,883.8 | 449 |
| `rdma-send` | 30 | 32 | 1,519,424.2 | 1,509,662.6 | 1,492,993.0 | 862 |
| `rdma-send` | 22 | 32 | 1,491,155.6 | 1,522,318.4 | 1,512,192.4 | 574 |
| `rrsocket` | 5 | 256 | 2,293,015.6 | 2,299,377.4 | 2,298,598.2 | 556 |
| `rrsocket` | 5 | 160 | 2,006,271.8 | 2,149,515.6 | 2,237,491.8 | 464 |

Rates are echoes/s. Both native finalists' rate ranges overlapped within
each transport. For SEND/RECV, 22 connections delivered nearly the same
median throughput as 30 with lower p99. Rust rsocket had the highest
shared-FD median, with five connections at the shared CQ limit.

## Validation

- Original 314 attempts: 192 accepted discovery probes, 31 refinements, 84 fresh
  confirmations and seven failures. The 307 accepted trials completed
  1,435,968,408 echoes with zero client request errors. This includes 38
  probes from incomplete searches. The 14 complete searches reproduced
  both CSVs and the Markdown report byte for byte on offline replay.
- The separate follow-up completed all 41 attempts without retries:
  16 discovery probes, seven refinements and 18 fresh confirmations.
  The 188,698,759 echoes had zero client request errors. All 1,148 MANA
  readings matched independent snapshots with no observed increments.
  All three searches reproduced both CSVs and Markdown byte for byte.
  Together the two campaigns yielded 348 accepted samples in 355 attempts.
- All 7,140 MANA readings from accepted verbs trials and 196 from failed
  attempts matched independent snapshots. No counters increased in an
  accepted trial. TCP servers logged 614 peer resets across 20 trials;
  the raw TCP client stops reading at cutoff without draining replies.
- All 32 DPDK trials had bidirectional VF traffic. Clients split connections
  evenly across active queues. Of 24 two-queue server trials, 20 had
  uneven splits; all were retained. Both NICs returned to Linux after each
  handoff. Eligible 4 MiB block counts never fell below 145 server and 14
  client at the [four-block gate](latency.md#reproduction). No compaction
  was needed.
- Both VMs finished with unchanged boots, zero kernel taint, 128 free
  2 MiB hugepages, unchanged aggregate RDMA resources and installed hashes.
  Temporary endpoints were removed.

## Reproduction

The [UK South pair](../README.md#test-environment) used `Standard_F2als_v7`
with two physical cores per VM, Ubuntu 26.04.1 LTS and kernel
`7.0.0-1024-azure`. Verbs used `roceP30832p0s0/1` with the private MANA
CQ rearm backport; only reference rsocket used patched librdmacm. TCP and
DPDK used the secondary NIC. XDP remained [excluded](../README.md#af_xdp-kernel-warning).

The [latency study's endpoint hashes, providers and ring settings](latency.md#reproduction)
were unchanged: controller `d409bea`, local native `4213865` rather than
the parent pin, libfabric-io `088603f` and dpdk-net `6c8cfe0`. Native
read-ring retained 128 KiB and 4 KiB WRITEs. SEND/RECV used depth-derived
pools at depth `d`: `d + 1` sends and `max(2*d, 8)` receives plus three
client or two server controls. DPDK used one queue per worker.

The [peak controller](../../../../README.md#peak-discovery) planned one
and two workers at each original discovery load. The follow-up ran
`rdma-read`, `rdma-send` and `rrsocket` in that order with `--threads 2`
instead of `--threads 1,2`. Discovery and refinement used
1 s warmup and 1 s measurement. Refinement tried adjacent integer midpoints
on one axis at a time at the fastest probe's worker count. The two fastest
distinct probes advanced to three fresh runs each (2 s warmup, 5 s
measurement). Only confirmation medians determined the ranking.

Equivalent grid example; substitute each flavor and its axes below.
Omit `--mana-counters` for TCP and DPDK. The command alone does not
implement the extra health checks, retry policy or handoff gate.

```sh
just bench peak --workload echo --payload 64 --threads 1,2 --flavor rdma-read-fd \
    --connections 16,32,64 --in-flight 16,32 --mana-counters
```

| Flavors in search order | Total connections | Depth per connection |
|---|---|---|
| `tcp` | 4,32,64 | 16,64 |
| `rdma-read` | 4,15 | 32,128,256 |
| `rdma-read-busy` | 2,7 | 32,128,256 |
| `rdma-read-fd`, `fabric-read`, `fabric-read-busy` | 16,32,64 | 16,32 |
| `rdma-send` | 4,15,30 | 16,32 |
| `rdma-send-busy` | 4,8,15 | 16,32 |
| `rdma-send-fd`, `fabric-send`, `fabric-send-busy` | 16,32,64 | 16,32 |
| `rsocket`, `rsocket-busy`, `rrsocket-fd` | 16,32,64 | 64,256 |
| `rrsocket` | 2,5 | 64,256 |
| `rrsocket-busy` | 1,2 | 64,256 |
| `dpdk`, `dpdk-adaptive` | 32,64 | 128,256 |
