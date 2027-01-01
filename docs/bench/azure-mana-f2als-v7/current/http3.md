# gRPC over HTTP/3 on Azure MANA

2027-01-01 UTC | [Matched loads](#matched-loads) | [CPU efficiency](#fixed-rate-client-cpu) | [Scaling](#one-core-versus-two) | [Peaks](#independently-tuned-peaks) | [Reproduction](#reproduction)

**Kernel Quinn had the lowest two-core single-request median (88 us).
Adaptive DPDK Quinn had the highest confirmed 64 B throughput (153,294 RPC/s)
and used the least client CPU at both fixed rates. HTTP/2 over TCP led
64 KiB bandwidth at 6.383 Gbit/s.** These results are from two same-zone
VMs in one aligned proximity placement group, not loopback or the
[December transport campaign](README.md).

At the same 32 outstanding requests, distributing them across four
connections instead of one changed the result. Kernel Quinn rose from
77,259 to 97,314 RPC/s, while adaptive DPDK Quinn fell from 94,819 to
83,706 RPC/s. Neither peak speedups nor a single concurrency setting
describe all four matched workloads.

## Matched loads

Two physical cores per endpoint. `C x D` means **C independent connections
with up to D concurrent RPCs each**. All tables use medians of three
separate runs, including the median of the three per-run latency percentiles.
`us` means microseconds. A dash means no complete measurement, not zero.
See [failures and exclusions](#failures-and-exclusions).

### Single-request latency

64 B, one connection and one outstanding RPC. The two kernel baselines
were close: Quinn's p50 was 3 us lower than TCP's and their p99s were equal.

| Flavor | p50 us | p99 us | RPC/s | Client CPU us/RPC |
|---|---:|---:|---:|---:|
| `tcp` (HTTP/2) | 91 | 103 | 10,849 | 36.680 |
| `h3-quinn` | 88 | 103 | 11,253 | 28.357 |
| `h3-msquic` | 165 | 207 | 5,950 | 141.537 |
| `h3-s2n` | 100 | 116 | 9,886 | 42.714 |
| `h3-quinn-dpdk` | 102 | 112 | 9,661 | 35.399 |
| `h3-quiche` | 129 | 151 | 7,643 | 90.649 |

### Small-message throughput

64 B, unpaced. Each latency pair is p50 / p99 in us.

| Flavor | 1 x 32 RPC/s | Latency | CPU us/RPC | 4 x 8 RPC/s | Latency | CPU us/RPC |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 96,471 | 322 / 530 | 15.582 | 99,322 | 317 / 537 | 19.182 |
| `h3-quinn` | 77,259 | 414 / 629 | 21.046 | 97,314 | 322 / 568 | 18.163 |
| `h3-msquic` | 55,797 | 579 / 687 | 25.922 | 51,286 | 628 / 860 | 29.482 |
| `h3-s2n` | 89,318 | 353 / 560 | 16.864 | 94,960 | 332 / 534 | 17.123 |
| `h3-quinn-dpdk` | 94,819 | 298 / 456 | 7.783 | 83,706 | 446 / 474 | 7.646 |
| `h3-quiche` | - | - | - | - | - | - |

TCP had the highest median rate at both loads. At 1 x 32, the adaptive
DPDK repeats ranged from 81,042 to 96,874 RPC/s and overlapped TCP's
96,138-97,675 RPC/s. At 4 x 8, adaptive DPDK had the lowest p99 but
delivered 14.0% fewer RPCs than kernel Quinn.

### Large-message bandwidth

64 KiB, 4 x 4, unpaced. Gbit/s counts **request name bytes once** per
completed RPC, not replies, headers, encryption overhead or wire traffic.
Adaptive DPDK delivered 28.6% more request bandwidth than kernel Quinn,
with a lower p99 than any other measured flavor at this load.

| Flavor | RPC/s | Gbit/s | p50 us | p99 us | Client CPU us/RPC |
|---|---:|---:|---:|---:|---:|
| `tcp` | 10,823 | 5.674 | 1,462 | 2,751 | 165.449 |
| `h3-quinn` | 6,907 | 3.621 | 1,981 | 4,991 | 244.114 |
| `h3-msquic` | 5,896 | 3.091 | 2,697 | 3,905 | 195.726 |
| `h3-s2n` | 5,560 | 2.915 | 2,703 | 5,123 | 264.850 |
| `h3-quinn-dpdk` | 8,879 | 4.655 | 1,783 | 2,111 | 212.407 |
| `h3-quiche` | - | - | - | - | - |

## Fixed-rate client CPU

64 B, 4 x 8, two cores per endpoint. All 30 repeats sustained their
aggregate target within the runner's +/-5% criterion. Actual rates were
9,998.0-10,002.4 and 29,993.4-30,002.4 RPC/s. Paced latency starts at
the scheduled issue time, so it includes scheduling delay.

| Flavor | 10k CPU us/RPC | Cores used | p99 us | 30k CPU us/RPC | Cores used | p99 us |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 26.005 | 0.260 | 1,976 | 21.933 | 0.658 | 2,005 |
| `h3-quinn` | 23.800 | 0.238 | 2,051 | 20.198 | 0.606 | 1,896 |
| `h3-msquic` | 46.200 | 0.462 | 2,427 | 34.934 | 1.048 | 2,471 |
| `h3-s2n` | 20.995 | 0.210 | 2,127 | 17.400 | 0.522 | 1,848 |
| `h3-quinn-dpdk` | 10.802 | 0.108 | 2,149 | 8.933 | 0.268 | 1,792 |

At 30k RPC/s, adaptive DPDK used 55.8% less client CPU per RPC than
kernel Quinn and 59.3% less than TCP. CPU is process user plus system
time, including native and polling threads. It excludes server CPU and
work outside the client process, such as kernel networking on other threads.
The unpaced tables compare different achieved rates, not equal offered load.

## One core versus two

Each cell is **one core / two cores** per endpoint at the same load.
The one-core series ran separately, pinned to CPU 1. The two-core values
are from the matched series above. DPDK Quinn requires two distinct cores.

| Flavor | 64 B 1 x 1 p50 us | 64 B 1 x 32 RPC/s | 64 B 4 x 8 RPC/s | 64 KiB 4 x 4 Gbit/s |
|---|---:|---:|---:|---:|
| `tcp` | 86 / 91 | 53,192 / 96,471 | 57,373 / 99,322 | 3.581 / 5.674 |
| `h3-quinn` | 76 / 88 | 83,445 / 77,259 | 119,854 / 97,314 | 2.688 / 3.621 |
| `h3-msquic` | 195 / 165 | 31,834 / 55,797 | 27,719 / 51,286 | 2.251 / 3.091 |
| `h3-s2n` | 86 / 100 | 85,055 / 89,318 | 100,624 / 94,960 | 2.587 / 2.915 |
| `h3-quiche` | 110 / 129 | - | - | - |

At 4 x 8, one-core Quinn delivered 23.2% more RPC/s than two-core Quinn.
This did not extend to large messages: its single-core 64 KiB p99 was
29,855 us versus 4,991 us with two cores. Kernel Quinn and s2n switch
from current-thread to multithreaded Tokio with a second worker. TCP
always uses the multithreaded runtime. This compares complete configurations,
not CPU count in isolation.

## Independently tuned peaks

Two cores per endpoint. Each flavor had a separate search for each payload.
`Range` spans three **fresh** confirmation rates at the winning load.
Only the two most promising loads were confirmed. The winner is the higher
median, not the fastest individual probe. Several winners hit a depth or
connection boundary. These are the best tested configurations, not hardware
limits or equal-load comparisons.

### 64 B throughput

| Flavor | C x D | RPC/s | Range, RPC/s | p99 us | CPU us/RPC |
|---|---:|---:|---:|---:|---:|
| `h3-quinn-dpdk` | 4 x 48 | 153,294 | 153,146-153,373 | 1,465 | 6.390 |
| `h3-quinn` | 16 x 64 | 150,591 | 149,090-152,348 | 30,271 | 12.170 |
| `tcp` | 2 x 64 | 138,851 | 138,259-139,690 | 1,637 | 12.871 |
| `h3-s2n` | 4 x 64 | 126,402 | 124,854-126,529 | 3,367 | 12.203 |
| `h3-msquic` | 48 x 16 | 78,021 | 74,253-78,416 | 17,215 | 23.096 |

Adaptive DPDK led TCP's independently tuned rate by 10.4% and kernel
Quinn's by 1.8%. The winning kernel Quinn load had 1,024 outstanding
slots versus DPDK's 192. Quinn's other finalist, 10 x 64, gave up only
1.5% of its winning rate (148,398 RPC/s) with a p99 of 8,607 us.

### 64 KiB bandwidth

| Flavor | C x D | Gbit/s | RPC/s | Range, RPC/s | p99 us | CPU us/RPC |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 16 x 6 | 6.383 | 12,174 | 12,038-12,204 | 15,959 | 154.212 |
| `h3-quinn-dpdk` | 4 x 3 | 4.677 | 8,920 | 8,800-8,924 | 1,560 | 211.107 |
| `h3-quinn` | 16 x 3 | 3.807 | 7,261 | 7,197-7,417 | 38,111 | 248.166 |
| `h3-s2n` | 32 x 1 | 3.517 | 6,708 | 6,219-6,725 | 31,919 | 251.632 |
| `h3-msquic` (restricted) | 8 x 8 | 3.380 | 6,447 | 6,290-6,697 | 13,919 | 182.416 |

The fastest HTTP/3 configuration was 26.7% below the TCP bandwidth peak.
MsQuic completed a **separate search capped at 16 connections**, not the
full grid. Its 32-connection failures are described below.

## Busy versus adaptive DPDK Quinn

The earlier busy-poll implementation was measured separately on the
same pair on January 1, using source matching
`aed527b`. The new `936b147` runs arm RX interrupts after eight idle
reactor turns. Both use one DPDK queue on CPU 0 and one current-thread
Tokio runtime on CPU 1. The bridge copies UDP datagrams between the two.
These are separate collections, not interleaved A/B trials. The earlier
samples are not included in the campaign counts or rankings.

| Payload, C x D | Busy RPC/s | Adaptive RPC/s | Busy / adaptive p50 us | Busy / adaptive CPU us/RPC |
|---|---:|---:|---:|---:|
| 64 B, 1 x 1 | 15,504 | 9,661 | 64 / 102 | 75.206 / 35.399 |
| 64 B, 1 x 32 | 135,916 | 94,819 | 240 / 298 | 12.831 / 7.783 |
| 64 B, 4 x 8 | 135,550 | 83,706 | 233 / 446 | 12.910 / 7.646 |
| 64 KiB, 4 x 4 | 8,501 | 8,879 | 1,876 / 1,783 | 226.385 / 212.407 |

Adaptive polling reduced client CPU per RPC at all four loads, but the
two pipelined 64 B rates were 30-38% lower. At 64 KiB its median rate
was 4.4% higher. The kernel-versus-DPDK comparison also changes runtime
placement, so the differences do not measure kernel bypass alone.

## Failures and exclusions

All six flavors passed a short 64 B, 1 x 1 qualification. Of 514 total
attempts, 507 validated samples recorded 60,943,581 successful RPCs and
zero client errors. This includes six qualification samples and 46
validated probes from interrupted searches, neither used for ranking.
All seven rejected attempts were preserved.

- **Quiche:** The first 64 B trial at each of 1 x 32 and 4 x 8 timed
  out. The first 64 KiB 4 x 4 trial failed with `H3_FRAME_ERROR`
  ("received incomplete frame"). No repeat medians were computed for
  these loads. Only 1 x 1 progressed to the one-core comparison. Quiche
  was not admitted to fixed-rate or peak testing.
- **Kernel Quinn:** Unattended updates on the server and then the client
  produced AppArmor profile notices during two 64 KiB searches at 16 x 8.
  Both probes were rejected despite successful client completion. Each
  partial search had 15 earlier valid discovery samples. After maintenance
  ended and both hosts passed fresh checks, the full search restarted;
  no earlier probes entered selection. No security policy was changed.
- **MsQuic:** At 64 KiB, 32 x 1, both the original probe and one retry
  completed on the client but exceeded the server's 10 s shutdown limit.
  Neither counts. The original search's 16 valid probes were set aside.
  The restricted follow-up repeated discovery, refinement and confirmation
  from scratch. The cause of the shutdown timeouts is unknown.

Offline replay reproduced the CSV and Markdown outputs of all 64 complete
collections. All 82 DPDK trials recorded bidirectional accelerated VF
traffic on both guests. Before each handoff the controller required at
least four ordinary 4 MiB blocks outside CMA; minima were 22 on the server
and 54 on the client. No compaction or reboot was used. Both hosts ended
with the original binaries restored, Linux data routes up, zero kernel
taint, 128 free 2 MiB hugepages, unchanged aggregate RDMA resources and
unchanged monitored hardware counters.

## Reproduction

Two `Standard_F2als_v7` VMs in UK South zone 1, one aligned Azure PPG.
Each had two physical AMD EPYC 9V45 cores without SMT, one NUMA node,
3,905 MiB RAM, Ubuntu 26.04.1 LTS and `7.0.0-1024-azure`. All requests
used the secondary private data network (`eth1`, MANA VF `ens1d1`).
Management stayed on `eth0`. No RDMA transport or private RDMA backport
was used. The controller checked placement and both NICs before each phase.

The shared [Greeter](../../../../crates/bench-common/proto/greeter.proto)
returns `Hello ` followed by the request name. Connection and TLS setup
precede timing. Each HTTP/3 connection verifies a probe response first.
TCP uses Tonic HTTP/2 over OpenSSL. HTTP/3 uses TLS 1.3 and ALPN `h3`.
Kernel endpoints used CPUs 0 and 1, or CPU 1 alone via `taskset` in the
scaling study. MsQuic used its automatic policy: application CPU 0 and
native CPU 1, sharing CPU 1 in the one-core study. DPDK used the
[adaptive bridge](../../../transports.md#http3-over-quic) on both hosts.

Build each binary pair separately with Rust 1.101.0 and the locked
dependencies at `936b1479e8df5879c8777624b6ae8bfef23dc644` for both
controller and endpoints. Pins: tonic-h3 `91ed6fc`, dpdk-net `97e41ea`,
rdma-io `fc7e9b9`. Tonic 0.14.11, tonic-h3 0.0.6, h3 0.0.8,
Quinn 0.11.12, s2n-quic 1.94.0, MsQuic 2.5.8 (`msquic-h3` 0.0.7),
Quiche 0.29.3 (`tokio-quiche` 0.19.1, `quiche-h3` 0.0.4), DPDK 25.11.3
and dpdk-net-quinn 0.3.0. The temporary deployment isolated binaries
from the earlier campaign and loaded a verified Ubuntu 26.04 MsQuic
library privately. Use the [deployment guide](../../../deployment.md)
to prepare an equivalent pair, then deploy both standard and DPDK endpoints.

```sh
just deploy
just deploy-dpdk

# Example for one flavor. Repeat separately for each eligible row.
flavor=h3-quinn
just bench run --workload grpc --threads 2 --flavor "$flavor" \
    --payload 64 --connections 1 --in-flight 1 --warmup 1 --duration 2
just bench sweep --workload grpc --threads 2 --flavor "$flavor" \
    --payload 64 --connections 1 --in-flight 1,32 --warmup 2 --duration 5 --repeats 3
just bench sweep --workload grpc --threads 2 --flavor "$flavor" \
    --payload 64 --connections 4 --in-flight 8 --warmup 2 --duration 5 --repeats 3
just bench sweep --workload grpc --threads 2 --flavor "$flavor" \
    --payload 65536 --connections 4 --in-flight 4 --warmup 2 --duration 5 --repeats 3
just bench sweep --workload grpc --threads 2 --flavor "$flavor" \
    --payload 64 --connections 4 --in-flight 8 --rate 10000,30000 \
    --warmup 2 --duration 5 --repeats 3
just bench peak --workload grpc --threads 2 --flavor "$flavor" --payload 64
just bench peak --workload grpc --threads 2 --flavor "$flavor" --payload 65536
```

These commands specify the loads. The collection harness ran one load
per archive, rotated transport order between repeats, used `RUST_LOG=error`
on the endpoints and checked host health after every attempt. For scaling,
repeat the eligible unpaced sweeps with `--threads 1` and pin each remote
process to CPU 1; the worker count alone does not pin kernel endpoints.

Peak grids used 1, 4, 16, 32, 64 connections and depths 1, 4, 16, 32, 64
for 64 B; 1, 4, 8, 16, 32 connections and depths 1, 2, 4, 8 for 64 KiB.
For the restricted MsQuic follow-up append `--connections 1,4,8,16` to
the last command. The runner used 1 s warmup and 1 s measurement for
each grid point and adjacent midpoint around the best probe. The top two
loads each received three fresh 2 s warmup + 5 s measurements. The ten
completed searches contained 221 discovery probes, 30 refinements and
60 confirmations. The other completed series contained 63 matched,
30 fixed-rate and 51 scaling samples, plus the six qualification runs.

### Deployed SHA-256

| Binary | SHA-256 |
|---|---|
| `rdma-bench-server` (TCP) | `1d95ccdb2dd434f3b315ac62c2cbee9136dfe316f729c3d695280449c478433f` |
| `rdma-bench-client` (TCP) | `f6ba18e14c65b73f3325f20b1afce629c71f9e78b31dd51d789d446f4c3b5dc4` |
| `h3-bench-server` | `3a95c8b10dcafb5b46780d173104ff27ad94a702cd86a7f87dfe29a853884bf9` |
| `h3-bench-client` | `3c434125691a18953afa4c0ef22187f91126c0704ec73c3da9b2493f28bd3968` |
| `dpdk-bench-server` | `e0c5c3c6d46fbd0fab9e600b9845f6cbcfd32b7070935ac5043167ccea1f95e0` |
| `dpdk-bench-client` | `07d86566b2370839a54bffddf7750e626dc5021f05ac398dbaea73ef8d26204d` |
| `libmsquic.so.2` (both hosts) | `a10d6f614addbd332a1b13392aace0a0b03fe18e02ec29f5551f52d22477848e` |
