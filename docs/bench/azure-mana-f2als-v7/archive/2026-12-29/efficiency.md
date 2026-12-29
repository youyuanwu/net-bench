# Client CPU efficiency: 64-byte echo

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md)

**Adaptive DPDK used the least client CPU per completed echo at all three
rates.** At 100,000 req/s it used 0.416 cores, compared with 0.498 for
native RDMA SharedFd and 0.646 for kernel TCP. Its p99 was 680 us, close
to blocking rsocket's 683 us, but rsocket used 1.140 client cores.

## CPU cost at matched throughput

Median client CPU microseconds per completed request, **lower is better**.
All 54 runs achieved the requested rate within 0.04%. Each column compares
the same offered load, unlike the [peak throughput search](peak-throughput.md).

| Flavor | 10,000 req/s | 50,000 req/s | 100,000 req/s |
|---|---:|---:|---:|
| `tcp` | 10.000 | 6.760 | 6.459 |
| `rdma-read` | 7.600 | 7.320 | 4.980 |
| `rdma-read-fd` | 10.000 | 9.360 | 6.620 |
| `fabric-read` | 9.400 | 8.440 | 6.080 |
| `rsocket` | 16.200 | 17.960 | 11.400 |
| `dpdk-adaptive` | 6.600 | 6.520 | 4.160 |

- Relative to TCP at each target, adaptive DPDK used **34.0%, 3.5% and
  35.6% less client CPU per echo**, respectively. Its advantage over TCP
  was smallest at 50,000 req/s: 0.240 us/op.
- Native SharedFd used less CPU than native dedicated FD at every target.
  At 100,000 req/s its p99 was also lower (1,364 vs 5,191 us).
