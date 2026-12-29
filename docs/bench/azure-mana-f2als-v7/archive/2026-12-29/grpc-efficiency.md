# Client CPU efficiency: fixed-rate unary gRPC over TLS

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md)

**Adaptive DPDK used the least client CPU per completed RPC at all four
rates.** At 30,000 RPC/s it used 0.260 cores, compared with 0.380 for
native RDMA SharedFd and 0.692 for kernel TCP. Adaptive DPDK and SharedFd
both had a median p99 of 2,471 us at that rate, versus 3,403 us for TCP.

## CPU cost at matched throughput

Median client CPU microseconds per completed RPC, **lower is better**.
All 72 runs were within 0.032% of their target. The reference for each
column is kernel TCP at that same target, not TCP at its peak rate.

| Flavor | 5,000 RPC/s | 10,000 RPC/s | 20,000 RPC/s | 30,000 RPC/s |
|---|---:|---:|---:|---:|
| `tcp` | 26.008 | 26.800 | 25.400 | 23.067 |
| `rdma-read` | 16.395 | 16.002 | 14.501 | 12.667 |
| `rdma-read-fd` | 21.197 | 21.000 | 17.502 | 15.131 |
| `fabric-read` | 22.394 | 22.401 | 18.699 | 16.533 |
| `rsocket` | 35.211 | 32.998 | 27.095 | 23.396 |
| `dpdk-adaptive` | 12.404 | 11.996 | 9.798 | 8.667 |

- Adaptive DPDK used **52.3%, 55.2%, 61.4% and 62.4% less client CPU
  per RPC than TCP**, respectively. Even its highest-cost repeat at each
  target was below the lowest-cost repeat of every other flavor.
- Native SharedFd was the most CPU-efficient RDMA path at every rate.
  At 30,000 RPC/s, adaptive DPDK used 31.6% less client CPU per RPC
  than SharedFd.
- The lowest CPU cost did not always mean the lowest p99. At 10,000
  RPC/s, libfabric had the lowest median p99 (1,920 us) but consumed
  0.224 cores versus adaptive DPDK's 0.120.

These are **client process** costs, not server or whole-machine CPU.
The results compare complete implementations: DPDK used queue-local
Hyper HTTP/2 connections, while the other clients used Tonic channels.
TCP and DPDK also used a different NIC from the RDMA paths. The study
does not isolate the cost of any one transport or protocol layer.

## Achieved rates and loaded latency

Each metric is the median of three runs; percentiles are not pooled.
Latency starts at the **scheduled** issue time. It includes timer and
queueing delays before dispatch, unlike the unpaced, one-outstanding-RPC
[gRPC latency study](grpc-latency.md). The difference between the two
studies is not a measure of network delay alone.

