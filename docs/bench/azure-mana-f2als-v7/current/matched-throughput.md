# Matched throughput: 64-byte echo and TLS gRPC

2026-12-29 to 2026-12-30 UTC | [Azure MANA environment](../README.md) | [Depth 4](#depth-4) | [Depth 32](#depth-32) | [Reproduction](#reproduction)

**All 216 trials completed across 18 flavors.** The clearest result was
TLS gRPC at depth 32: `fabric-read-busy` led all three rounds. Its slowest
run (166,713 RPC/s) exceeded the fastest run of any other flavor (156,775
for `rrsocket-busy`). The echo leader changed every round at both depths.

| Workload | Depth | Highest median throughput | Ops/s | p99 (us) |
|---|---:|---|---:|---:|
| Echo | 4 | `fabric-send-busy` | 28,895 | 319 |
| Echo | 32 | `rrsocket-busy` | 208,172 | 341 |
| TLS gRPC | 4 | `fabric-read` | 24,423 | 378 |
| TLS gRPC | 32 | `fabric-read-busy` | 182,523 | 479 |

## Rsocket versus native read-ring

`rsocket` is the librdmacm reference; `rrsocket` is the independent Rust
implementation. At depth 32:

- **Echo:** The reference busy poller delivered 184,352 echoes/s versus
  187,442 for `rdma-read-busy` (-1.65%). Both measured 374 us p99.
  The reference won two rounds, but native had a much faster first
  round. The [earlier 4.30% reference lead](../archive/2026-12-29/matched-depth32.md)
  did not repeat. Rust `rrsocket-busy` had the highest median, but not
  the highest rate in any individual round.
- **TLS gRPC:** The reference busy poller beat native busy polling in
  all three rounds, 146,485 versus 121,006 RPC/s by median (+21.06%).
  Its p99 was 581 versus 736 us. Native shared FD (`rdma-read`) reached
  141,124 RPC/s, 16.63% above native busy polling with 25.27% less
  client CPU time per RPC.

These are fresh samples. The earlier depth-32 comparison used the same
endpoint binaries but only 1 s warmup and 3 s measurement. The
[earlier depth-4 study](../archive/2026-12-29/matched-flavors.md) also
used older native and libfabric builds. No samples were pooled.

## Reading the tables

Both endpoints used two workers and two total connections. Depth is the
configured maximum per connection: outstanding 64-byte echoes or concurrent
unary Greeter RPCs with a 64-byte name over TLS. Runs were unpaced with
2 s warmup and 5 s measurement. Each cell is the median of three run-level
values. Rows are ordered by echo throughput. Latency is client p99 in us;
CPU is client us/op at the achieved rate, excluding server CPU and handoff.
The `tcp` rows are the same-load kernel TCP references. These are neither
peak searches nor fixed-rate efficiency measurements.

`dpdk-adaptive` used the least client CPU per operation at all four loads.
At depth 32 it used 93.7% less CPU per echo and 70.6% less per RPC than
continuous DPDK polling, with 3.1% and 3.7% lower throughput respectively.

## Depth 4

| Flavor | Echoes/s | Echo p99 | Echo CPU | RPC/s | RPC p99 | RPC CPU |
|---|---:|---:|---:|---:|---:|---:|
| `fabric-send-busy` | 28,895 | 319 | 68.87 | 20,243 | 507 | 98.21 |
| `fabric-read` | 27,400 | 344 | 9.81 | 24,423 | 378 | 28.50 |
| `fabric-read-busy` | 26,962 | 319 | 73.81 | 22,187 | 423 | 89.60 |
| `rrsocket-busy` | 26,144 | 336 | 72.98 | 22,714 | 387 | 83.03 |
| `rdma-read` | 25,855 | 361 | 6.03 | 22,139 | 409 | 21.32 |
| `rsocket-busy` | 25,653 | 320 | 60.66 | 23,116 | 397 | 68.87 |
| `rdma-read-busy` | 25,576 | 335 | 73.98 | 22,149 | 401 | 85.42 |
| `rrsocket-fd` | 25,308 | 346 | 6.16 | 21,026 | 452 | 21.52 |
| `dpdk` | 24,966 | 363 | 79.63 | 22,275 | 392 | 89.25 |
| `rdma-send-fd` | 24,898 | 374 | 9.00 | 17,287 | 668 | 38.12 |
| `rdma-send` | 24,618 | 342 | 8.86 | 16,757 | 637 | 35.81 |
| `rdma-send-busy` | 24,451 | 354 | 78.25 | 17,519 | 611 | 109.14 |
| `fabric-send` | 23,737 | 361 | 13.23 | 16,362 | 645 | 40.28 |
| `rdma-read-fd` | 23,720 | 372 | 6.32 | 20,082 | 450 | 20.86 |
| `dpdk-adaptive` | 23,350 | 367 | 3.25 | 20,834 | 424 | 8.16 |
| `tcp` | 21,968 | 383 | 6.12 | 19,024 | 505 | 28.24 |
| `rrsocket` | 21,521 | 396 | 5.92 | 21,285 | 446 | 22.23 |
| `rsocket` | 21,292 | 400 | 7.96 | 19,139 | 487 | 21.54 |

## Depth 32

| Flavor | Echoes/s | Echo p99 | Echo CPU | RPC/s | RPC p99 | RPC CPU |
|---|---:|---:|---:|---:|---:|---:|
| `rrsocket-busy` | 208,172 | 341 | 8.90 | 154,106 | 605 | 12.68 |
| `fabric-send-busy` | 204,287 | 338 | 9.74 | 103,892 | 705 | 19.17 |
| `fabric-read-busy` | 200,903 | 353 | 9.92 | 182,523 | 479 | 10.89 |
| `rdma-send-fd` | 199,736 | 347 | 4.46 | 142,409 | 648 | 12.05 |
| `rsocket` | 195,859 | 355 | 2.25 | 118,863 | 933 | 12.67 |
| `fabric-send` | 194,739 | 368 | 7.35 | 111,833 | 811 | 13.55 |
| `dpdk` | 193,515 | 356 | 10.28 | 107,501 | 637 | 18.46 |
| `rrsocket` | 193,128 | 389 | 3.10 | 143,319 | 630 | 11.85 |
| `rdma-read-fd` | 193,015 | 388 | 3.25 | 137,973 | 690 | 12.06 |
| `rdma-send-busy` | 187,724 | 358 | 9.51 | 134,214 | 731 | 14.39 |
| `dpdk-adaptive` | 187,610 | 376 | 0.65 | 103,507 | 657 | 5.43 |
| `rdma-read-busy` | 187,442 | 374 | 9.77 | 121,006 | 736 | 15.76 |
| `rsocket-busy` | 184,352 | 374 | 8.39 | 146,485 | 581 | 12.41 |
| `rrsocket-fd` | 181,963 | 389 | 3.12 | 139,505 | 670 | 12.37 |
| `rdma-send` | 180,764 | 379 | 4.41 | 144,265 | 642 | 11.68 |
| `fabric-read` | 178,526 | 389 | 5.52 | 140,642 | 671 | 12.43 |
| `rdma-read` | 177,959 | 390 | 3.23 | 141,124 | 649 | 11.78 |
| `tcp` | 156,110 | 456 | 6.26 | 101,413 | 1,032 | 16.33 |

## Validation

- 58,463,465 echoes and 41,278,010 RPCs completed with zero client
  request errors. No trials were deferred, retried or replaced. Offline
  replay reproduced the CSV and Markdown reports for all three archives
  byte for byte.
- Across 180 verbs trials, all 5,040 MANA port readings matched independent
  snapshots. No counter increments were observed. Both hosts finished
  with unchanged aggregate RDMA resources, boot IDs and installed hashes.
  Temporary endpoints were removed.
- TCP servers logged ten peer resets in five echo trials. The raw TCP
  client stops reading at cutoff without a drain. Echo diagnostics were
  off, so actual per-connection depth and reply gaps were not measured.
  Successful RPCs do not establish TLS `close_notify`.
- All 24 DPDK trials had bidirectional VF traffic. Each client queue
  handled one connection. Both connections landed on server queue 1 in
  the first adaptive depth-4 echo trial (22,438 echoes/s); the other
  two trials reached 23,362 and 23,350. The first result was retained.
  All 23 other trials split the two server connections evenly.
- Both NICs returned to Linux after each handoff. The controller checked
  for at least four eligible 4 MiB blocks per host before every DPDK
  launch using the [same eligibility rule as the latency study](latency.md#reproduction).
  Minima were 146 on the server and 15 on the client. Neither host
  required compaction.

## Reproduction

The [UK South pair](../README.md#test-environment) ran Ubuntu 26.04.1 LTS
on `Standard_F2als_v7`, kernel `7.0.0-1024-azure`, with two physical cores
and 128 reserved 2 MiB hugepages per host. Verbs used `roceP30832p0s0/1`
and the private MANA CQ rearm backport; only reference rsocket loaded the
patched librdmacm. TCP and DPDK used the secondary NIC. XDP remained
[excluded](../README.md#af_xdp-kernel-warning).

The controller, six endpoint hashes, providers and ring settings matched
the [latency study](latency.md#reproduction): controller `d409bea`, local
native `4213865` rather than the parent pin, libfabric-io `088603f` and
dpdk-net `6c8cfe0`. DPDK used two queues per endpoint. Equivalent grids:

```sh
verbs=rsocket,rsocket-busy,rdma-read,rdma-read-fd,rdma-read-busy,rdma-send,rdma-send-fd,rdma-send-busy,rrsocket,rrsocket-fd,rrsocket-busy,fabric-read,fabric-read-busy,fabric-send,fabric-send-busy
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4,32 --threads 2 --warmup 2 --duration 5 \
    --repeats 3 --flavor "$verbs" --mana-counters
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4,32 --threads 2 --warmup 2 --duration 5 \
    --repeats 3 --flavor tcp
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4,32 --threads 2 --warmup 2 --duration 5 \
    --repeats 3 --flavor dpdk,dpdk-adaptive
```

The commands do not implement the extra block checks or interleaving.
Blocks A/B/C/D were echo 4, gRPC 32, echo 32 and gRPC 4. In that order,
one Python `Random(20261229)` generator shuffled a fresh copy of the
18 non-XDP flavors in declaration order for each block. Block orders
were ABCD, CDAB and DCBA. Each block's flavor order rotated left by six
positions per subsequent round.
