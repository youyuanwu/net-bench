# Matched bandwidth: 64 KiB echo and TLS gRPC

2026-12-30 UTC | [Azure MANA environment](../README.md) | [Echo](#echo) | [TLS gRPC](#tls-grpc) | [Port events](#port-events-and-tail-latency) | [Reproduction](#reproduction)

**Native SEND/RECV led echo, but rsocket led TLS gRPC.** All five
SEND/RECV flavors beat kernel TCP on median echo bandwidth. All five
rsocket flavors beat TCP on TLS gRPC. These were matched loads, not
per-flavor peak searches.

- **Echo:** `rdma-send-fd` delivered 10.555 Gbit/s, 64.35% above TCP,
  with the lowest median p99 and client CPU seconds/GiB. It won two
  rounds; `fabric-send-busy` won the third.
- **TLS gRPC:** `rsocket-busy` delivered 4.576 Gbit/s, 41.95% above TCP.
  Its slowest run (4.554 Gbit/s) exceeded the fastest run of any other
  flavor (4.521 for `rrsocket-busy`). Native shared FD read-ring
  (`rdma-read`) had the lowest client CPU seconds/GiB.
- **Rsocket versus native read-ring:** With busy polling, reference
  `rsocket` beat native read-ring by 64.64% on echo and 53.71% on gRPC.
  Independent Rust `rrsocket` led native by 53.34% and 39.35% respectively.
  Both beat native in every corresponding round on both workloads.

## Reading the tables

Two workers per endpoint, two total connections and depth four per
connection. Each trial was unpaced with 2 s warmup and 5 s measurement.
Rows are ranked by median request payload bandwidth. Each metric is the
median of three run-level values; min-max spans the three bandwidths.
Percentages use unrounded medians and the `tcp` row of the same workload
is the kernel TCP reference. The [earlier matched study](../archive/2026-12-29/matched.md#64-kib-requests)
used 1 s warmup, 3 s measurement and fewer flavors. No samples were pooled.

Gbit/s counts 65,536 bytes once per operation (`ops/s * 65536 * 8 / 1e9`).
For gRPC this is the unary Greeter request name. Replies, framing and TLS
overhead are excluded; these are not wire rates. CPU is client process
seconds divided by request GiB at the achieved rate, excluding server CPU
and NIC handoff. Client p99 is in microseconds. Echo counts measured
requests completed by cutoff; unpaced gRPC includes completions after
cutoff for requests issued in the measurement window.

## Echo

| Flavor | Gbit/s | Min-max Gbit/s | Echoes/s | p99 us | CPU s/GiB |
|---|---:|---:|---:|---:|---:|
| `rdma-send-fd` | 10.555 | 10.527-11.300 | 20,132 | 493 | 0.268 |
| `rdma-send-busy` | 10.455 | 9.277-10.567 | 19,942 | 514 | 1.587 |
| `fabric-send-busy` | 9.469 | 8.730-11.796 | 18,060 | 508 | 1.805 |
| `fabric-send` | 9.402 | 8.988-9.583 | 17,933 | 539 | 0.382 |
| `rdma-send` | 9.402 | 9.012-9.507 | 17,932 | 529 | 0.276 |
| `tcp` | 6.422 | 6.298-6.432 | 12,250 | 904 | 0.884 |
| `rsocket-busy` | 4.978 | 4.885-5.033 | 9,495 | 511 | 2.650 |
| `rsocket` | 4.943 | 4.572-5.390 | 9,428 | 538 | 1.338 |
| `rrsocket` | 4.721 | 4.433-4.783 | 9,005 | 541 | 1.044 |
| `rrsocket-fd` | 4.647 | 4.435-4.739 | 8,864 | 542 | 1.068 |
| `rrsocket-busy` | 4.637 | 4.442-5.001 | 8,844 | 520 | 3.431 |
| `dpdk` | 3.152 | 3.144-3.171 | 6,013 | 810 | 5.391 |
| `rdma-read-fd` | 3.099 | 2.954-3.207 | 5,912 | 1,513 | 1.345 |
| `rdma-read` | 3.066 | 3.036-3.677 | 5,848 | 1,418 | 1.289 |
| `rdma-read-busy` | 3.024 | 3.016-3.898 | 5,767 | 1,318 | 5.352 |
| `dpdk-adaptive` | 3.016 | 3.003-3.018 | 5,752 | 879 | 2.807 |
| `fabric-read-busy` | 1.856 | 1.786-1.948 | 3,539 | 1,484 | 9.212 |
| `fabric-read` | 1.723 | 1.581-1.810 | 3,286 | 1,622 | 2.433 |

## TLS gRPC

| Flavor | Gbit/s | Min-max Gbit/s | RPC/s | p99 us | CPU s/GiB |
|---|---:|---:|---:|---:|---:|
| `rsocket-busy` | 4.576 | 4.554-4.645 | 8,729 | 1,354 | 2.755 |
| `rrsocket-fd` | 4.277 | 3.768-4.418 | 8,158 | 1,780 | 2.627 |
| `rrsocket-busy` | 4.149 | 4.112-4.521 | 7,913 | 1,399 | 3.886 |
| `rrsocket` | 3.991 | 3.916-4.056 | 7,612 | 1,814 | 2.600 |
| `rsocket` | 3.824 | 3.668-4.036 | 7,295 | 2,117 | 2.839 |
| `tcp` | 3.224 | 3.200-3.354 | 6,149 | 2,083 | 3.053 |
| `rdma-read-busy` | 2.977 | 2.948-3.124 | 5,679 | 2,497 | 5.424 |
| `rdma-read` | 2.738 | 2.635-3.130 | 5,221 | 2,743 | 2.517 |
| `rdma-read-fd` | 2.698 | 2.695-2.702 | 5,146 | 2,783 | 2.553 |
| `fabric-read-busy` | 1.999 | 1.989-2.016 | 3,812 | 3,473 | 8.544 |
| `fabric-send-busy` | 1.779 | 1.682-1.818 | 3,393 | 3,609 | 9.609 |
| `fabric-send` | 1.593 | 1.558-1.678 | 3,038 | 3,883 | 3.655 |
| `fabric-read` | 1.586 | 1.566-1.788 | 3,026 | 4,787 | 3.690 |
| `rdma-send-busy` | 1.438 | 1.063-1.632 | 2,742 | 3,593 | 11.399 |
| `rdma-send` | 1.429 | 1.274-1.679 | 2,726 | 3,605 | 3.017 |
| `dpdk` | 1.363 | 1.363-1.364 | 2,600 | 4,219 | 12.527 |
| `dpdk-adaptive` | 1.262 | 1.262-1.262 | 2,406 | 4,511 | 3.867 |
| `rdma-send-fd` | 1.094 | 1.031-1.111 | 2,087 | 3,675 | 3.277 |

## Port events and tail latency

**All nine native SEND/RECV gRPC trials had maximum RPC latencies of
659-666 ms**, despite run-level p99s below 4 ms. All 15 SEND/RECV gRPC
trials showed receiver-not-ready (RNR) increments. No other verbs trial
showed RNR or requester timeouts. The table sums each counter separately
across both ports and three trials. The last column lists each trial's
maximum RPC latency in round order.

| Flavor | Requester RNR | Responder RNR | Requester timeouts | Max RPC ms by round |
|---|---:|---:|---:|---|
| `rdma-send` | 13 | 13 | 0 | 660.5 / 661.0 / 661.0 |
| `rdma-send-fd` | 18 | 18 | 0 | 660.5 / 666.1 / 660.5 |
| `rdma-send-busy` | 15 | 15 | 0 | 660.5 / 661.0 / 659.5 |
| `fabric-send` | 41 | 41 | 0 | 6.7 / 5.5 / 6.2 |
| `fabric-send-busy` | 125 | 127 | 2 | 552.4 / 6.0 / 5.8 |

The two requester timeouts were on the server in round one and the
client in round two. Neither exhausted retries. The counters span setup
through shutdown and are port-wide, not per RPC. The two sides' RNR
counts should not be added as distinct incidents. RNR alone did not
predict a long measured RPC, and these observations do not establish
what caused the delays.

## Validation

- All 108 scheduled attempts completed in order: 2,837,610 echoes and
  1,321,921 RPCs with zero client request errors. The controller paused
  after attempt 22 (`rdma-send` RNR) and 33 (`fabric-send-busy` timeout).
  Both had finished successfully. The original logs and samples were
  preserved, verified and included without rerunning either trial.
  Offline replay reproduced all three CSV and Markdown reports byte for byte.
- All 2,520 MANA readings from 90 verbs trials matched independent
  snapshots. No retry exhaustion, fatal errors or general hardware errors
  were observed. Aggregate RDMA resources, boot IDs, kernel taint and
  installed hashes were unchanged. Temporary endpoints were removed.
- TCP servers logged three peer resets in two echo trials. Raw TCP
  stops reading at cutoff without a drain. Echo diagnostics were off,
  so depth is configured, not independently observed. Successful RPCs
  do not establish TLS `close_notify`.
- All 12 DPDK trials showed bidirectional VF traffic and one connection
  per queue on both hosts. Both NICs returned to Linux after every handoff.
  The minimum eligible 4 MiB block counts were 146 server and 14 client
  using the [four-block gate](latency.md#reproduction). No compaction
  was needed.

## Reproduction

The [UK South pair](../README.md#test-environment) ran Ubuntu 26.04.1 LTS
on `Standard_F2als_v7`, kernel `7.0.0-1024-azure`, with two physical cores
and 128 reserved 2 MiB hugepages per host. Verbs used `roceP30832p0s0/1`
and the private MANA CQ rearm backport. Only reference rsocket used the
patched librdmacm. TCP and DPDK used the secondary NIC; DPDK used two
queues per endpoint. XDP remained [excluded](../README.md#af_xdp-kernel-warning).

The [latency study's six executable hashes, providers and ring settings](latency.md#reproduction)
were unchanged: controller `d409bea`, local native `4213865` rather than
the parent pin, libfabric-io `088603f` and dpdk-net `6c8cfe0`. Native
read-ring retained the 128 KiB default and 4 KiB WRITEs. Native and
libfabric SEND/RECV reserved five sends and 11 client or 10 server
receives per connection, including control slots.

```sh
verbs=rsocket,rsocket-busy,rdma-read,rdma-read-fd,rdma-read-busy,rdma-send,rdma-send-fd,rdma-send-busy,rrsocket,rrsocket-fd,rrsocket-busy,fabric-read,fabric-read-busy,fabric-send,fabric-send-busy
just bench sweep --profile standard --workload echo,grpc --payload 65536 \
    --connections 2 --in-flight 4 --threads 2 --warmup 2 --duration 5 \
    --repeats 3 --flavor "$verbs" --mana-counters
just bench sweep --profile standard --workload echo,grpc --payload 65536 \
    --connections 2 --in-flight 4 --threads 2 --warmup 2 --duration 5 \
    --repeats 3 --flavor tcp
just bench sweep --profile standard --workload echo,grpc --payload 65536 \
    --connections 2 --in-flight 4 --threads 2 --warmup 2 --duration 5 \
    --repeats 3 --flavor dpdk,dpdk-adaptive
```

These commands describe the grids, not the extra block checks or
interleaving. One Python `Random(20261230)` generator shuffled a fresh
copy of the 18 non-XDP flavors in declaration order for echo and then
gRPC. The rounds ran echo/gRPC, gRPC/echo and echo/gRPC, rotating each
workload's flavor order left by six positions per subsequent round.