- These are client process costs, not total system or server CPU.
  TCP and DPDK used the secondary NIC, while all RDMA paths used the
  primary NIC with [private MANA fixes](README.md#test-environment).

## Achieved rates and loaded latency

Each cell is the median of three runs; percentiles are not pooled.
Latency starts at the **scheduled** issue time and includes any delay
before sending. The higher p50s at 10,000 req/s therefore do not establish
that the network itself was slower. Cores are client CPU seconds divided
by the five-second measurement interval, summed across process threads.
Blocking rsocket has a separate polling thread, so it can exceed one core
with one configured worker.

| Target req/s | Flavor | Achieved req/s | Cores | p50 (us) | p99 (us) | p99.9 (us) |
|---:|---|---:|---:|---:|---:|---:|
| 10,000 | `tcp` | 10,000.0 | 0.100 | 1,333 | 2,389 | 2,481 |
| 10,000 | `rdma-read` | 10,000.0 | 0.076 | 1,149 | 2,271 | 2,381 |
| 10,000 | `rdma-read-fd` | 10,000.0 | 0.100 | 1,140 | 2,321 | 4,387 |
| 10,000 | `fabric-read` | 10,000.0 | 0.094 | 1,129 | 2,297 | 2,489 |
| 10,000 | `rsocket` | 10,000.0 | 0.162 | 1,122 | 2,291 | 2,341 |
| 10,000 | `dpdk-adaptive` | 10,000.0 | 0.066 | 1,106 | 2,301 | 2,385 |
| 50,000 | `tcp` | 50,006.6 | 0.338 | 1,110 | 2,195 | 4,551 |
| 50,000 | `rdma-read` | 50,000.6 | 0.366 | 471 | 1,129 | 1,511 |
| 50,000 | `rdma-read-fd` | 50,000.2 | 0.468 | 484 | 3,017 | 6,519 |
| 50,000 | `fabric-read` | 49,999.6 | 0.422 | 483 | 2,361 | 5,783 |
| 50,000 | `rsocket` | 50,000.4 | 0.898 | 489 | 1,031 | 1,255 |
| 50,000 | `dpdk-adaptive` | 49,999.6 | 0.326 | 475 | 1,115 | 1,292 |
| 100,000 | `tcp` | 100,010.2 | 0.646 | 903 | 2,549 | 6,067 |
| 100,000 | `rdma-read` | 99,999.8 | 0.498 | 446 | 1,364 | 5,407 |
| 100,000 | `rdma-read-fd` | 100,000.4 | 0.662 | 471 | 5,191 | 7,479 |
| 100,000 | `fabric-read` | 99,999.8 | 0.608 | 453 | 4,475 | 7,459 |
| 100,000 | `rsocket` | 100,000.8 | 1.140 | 447 | 683 | 871 |
| 100,000 | `dpdk-adaptive` | 100,000.0 | 0.416 | 440 | 680 | 926 |

### CPU repeat variability

Each cell shows runs 1 / 2 / 3 in client CPU us/op, rounded to three
decimals. Rates were tested in ascending order. At each rate the collector
ran each row three times before advancing; these are not paired trials.

| Flavor | 10,000 req/s | 50,000 req/s | 100,000 req/s |
|---|---|---|---|
| `tcp` | 10.000 / 9.603 / 10.000 | 6.838 / 6.760 / 6.679 | 6.459 / 6.440 / 6.739 |
| `rdma-read` | 7.600 / 7.202 / 8.400 | 7.000 / 7.320 / 7.480 | 5.140 / 4.980 / 4.780 |
| `rdma-read-fd` | 10.200 / 9.400 / 10.000 | 9.360 / 9.080 / 9.400 | 6.260 / 6.620 / 6.660 |
| `fabric-read` | 9.000 / 10.600 / 9.400 | 8.200 / 8.440 / 8.560 | 6.020 / 6.180 / 6.080 |
| `rsocket` | 16.600 / 15.401 / 16.200 | 17.960 / 17.560 / 18.080 | 11.400 / 12.000 / 10.940 |
| `dpdk-adaptive` | 6.600 / 6.798 / 6.400 | 6.520 / 6.520 / 6.520 | 4.160 / 4.160 / 4.160 |

## Method

| Payload | Total connections | Max in flight per connection | Workers per endpoint | Warmup | Measurement | Repeats per rate and flavor |
|---|---:|---:|---:|---:|---:|---:|
| 64 B | 16 | 4 | 1 | 2 s | 5 s | 3 |

```sh
for rate in 10000 50000 100000; do
    just bench collect --case efficiency --rate "$rate" \
        --flavor tcp,rdma-read,rdma-read-fd,fabric-read,rsocket,dpdk-adaptive
done
```

Each target was split evenly across the 16 connections. Both endpoints
used the same flavor, without TLS. TCP used Tokio readiness, native RDMA
used SharedFd or dedicated FD, libfabric used dedicated FD, and rsocket
used blocking polling. DPDK used one queue and armed MANA VF interrupts
after eight idle turns. AF_XDP was intentionally omitted due to the
[kernel warning](README.md#af_xdp-kernel-warning).

The [matched-rate rule](../../../../../README.md#fixed-rates-and-loaded-latency)
requires median throughput within 95-105% of target and at least one
in-range repeat. Only in-range repeats contribute to matched CPU medians.
Here all three repeats qualified for every row.

## Validation

| Target req/s | Archive (UTC) | Matched | Completed requests |
|---:|---|---:|---:|
| 10,000 | `20261225T045910.487248Z` | 18/18 | 899,985 |
| 50,000 | `20261225T050317.332403Z` | 18/18 | 4,500,109 |
| 100,000 | `20261225T050724.631907Z` | 18/18 | 9,000,120 |

- **14,400,214 requests, zero reported client errors.** No failed attempts
  or preflight exclusions. Server ready and shutdown events were present
  for every run. Offline regeneration reproduced all three reports and CSVs
  byte for byte. See [software revisions and hashes](README.md#measured-software).
- TCP servers logged 24 peer resets before drain: eight at 50,000 req/s
  and 16 at 100,000 req/s. Client requester and server responder RNR
  counters each rose by 34 across the study. These are port-wide counts,
  not attributable to a specific flavor. No increase in requester timeouts,
  exhausted retries or fatal errors.
- Both DPDK endpoints logged the eight-turn threshold and bidirectional
  VF traffic in all nine runs. The hosts used 2 MiB pages, not the 1 GiB
  pages reported unavailable by DPDK. Neither host logged a new kernel
  warning or page allocation failure. Both data NICs, peer routes, VF
  channels, RSS tables, RDMA resources and 128 free hugepages per VM
  returned to baseline.
