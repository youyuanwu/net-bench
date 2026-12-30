# Single-request latency: 64-byte echo and TLS gRPC

2026-12-29 UTC | [Azure MANA environment](../README.md) | [Echo](#echo) | [TLS gRPC](#tls-grpc) | [Reproduction](#reproduction)

**All 108 trials completed across 18 flavors.** Native SEND/RECV and
libfabric read-ring tied for the lowest median echo p99 at 298 us with
busy polling. Rust `rrsocket-busy` had the lowest median TLS gRPC p99,
also 298 us. Each used about one client core. The lowest p99 changed
hands each round in both workloads, so the medians do not establish
consistent winners.

Without continuous polling, `fabric-read` reached 325 us echo p99 using
3.4% of a client core. For TLS gRPC, `rrsocket-fd` reached 346 us p99
using 8.0% of a core. The matching kernel TCP medians were 343 and 434 us.

## Method

One worker per endpoint, one connection and one outstanding request.
Each unpaced run had 2 s warmup and 5 s measurement. The client waited
for a complete echo or unary Greeter reply before issuing the next
request. Echo used 64 bytes without TLS. gRPC used a 64-byte request
name on an established HTTP/2 connection over TLS, excluding setup and
the handshake. These rates are not peak throughput.

Each column is a separate median of three runs, except the range of
the three run-level p99s. Latencies are client round trips in microseconds,
not pooled percentiles. CPU is client process time per operation and
as a percentage of one core. `rsocket` is the librdmacm reference;
`rrsocket` is the independent Rust implementation. Rows are ordered by
p99, then p50, within each polling group.

## Echo

### Continuous polling

| Flavor | p50 | p99 | p99 range | Echoes/s | CPU us/op | Core % |
|---|---:|---:|---:|---:|---:|---:|
| `rdma-send-busy` | 292 | 298 | 296-330 | 3,401 | 294.01 | 100.0 |
| `fabric-read-busy` | 293 | 298 | 282-350 | 3,398 | 293.68 | 99.8 |
| `rrsocket-busy` | 312 | 318 | 297-350 | 3,191 | 314.05 | 100.0 |
| `rsocket-busy` | 326 | 331 | 296-349 | 3,054 | 326.83 | 100.0 |
| `fabric-send-busy` | 344 | 350 | 300-353 | 2,896 | 346.04 | 100.0 |
| `rdma-read-busy` | 346 | 351 | 350-385 | 2,879 | 347.27 | 100.0 |
| `dpdk` | 368 | 380 | 377-394 | 2,709 | 369.14 | 100.0 |

### Event-driven, blocking and adaptive

| Flavor | p50 | p99 | p99 range | Echoes/s | CPU us/op | Core % |
|---|---:|---:|---:|---:|---:|---:|
| `fabric-read` | 302 | 325 | 277-345 | 3,262 | 10.42 | 3.4 |
| `rdma-read` | 320 | 341 | 309-374 | 3,084 | 11.67 | 3.6 |
| `tcp` | 329 | 343 | 291-362 | 3,020 | 9.07 | 3.0 |
| `rrsocket` | 322 | 344 | 342-360 | 3,060 | 11.61 | 3.4 |
| `rrsocket-fd` | 322 | 345 | 345-347 | 3,054 | 11.13 | 3.4 |
| `rdma-send` | 323 | 345 | 326-359 | 3,050 | 11.10 | 3.4 |
| `fabric-send` | 323 | 346 | 325-416 | 3,057 | 11.12 | 3.4 |
| `rsocket` | 353 | 369 | 328-397 | 2,804 | 38.70 | 10.8 |
| `rdma-read-fd` | 336 | 371 | 357-372 | 2,944 | 11.14 | 3.4 |
| `rdma-send-fd` | 353 | 374 | 310-376 | 2,805 | 11.08 | 3.2 |
| `dpdk-adaptive` | 391 | 410 | 402-445 | 2,520 | 11.91 | 3.0 |

## TLS gRPC

### Continuous polling

| Flavor | p50 | p99 | p99 range | RPC/s | CPU us/op | Core % |
|---|---:|---:|---:|---:|---:|---:|
| `rrsocket-busy` | 292 | 298 | 264-332 | 3,415 | 292.79 | 100.0 |
| `rdma-send-busy` | 290 | 305 | 296-347 | 3,427 | 291.22 | 99.8 |
| `fabric-read-busy` | 310 | 316 | 299-316 | 3,219 | 310.00 | 100.0 |
| `rsocket-busy` | 325 | 331 | 260-369 | 3,070 | 325.78 | 100.2 |
| `rdma-read-busy` | 362 | 369 | 296-370 | 2,755 | 362.20 | 100.0 |
| `fabric-send-busy` | 367 | 373 | 336-389 | 2,719 | 368.52 | 100.0 |
| `dpdk` | 382 | 400 | 394-412 | 2,606 | 383.70 | 100.0 |

### Event-driven, blocking and adaptive

| Flavor | p50 | p99 | p99 range | RPC/s | CPU us/op | Core % |
|---|---:|---:|---:|---:|---:|---:|
| `rrsocket-fd` | 327 | 346 | 294-400 | 3,050 | 25.46 | 8.0 |
| `rsocket` | 330 | 350 | 315-377 | 3,007 | 61.19 | 18.4 |
| `rrsocket` | 359 | 381 | 366-397 | 2,772 | 26.45 | 7.2 |
| `fabric-send` | 362 | 384 | 346-417 | 2,748 | 29.84 | 8.2 |
| `fabric-read` | 376 | 393 | 363-399 | 2,663 | 27.42 | 7.2 |
| `rdma-send` | 375 | 395 | 343-414 | 2,664 | 24.76 | 6.6 |
| `rdma-read` | 379 | 395 | 350-416 | 2,640 | 24.90 | 7.0 |
| `rdma-read-fd` | 377 | 398 | 344-420 | 2,643 | 24.98 | 6.8 |
| `rdma-send-fd` | 344 | 410 | 404-441 | 2,887 | 24.94 | 7.2 |
| `dpdk-adaptive` | 407 | 430 | 427-523 | 2,431 | 20.57 | 5.0 |
| `tcp` | 405 | 434 | 360-463 | 2,455 | 23.97 | 6.0 |

## Comparison with December 24-25

Nine flavors had the same application load and timing in the previous
[echo](../archive/2026-12-29/latency.md), [busy echo](../archive/2026-12-29/latency-busy.md)
and [TLS gRPC](../archive/2026-12-29/grpc-latency.md) studies. Of 18
comparisons, 15 had overlapping p99 ranges. The three exceptions were:

| Workload | Flavor | Earlier p99 (us) | New p99 (us) | Change |
|---|---|---:|---:|---:|
| Echo | `rdma-read-busy` | 314 | 351 | +11.8% |
| Echo | `dpdk` | 374 | 380 | +1.6% |
| TLS gRPC | `fabric-read-busy` | 350 | 316 | -9.7% |

The campaigns used different builds and schedules. These are observations
from three repeats, not a controlled test of individual code changes.

## Validation and interruptions

The 54 echo and 54 TLS gRPC trials completed **818,275 echoes and 782,543
RPCs** with zero client request errors. All 2,520 port counter readings
from 90 verbs trials matched independent snapshots, with no observed
increments. Both endpoints exited successfully. Successful RPCs do not
establish TLS `close_notify`. Offline replay reproduced the CSV and
Markdown summaries for all three archives byte for byte.

Before staging, the client's `current_rate` gauge went from zero to
100,000. Both links were active, both gauges then agreed, and neither
CM nor hardware event counters changed. Collection used the verified
idle state as its baseline.

After 52 trials the client had only three eligible 4 MiB blocks. The
controller stopped before NIC release, preserved the empty pre-launch
failure directory and finished the remaining 49 non-DPDK trials. One
manual compaction on the idle client increased the candidate count
from three to 35. The last seven DPDK trials then ran separately, in
their original relative order. No endpoint attempt was repeated.

All 12 DPDK trials used one queue per host with bidirectional VF traffic.
Both NICs returned to Linux after each handoff. The minimum eligible
counts before handoff were 146 on the server and four on the client.
Both boots, kernel taint, hugepage pools, aggregate RDMA resources and
installed hashes were unchanged. Temporary binaries were removed.

## Reproduction

The [UK South pair](../README.md#test-environment) ran Ubuntu 26.04.1 LTS
on `Standard_F2als_v7`, kernel `7.0.0-1024-azure`, with two physical cores
and 128 reserved 2 MiB hugepages per host. Verbs used `roceP30832p0s0/1`,
rdma-core `61.0-2ubuntu3` and the private CQ rearm backport. Only reference
rsocket used the patched librdmacm. Libfabric was 2.1.0. TCP and DPDK
25.11.3 used the secondary network. XDP remained
[excluded](../README.md#af_xdp-kernel-warning).

Controller `d409bea` used local native revision **`4213865`**, not its
submodule pin, libfabric-io `088603f` and dpdk-net `6c8cfe0`. The four
temporary release binaries matched the [depth-32 hashes](../archive/2026-12-29/matched-depth32.md#reproduction)
and the two protected DPDK binaries matched the
[installed pair](../archive/2026-12-29/matched-flavors.md#reproduction).
Both read rings used 4 KiB WRITEs and pipeline 43. Native tag 8 used a
128 KiB ring and 128 notifications; libfabric LFR2 used 256 notifications.
Rust rsocket used 128 KiB and send/receive depths of 384.

Equivalent grids on prepared hosts:

```sh
verbs=rsocket,rsocket-busy,rdma-read,rdma-read-fd,rdma-read-busy,rdma-send,rdma-send-fd,rdma-send-busy,rrsocket,rrsocket-fd,rrsocket-busy,fabric-read,fabric-read-busy,fabric-send,fabric-send-busy
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 1 --in-flight 1 --threads 1 --warmup 2 --duration 5 \
    --repeats 3 --flavor "$verbs" --mana-counters
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 1 --in-flight 1 --threads 1 --warmup 2 --duration 5 \
    --repeats 3 --flavor tcp
just bench sweep --profile standard --workload echo,grpc --payload 64 \
    --connections 1 --in-flight 1 --threads 1 --warmup 2 --duration 5 \
    --repeats 3 --flavor dpdk,dpdk-adaptive
```

The controller interleaved flavors rather than running these sweeps
sequentially. Python `Random(20261229)` shuffled fresh copies of the
non-XDP flavors in declaration order for echo and then gRPC. Orders
rotated left by six slots per subsequent round. Workload order was
echo/gRPC, gRPC/echo, echo/gRPC, subject to the deferrals above. The
controller separately required four non-CMA candidates per host using
`/proc/pagetypeinfo` before each DPDK handoff. The commands alone do
not implement this gate or perform manual compaction.