| Target RPC/s | Flavor | Achieved RPC/s | Client cores | p50 (us) | p99 (us) | p99.9 (us) |
|---:|---|---:|---:|---:|---:|---:|
| 5,000 | `tcp` | 4,998.4 | 0.130 | 1,653 | 2,549 | 2,685 |
| 5,000 | `rdma-read` | 5,001.6 | 0.082 | 1,547 | 2,415 | 2,501 |
| 5,000 | `rdma-read-fd` | 4,999.4 | 0.106 | 1,629 | 2,509 | 3,197 |
| 5,000 | `fabric-read` | 5,001.6 | 0.112 | 1,501 | 2,385 | 2,465 |
| 5,000 | `rsocket` | 4,998.4 | 0.176 | 1,482 | 2,393 | 2,501 |
| 5,000 | `dpdk-adaptive` | 4,998.4 | 0.062 | 1,474 | 2,345 | 2,479 |
| 10,000 | `tcp` | 10,003.0 | 0.268 | 1,666 | 3,027 | 3,159 |
| 10,000 | `rdma-read` | 9,999.2 | 0.160 | 1,463 | 2,555 | 2,613 |
| 10,000 | `rdma-read-fd` | 10,000.0 | 0.210 | 1,666 | 1,987 | 5,227 |
| 10,000 | `fabric-read` | 9,999.6 | 0.224 | 1,642 | 1,920 | 2,747 |
| 10,000 | `rsocket` | 10,000.6 | 0.330 | 1,589 | 2,491 | 2,651 |
| 10,000 | `dpdk-adaptive` | 10,000.0 | 0.120 | 1,500 | 2,523 | 2,601 |
| 20,000 | `tcp` | 20,000.0 | 0.508 | 1,588 | 3,151 | 3,627 |
| 20,000 | `rdma-read` | 20,000.0 | 0.290 | 1,269 | 2,207 | 2,253 |
| 20,000 | `rdma-read-fd` | 19,998.0 | 0.350 | 1,464 | 2,563 | 5,579 |
| 20,000 | `fabric-read` | 20,001.0 | 0.374 | 1,481 | 2,385 | 4,963 |
| 20,000 | `rsocket` | 20,003.4 | 0.542 | 1,511 | 2,545 | 3,019 |
| 20,000 | `dpdk-adaptive` | 20,000.0 | 0.196 | 1,275 | 2,089 | 2,205 |
| 30,000 | `tcp` | 29,995.8 | 0.692 | 1,583 | 3,403 | 3,867 |
| 30,000 | `rdma-read` | 29,996.8 | 0.380 | 1,445 | 2,471 | 2,903 |
| 30,000 | `rdma-read-fd` | 29,995.2 | 0.454 | 1,440 | 3,213 | 7,755 |
| 30,000 | `fabric-read` | 30,000.0 | 0.496 | 1,437 | 2,869 | 7,983 |
| 30,000 | `rsocket` | 30,000.8 | 0.702 | 1,427 | 2,553 | 2,969 |
| 30,000 | `dpdk-adaptive` | 30,000.0 | 0.260 | 1,431 | 2,471 | 2,803 |

At 30,000 RPC/s the four RDMA flavors had similar p50s (1,427-1,445 us),
but the tails differed. Native dedicated FD and libfabric had p99.9s
above 7,700 us, versus less than 3,000 us for SharedFd and rsocket.
All sustained the offered rate; 30,000 RPC/s was not a peak search.

### CPU repeat variability

Each cell shows runs 1 / 2 / 3 in client CPU us/RPC. The collector tested
rates in ascending order and ran each flavor three times before moving to
the next row. The repeats are not paired trials.

| Flavor | 5,000 RPC/s | 10,000 RPC/s | 20,000 RPC/s | 30,000 RPC/s |
|---|---|---|---|---|
| `tcp` | 26.008 / 25.603 / 26.008 | 26.991 / 26.800 / 25.992 | 25.398 / 25.501 / 25.400 | 23.067 / 22.739 / 23.070 |
| `rdma-read` | 15.595 / 17.201 / 16.395 | 16.002 / 15.401 / 16.998 | 14.700 / 14.100 / 14.501 | 13.001 / 12.667 / 12.601 |
| `rdma-read-fd` | 21.204 / 21.197 / 20.002 | 21.000 / 20.400 / 21.002 | 17.498 / 17.803 / 17.502 | 15.003 / 15.269 / 15.131 |
| `fabric-read` | 21.593 / 22.793 / 22.394 | 22.000 / 22.401 / 23.206 | 18.803 / 18.699 / 18.198 | 16.533 / 16.597 / 16.270 |
| `rsocket` | 35.211 / 35.589 / 34.811 | 33.800 / 32.998 / 31.791 | 27.095 / 26.300 / 27.393 | 23.396 / 23.467 / 23.266 |
| `dpdk-adaptive` | 12.404 / 12.404 / 12.404 | 12.000 / 11.996 / 11.800 | 9.900 / 9.798 / 9.701 | 8.598 / 8.667 / 8.667 |

