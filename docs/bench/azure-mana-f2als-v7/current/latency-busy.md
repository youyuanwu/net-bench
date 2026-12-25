# Busy-poll latency: 64-byte echo

2026-12-24 UTC | [Azure MANA, Standard_F2als_v7](README.md) | Collection `20261224T231837.693029Z`

`rsocket-busy` had the lowest median round-trip latency: **292 us p50
and 296 us p99**. Its p99 varied from 279 to 347 us, overlapping both
read-ring paths. Three repeats do not establish a consistent winner among
the RDMA paths.

## Load configuration

| Payload | Total connections | In-flight depth per connection | Workers per endpoint | Warmup | Measurement | Repeats per flavor |
|---|---:|---:|---:|---:|---:|---:|
| 64 B | 1 | 1 | 1 | 2 s | 5 s | 3 |

Depth 1 means the client waited for the complete echo before sending the
next request. There was no pipelining, rate limit or TLS.

## Results

**Provisional `xdp` row:** both hosts logged a [MANA kernel
warning](README.md#af_xdp-kernel-warning) in all three runs. Its effect
on latency and CPU cost was not measured.

Each column is the median of three runs, not a percentile of pooled
requests. Latency is measured at the client. CPU time per completed request
and peak resident memory are client-side only.

| Flavor | p50 (us) | p99 (us) | Req/s | CPU (us/op) | Peak RSS (MiB) |
|---|---:|---:|---:|---:|---:|
| `rdma-read-busy` | 309 | 314 | 3,215.8 | 310.965 | 11.52 |
| `fabric-read-busy` | 312 | 317 | 3,189.2 | 313.558 | 8.38 |
| `rsocket-busy` | 292 | 296 | 3,411.8 | 292.514 | 11.06 |
| `dpdk` | 368 | 374 | 2,710.4 | 369.031 | 9.93 |
| `xdp` | 374 | 384 | 2,662.6 | 375.132 | 9.30 |

### Repeat variability

Each cell shows **p50 / p99** in microseconds, in execution order.
The collector finished all three repeats of one flavor before starting
the next. Columns are not simultaneous or paired trials.

| Flavor | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|
| `rdma-read-busy` | 311 / 316 | 275 / 280 | 309 / 314 |
| `fabric-read-busy` | 327 / 333 | 276 / 282 | 312 / 317 |
| `rsocket-busy` | 273 / 279 | 292 / 296 | 342 / 347 |
| `dpdk` | 368 / 373 | 368 / 374 | 368 / 374 |
| `xdp` | 375 / 384 | 374 / 390 | 374 / 383 |

Every RDMA run had a lower p99 than either userspace TCP path in this
collection. DPDK and XDP varied less between runs: their p99 spans were
1 and 7 us, respectively. The paths used different NICs and software
stacks, so these measurements do not isolate the cost of TCP or polling.

## Method

```sh
just bench collect --case latency-busy
```

The standard profile ran all five default busy-poll flavors over SSH
with the same flavor on both hosts.

At depth one, request rate reflects round-trip time, not peak throughput.
Each client used 4.99 to 5.01 CPU seconds per 5-second measurement. No
kernel TCP baseline or blocking mode was included, so there is no TCP
speedup ratio. See the [host, queue and provider settings](README.md),
including the private MANA and rsocket fixes.

## Validation

- All 15 samples passed: **229,710 completed requests, zero errors**.
  No exclusions, failed attempts or manual recovery. The offline report
  was regenerated from the archived samples.
- The client counted one additional receiver-not-ready notification
  (`requester_rnr_nak`), and the server counted one (`responder_rnr_nak`).
  These are port-wide deltas across the collection, not attributable to
  a specific flavor. Timeout, retry-exhaustion and fatal counters did not
  increase. RDMA resources returned to their idle counts.
- Both DPDK endpoints reported bidirectional MANA VF traffic in every run.
  DPDK reported no free 1 GiB hugepages; the hosts used 2 MiB pages.
  libbpf logged skipped XDP metadata sections. Both AF_XDP endpoints
  reported zero RX drops, ring-full events, empty fill rings and invalid
  descriptors in all three runs.
- Both data NICs returned to `hv_netvsc` with their original addresses,
  routes, two VF channels and RSS tables. No XDP program remained attached.
