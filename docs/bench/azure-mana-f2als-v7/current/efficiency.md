# Fixed-rate client CPU efficiency: 64-byte echo and TLS gRPC

2026-12-30 UTC | [Azure MANA environment](../README.md) | [Echo](#echo) | [TLS gRPC](#tls-grpc) | [Reproduction](#reproduction)

**Kernel TCP used the least client CPU per echo and adaptive DPDK used
the least per RPC at both rates.** All 216 trials sustained the offered
load. The largest deviation was 0.028%, well inside the runner's +/-5%
criterion.

- At 10,000 echoes/s, TCP used 0.062 cores and had a p99 of 1,901 us.
  Native shared FD read-ring (`rdma-read`) used 0.080 cores but cut
  p99 to 721 us. Busy-poll SEND/RECV (`rdma-send-busy`) reached 587 us
  at the cost of a full core.
- At 10,000 RPC/s, `dpdk-adaptive` used 50.48% less CPU per RPC than
  TCP, with a similar p99 (2,191 vs 2,261 us). Even its most expensive
  repeat (10.398 us/op) cost less than the cheapest repeat of any other
  flavor (13.399 for `rdma-read-fd`).
- At 5,000 RPC/s, adaptive DPDK saved 38.89% versus TCP by median. It
  led two rounds and tied `rdma-send` at 14.400 us/op in the third.
  The echo results varied more: TCP had the lowest median CPU cost at
  both rates but led only one round at 5,000 and two at 10,000.

## Method and achieved rates

One worker per endpoint, two total connections, depth four per connection.
The aggregate target was split evenly between connections. Each trial
used 2 s warmup and 5 s measurement. Echo payloads and unary Greeter
request names were 64 bytes. The [previous echo](../archive/2026-12-29/efficiency.md)
and [gRPC](../archive/2026-12-29/grpc-efficiency.md) studies used 16
connections, not two. Two fit the shared completion queues of all 18
flavors. Results are not pooled across studies.

| Workload | Target ops/s | Achieved ops/s across all 54 runs | Within +/-5% |
|---|---:|---:|---:|
| Echo | 5,000 | 4,999.0-5,001.0 | 54/54 |
| Echo | 10,000 | 9,998.4-10,000.4 | 54/54 |
| TLS gRPC | 5,000 | 4,998.8-5,000.8 | 54/54 |
| TLS gRPC | 10,000 | 9,997.2-10,002.8 | 54/54 |

Tables show independent medians of three runs, ordered by unrounded
10k CPU cost. **CPU** is client process microseconds per completed
operation, **cores** is client CPU seconds divided by five, and **p99**
is client latency in microseconds from scheduled issue time, including
dispatch delay. Percentiles are not pooled. One 10 ms CPU accounting
tick corresponds to about 0.4 us/op at 5k or 0.2 us/op at 10k; smaller
differences should not be treated as meaningful wins.

The reference is kernel TCP at the same target and workload. CPU excludes
the server and NIC handoff. These are end-to-end comparisons: DPDK uses
queue-local Hyper HTTP/2 connections for TLS gRPC, while the other clients
use Tonic channels. TCP and DPDK also use a different NIC from verbs.

## Echo

| Flavor | 5k CPU | 5k cores | 5k p99 | 10k CPU | 10k cores | 10k p99 |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 7.201 | 0.036 | 1,961 | 6.201 | 0.062 | 1,901 |
| `dpdk-adaptive` | 10.000 | 0.050 | 1,505 | 7.600 | 0.076 | 786 |
| `rdma-read` | 9.200 | 0.046 | 1,789 | 8.000 | 0.080 | 721 |
| `rdma-send` | 8.399 | 0.042 | 1,771 | 8.200 | 0.082 | 644 |
| `rrsocket` | 9.200 | 0.046 | 1,832 | 8.400 | 0.084 | 728 |
| `fabric-read` | 9.600 | 0.048 | 1,681 | 8.400 | 0.084 | 709 |
| `rdma-send-fd` | 10.400 | 0.052 | 1,566 | 9.000 | 0.090 | 745 |
| `rrsocket-fd` | 10.400 | 0.052 | 1,745 | 9.000 | 0.090 | 656 |
| `rdma-read-fd` | 10.000 | 0.050 | 1,825 | 9.000 | 0.090 | 748 |
| `fabric-send` | 10.400 | 0.052 | 1,729 | 9.200 | 0.092 | 674 |
| `rsocket` | 27.598 | 0.138 | 1,642 | 16.800 | 0.168 | 761 |
| `dpdk` | 199.600 | 0.998 | 1,158 | 99.800 | 0.998 | 715 |
| `fabric-send-busy` | 200.000 | 1.000 | 943 | 99.800 | 0.998 | 593 |
| `fabric-read-busy` | 200.000 | 1.000 | 1,060 | 99.802 | 0.998 | 645 |
| `rsocket-busy` | 129.600 | 0.648 | 1,694 | 100.000 | 1.000 | 612 |
| `rdma-send-busy` | 200.400 | 1.002 | 945 | 100.000 | 1.000 | 587 |
| `rdma-read-busy` | 200.000 | 1.000 | 974 | 100.002 | 1.000 | 622 |
| `rrsocket-busy` | 200.000 | 1.000 | 1,227 | 100.004 | 1.000 | 592 |

## TLS gRPC

| Flavor | 5k CPU | 5k cores | 5k p99 | 10k CPU | 10k cores | 10k p99 |
|---|---:|---:|---:|---:|---:|---:|
| `dpdk-adaptive` | 13.200 | 0.066 | 2,133 | 10.200 | 0.102 | 2,191 |
| `rrsocket-fd` | 18.400 | 0.092 | 1,942 | 14.001 | 0.140 | 2,189 |
| `rdma-read-fd` | 17.599 | 0.088 | 1,953 | 14.198 | 0.142 | 2,155 |
| `rdma-read` | 18.000 | 0.090 | 1,951 | 14.199 | 0.142 | 2,195 |
| `rrsocket` | 18.000 | 0.090 | 2,037 | 14.200 | 0.142 | 2,223 |
| `rdma-send-fd` | 16.800 | 0.084 | 1,886 | 15.201 | 0.152 | 2,139 |
| `rdma-send` | 17.999 | 0.090 | 1,934 | 15.803 | 0.158 | 2,165 |
| `fabric-read` | 18.800 | 0.094 | 2,053 | 16.000 | 0.160 | 2,213 |
| `fabric-send` | 21.597 | 0.108 | 2,039 | 16.797 | 0.168 | 2,153 |
| `tcp` | 21.600 | 0.108 | 2,079 | 20.596 | 0.206 | 2,261 |
| `rsocket` | 29.600 | 0.148 | 2,157 | 24.999 | 0.250 | 2,173 |
| `rdma-send-busy` | 200.000 | 1.000 | 1,338 | 99.800 | 0.998 | 1,363 |
| `fabric-send-busy` | 200.000 | 1.000 | 1,286 | 99.994 | 1.000 | 1,378 |
| `fabric-read-busy` | 200.000 | 1.000 | 1,423 | 99.996 | 1.000 | 1,357 |
| `rsocket-busy` | 200.000 | 1.000 | 1,272 | 100.000 | 1.000 | 1,350 |
| `dpdk` | 200.000 | 1.000 | 1,329 | 100.000 | 1.000 | 1,290 |
| `rdma-read-busy` | 200.000 | 1.000 | 1,199 | 100.000 | 1.000 | 1,373 |
| `rrsocket-busy` | 200.000 | 1.000 | 1,342 | 100.000 | 1.000 | 1,282 |

## Validation

- All 216 attempts ran in the planned order without deferral or replacement.
  Clients recorded 4,049,989 echoes and 4,050,049 RPCs with zero errors.
  Offline replay reproduced all three CSV and Markdown reports byte for byte.
- All 5,040 MANA readings across 180 verbs trials matched independent
  snapshots. No hardware counter increments were observed. The
  [64 KiB SEND/RECV tail delays](matched-bandwidth.md#port-events-and-tail-latency)
  did not appear at these smaller paced loads: the largest measured
  latency across all 216 runs was 3,601 us.
- The TCP server logged two peer resets in the second 5k echo trial.
  Raw TCP clients stop reading at cutoff without a drain. Echo diagnostics
  were off; depth is configured, not independently observed. Successful
  RPCs do not establish TLS `close_notify`.
- All 24 DPDK trials used one queue carrying both connections on each
  host and showed bidirectional VF traffic. Both NICs returned to Linux
  after each handoff. Minimum eligible 4 MiB block counts were 146 server
  and 14 client under the [four-block gate](latency.md#reproduction).
  Neither host needed compaction. Both ended with unchanged boot IDs,
  kernel taint, aggregate RDMA resources and installed hashes, 128 free
  2 MiB hugepages and no temporary endpoints.

## Reproduction

The [UK South pair](../README.md#test-environment) ran Ubuntu 26.04.1 LTS
on `Standard_F2als_v7`, kernel `7.0.0-1024-azure`, with two physical cores
per host. Verbs used `roceP30832p0s0/1` and the private MANA CQ rearm
backport. Only reference rsocket used the patched librdmacm. TCP and
DPDK used the secondary NIC. XDP remained
[excluded](../README.md#af_xdp-kernel-warning).

The [six endpoint hashes, providers and ring settings](latency.md#reproduction)
were unchanged: controller `d409bea`, local native `4213865` rather than
the parent pin, libfabric-io `088603f` and dpdk-net `6c8cfe0`. Native and
libfabric SEND/RECV reserved five sends and 11 client or 10 server
receives per connection, including control slots.

```sh
verbs=rsocket,rsocket-busy,rdma-read,rdma-read-fd,rdma-read-busy,rdma-send,rdma-send-fd,rdma-send-busy,rrsocket,rrsocket-fd,rrsocket-busy,fabric-read,fabric-read-busy,fabric-send,fabric-send-busy
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4 --threads 1 --rate 5000,10000 --warmup 2 \
    --duration 5 --repeats 3 --flavor "$verbs" --mana-counters
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4 --threads 1 --rate 5000,10000 --warmup 2 \
    --duration 5 --repeats 3 --flavor tcp
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4 --threads 1 --rate 5000,10000 --warmup 2 \
    --duration 5 --repeats 3 --flavor dpdk,dpdk-adaptive
```

These commands describe the grids, not the extra block checks or
interleaving. Blocks A/B/C/D were echo 5k, gRPC 10k, echo 10k and
gRPC 5k. In that order, one Python `Random(20261230)` generator shuffled
a fresh copy of the 18 non-XDP flavors in declaration order for each
block. The rounds ran ABCD, CDAB and DCBA, rotating each block's flavor
order left by six positions per subsequent round.
