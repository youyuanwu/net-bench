# Peak bandwidth: 64 KiB unary gRPC over TLS

2026-12-30 UTC | [Azure MANA environment](../README.md) | [Setup failures](#setup-failures) | [Port events](#port-events-and-tail-latency) | [Reproduction](#reproduction)

**Reference `rsocket-busy` led at 19.008 Gbit/s** with two workers,
24 connections and depth four. Its median was 3.01 times independently
tuned TCP and 28.76% above the fastest Rust implementation, `rrsocket-fd`.
The winning reference load also led the [earlier search](../archive/2026-12-29/grpc-peak-bandwidth.md)
at 18.965 Gbit/s. This time, confirmation followed a failed discovery
attempt and a long pause. These were not paired comparisons.

## Best confirmed loads

All 18 flavors completed confirmation. Workers are per endpoint,
connections are totals and depth is concurrent RPCs per connection.
Each metric is a separate median of three fresh runs at the winning
load. The range spans those three payload rates; p99 is client latency.
Several winners reached a grid boundary. These are best tested loads,
not hardware limits. See [matched bandwidth](matched-bandwidth.md)
for the same load across flavors.

Count the 65,536-byte Greeter request name **once** per completed RPC:
`Gbit/s = RPC/s * 65536 * 8 / 1e9`. The 65,542-byte reply string,
protobuf, HTTP/2 and TLS overhead are excluded. This is not wire speed.
CPU is client process seconds per GiB of request payload
(`cpu_seconds * 16384 / completed_RPCs`).

| Flavor | Workers | Connections | Depth | Gbit/s | Min-max Gbit/s | RPC/s | p99 us | CPU s/GiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `rsocket-busy` | 2 | 24 | 4 | 19.008 | 18.759-19.139 | 36,254 | 5,551 | 0.840 |
| `rrsocket-fd` | 2 | 16 | 4 | 14.762 | 14.685-14.998 | 28,157 | 4,727 | 1.139 |
| `rsocket` | 2 | 20 | 4 | 14.542 | 14.482-14.819 | 27,737 | 6,463 | 1.134 |
| `rdma-read` | 2 | 15 | 4 | 14.234 | 14.151-14.466 | 27,149 | 4,159 | 1.170 |
| `rdma-read-fd` | 2 | 16 | 4 | 13.273 | 12.951-13.383 | 25,317 | 4,971 | 1.254 |
| `fabric-read-busy` | 2 | 32 | 3 | 12.398 | 10.525-12.853 | 23,647 | 8,607 | 1.375 |
| `fabric-read` | 2 | 32 | 3 | 11.365 | 11.131-11.366 | 21,676 | 8,199 | 1.488 |
| `rrsocket` | 2 | 5 | 6 | 10.190 | 9.115-10.511 | 19,436 | 2,861 | 1.494 |
| `dpdk` | 2 | 28 | 4 | 9.816 | 9.558-9.883 | 18,723 | 8,207 | 1.736 |
| `rdma-read-busy` | 2 | 7 | 4 | 9.698 | 9.545-9.900 | 18,497 | 2,781 | 1.667 |
| `dpdk-adaptive` | 2 | 28 | 4 | 9.687 | 9.311-9.729 | 18,476 | 8,127 | 1.704 |
| `fabric-send` | 2 | 8 | 4 | 7.024 | 6.564-7.058 | 13,397 | 4,063 | 2.121 |
| `rdma-send-busy` | 1 | 8 | 4 | 6.619 | 6.469-7.125 | 12,625 | 3,737 | 1.298 |
| `fabric-send-busy` | 2 | 8 | 4 | 6.541 | 6.180-6.687 | 12,476 | 4,387 | 2.613 |
| `tcp` | 2 | 10 | 8 | 6.314 | 6.302-6.332 | 12,043 | 11,895 | 2.553 |
| `rdma-send-fd` | 1 | 8 | 4 | 6.304 | 6.131-6.314 | 12,024 | 4,143 | 1.344 |
| `rdma-send` | 1 | 8 | 3 | 5.337 | 5.277-5.726 | 10,180 | 2,799 | 1.226 |
| `rrsocket-busy` | 1 | 2 | 6 | 4.467 | 4.360-4.566 | 8,520 | 2,457 | 1.923 |

- At the same two-worker, 16-connection, depth-four load, Rust
  `rrsocket-fd` beat native `rdma-read-fd` by 11.22%. Their confirmation
  ranges did not overlap. Native shared FD reached its 15-connection
  CQ limit and beat native dedicated FD's best rate by 7.24%.
- Both DPDK modes chose 28 connections at depth four. Their ranges
  overlapped. Neither repeated its lead from the [64-byte RPC search](grpc-peak-throughput.md).
- Both libfabric read-ring modes chose 32 connections at depth three.
  Busy polling had a higher median but also a wider range and higher p99.

## Setup failures

The controller stopped twice. Each failure was preserved, both hosts
returned to idle and the failed load was retried once after fresh health
checks. The retries used the original grids, timing and binaries.

| Attempt | Flavor | Workers / connections / depth | Failure | Exact retry |
|---:|---|---|---|---|
| 33 | `rdma-read` | 2 / 15 / 8 | Server WC 12, vendor `0x1c6`; client reported connection closed during ring setup | 25,117 RPCs |
| 346 | `rsocket-busy` | 2 / 32 / 6 | Server I/O error; both endpoints exited unsuccessfully | 34,418 RPCs |

Neither failed attempt produced a measurement. Each recorded one client
CM request retry, nine server and eight client requester timeouts, one
server retry exhaustion and one server fatal error. The client monitor
showed about five seconds between increases in ready-to-use counts in
both cases. Five connections reached that stage in the first failure
and all 32 in the second. This resembles the
[MANA setup retry investigation](../investigations/setup-retries.md#recognizing-the-issue),
but the port counters do not establish source-port reuse or a common
cause. No per-connection work completion status was available for the
reference failure.

The second stop lasted about 7 h 36 min. The first 11 reference busy
discovery probes ran before that pause. The remaining discovery probe,
refinements and all six reference busy confirmations ran afterward.
Neither failed load was a winning load.

## Port events and tail latency

Of 100 accepted SEND/RECV trials, 45 recorded receiver-not-ready (RNR)
events. All 18 trials with a maximum RPC latency of at least 100 ms
were in this group, including 12 confirmation trials. As in the
[matched 64 KiB study](matched-bandwidth.md#port-events-and-tail-latency),
p99 alone misses these delays. The largest measured RPC latency was
1.317 s during `rdma-send` discovery.

| Flavor | RNR trials / 20 | Requester RNR | Responder RNR | Requester timeouts | Trials with max >= 100 ms |
|---|---:|---:|---:|---:|---:|
| `rdma-send` | 7 | 37 | 37 | 0 | 4 |
| `rdma-send-busy` | 6 | 22 | 22 | 0 | 4 |
| `rdma-send-fd` | 10 | 53 | 53 | 0 | 8 |
| `fabric-send` | 12 | 735 | 735 | 0 | 0 |
| `fabric-send-busy` | 10 | 743 | 748 | 5 | 2 |

The table sums whole-trial port observations across both hosts and all
accepted stages. Requester and responder counts can describe the same
event; do not add them. The five timeouts occurred on the client during
two `fabric-send-busy` confirmations. No accepted trial showed retry
exhaustion, fatal errors, general hardware errors, out-of-sequence events
or duplicate requests. The counters do not link an event to a specific RPC.

## Validation

- 356 attempts yielded 204 accepted discovery probes, 42 refinements,
  108 fresh confirmations and two failures. The 354 accepted measurements
  completed 13,247,495 RPCs with zero client request errors. All 18
  completed searches reproduced both CSVs and the Markdown report byte
  for byte on offline replay.
- All 8,512 standard MANA readings from 304 accepted verbs trials and
  56 from the two failed attempts matched independent snapshots.
  Successful RPCs do not establish TLS `close_notify`.
- All 29 DPDK trials showed bidirectional VF traffic. Clients split
  connections evenly across two queues; 19 uneven server splits were
  retained. Both NICs returned to Linux after every handoff. Minimum
  eligible 4 MiB block counts were 118 server and eight client at the
  [four-block gate](latency.md#reproduction). No compaction was needed.
- Both hosts ended with unchanged boot IDs, zero kernel taint, 128 free
  2 MiB hugepages, unchanged aggregate RDMA resources and installed hashes.
  Temporary endpoints were removed.

## Reproduction

The [UK South pair](../README.md#test-environment) used `Standard_F2als_v7`
with two physical cores per VM, Ubuntu 26.04.1 LTS and kernel
`7.0.0-1024-azure`. Verbs used `roceP30832p0s0/1` with the private MANA
CQ rearm backport. Only reference rsocket used patched librdmacm. TCP
and DPDK used the secondary NIC. XDP remained
[excluded](../README.md#af_xdp-kernel-warning).

The [six endpoint hashes, providers and ring settings](latency.md#reproduction)
were unchanged: controller `d409bea`, local native `4213865` rather than
the parent pin, libfabric-io `088603f` and dpdk-net `6c8cfe0`. Native
read-ring retained 128 KiB and 4 KiB WRITEs. At depth `d`, SEND/RECV
used 64 KiB slots with `d + 1` sends and `max(2*d, 8)` receives plus
three client or two server control slots.

The [peak controller](../../../../README.md#peak-discovery) used unpaced
traffic. Discovery and refinement used 1 s warmup and 1 s measurement.
Refinement tested adjacent integer midpoints on one axis at a time at
the fastest probe's worker count. The two fastest distinct probes each
advanced to three new runs (2 s warmup, 5 s measurement). Only those
confirmation medians determined rank.

Equivalent example; substitute each flavor and its axes below. Omit
`--mana-counters` for TCP and DPDK. DPDK used `--threads 2` only because
of [earlier one-worker stalls](../archive/2026-12-29/grpc-peak-bandwidth.md#validation-and-interruptions).
The command alone does not implement the extra health and handoff checks.

```sh
just bench peak --workload grpc --payload 65536 --threads 1,2 --flavor rdma-read \
    --connections 4,15 --in-flight 2,4,8 --mana-counters
```

| Flavors in search order | Total connections | Depth per connection |
|---|---|---|
| `tcp` | 8,12,16 | 4,8 |
| `rdma-read` | 4,15 | 2,4,8 |
| `rdma-read-busy` | 2,7 | 2,4,8 |
| `rdma-read-fd`, `fabric-read`, `fabric-read-busy` | 8,16,32 | 2,4 |
| `rdma-send`, `rdma-send-busy`, `rdma-send-fd`, `fabric-send`, `fabric-send-busy` | 2,8 | 1,2,4 |
| `rrsocket-fd` | 8,16,32 | 2,4 |
| `rrsocket` | 2,5 | 2,4,8 |
| `rrsocket-busy` | 1,2 | 2,4,8 |
| `dpdk`, `dpdk-adaptive` | 16,24,32 | 2,4 |
| `rsocket`, `rsocket-busy` | 16,24,32 | 4,6 |