## Method

| Request name | Total connections | Max RPCs in flight per connection | Workers per endpoint | Warmup | Measurement | Repeats per rate and flavor |
|---|---:|---:|---:|---:|---:|---:|
| 64 B | 16 | 4 | 1 | 2 s | 5 s | 3 |

Both endpoints used the same flavor and unary `SayHello` RPC over
HTTP/2 and TLS (Tonic 0.14.11, OpenSSL 3.5.5). The reply prefixed the
64-byte name with `Hello `, making 70 bytes before protobuf encoding.
TLS setup preceded warmup. The total target was split evenly among 16
connections, each with one continuous schedule across warmup and measurement.
The four slots on each connection shared that schedule, allowing at most 64
outstanding RPCs. Only replies completed during measurement counted.

Client cores are process CPU seconds divided by five seconds, including
rsocket's blocking polling thread. CPU us/RPC divides process CPU time by
completed RPCs. The [matched-rate rule](../../../../../README.md#fixed-rates-and-loaded-latency)
requires median throughput within 95-105% of target and at least one
in-range repeat. Only in-range repeats contribute to matched CPU medians.
All three qualified for each row.

The two native RDMA flavors used the same read-ring with SharedFd or
dedicated FD. Libfabric used dedicated FD. Adaptive DPDK used one queue
and armed MANA VF interrupts after eight idle turns. AF_XDP was omitted
due to the [kernel warning](README.md#af_xdp-kernel-warning). All RDMA
paths used the private MANA provider; only rsocket used patched librdmacm.

## Reproduction

Run one standard sweep per rate for separate matched CPU reports:

```sh
for rate in 5000 10000 20000 30000; do
    just bench sweep --workload grpc --payload 64 --connections 16 \
        --in-flight 4 --threads 1 --rate "$rate" \
        --flavor tcp,rdma-read,rdma-read-fd,fabric-read,rsocket,dpdk-adaptive \
        --output build/bench/grpc-efficiency
done
```

The controller and clients included uncommitted pacing changes on
`ce2475b3b2c942aac66ab24748b51b44ace51051`. The servers were unchanged
from the gRPC latency study. See [deployment hashes](README.md#measured-software).
The following source fingerprint was identical before and after measurement:

```sh
git ls-files -z -- bench crates Cargo.toml Cargo.lock rust-toolchain.toml |
    LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum
# aa16dd50323a6d3c59420ae846eb503423a517c04d986db015f21218daee2ce2
```

## Validation

| Target RPC/s | Archive (UTC) | Matched | Completed RPCs |
|---:|---|---:|---:|
| 5,000 | `20261225T173940.057024Z` | 18/18 | 449,982 |
| 10,000 | `20261225T174348.169540Z` | 18/18 | 900,040 |
| 20,000 | `20261225T174811.978152Z` | 18/18 | 1,800,027 |
| 30,000 | `20261225T175220.961631Z` | 18/18 | 2,699,918 |

- **5,849,967 completed RPCs, zero reported client errors.** No preflight
  exclusions, failed attempts or manual recovery. All servers reported
  readiness and successful shutdown; this does not verify a TLS
  `close_notify` exchange. Offline replay reproduced all four reports and
  CSVs byte for byte.
- Client `requester_rnr_nak` and server `responder_rnr_nak` each rose by
  54. These port-wide receiver-not-ready notifications cannot be attributed
  to a single flavor. Timeouts, exhausted retries and fatal errors did not
  increase. Neither host logged new kernel warnings or allocation failures.
- Both DPDK endpoints logged the eight-turn threshold and bidirectional
  VF traffic in all 12 runs. EAL reported no free 1 GiB hugepages; these
  hosts use 2 MiB pages. Both data NICs returned to `hv_netvsc` with
  their original addresses, routes, two VF channels and RSS tables.
  RDMA resources returned to baseline and all 128 hugepages were free
  on each host.
