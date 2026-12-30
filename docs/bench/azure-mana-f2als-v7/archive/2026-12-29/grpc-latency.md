# Latency: unary gRPC over TLS

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md) | Collection `20261225T171017.870096Z`

**`rsocket-busy` had the lowest median latency: 324 us p50 and 331 us
p99.** It used one full client core. Among the non-busy flavors,
`fabric-read` measured 341 us p50 and 359 us p99 at 7.8% of a core.
Its median p99 was 37 us below kernel TCP's 396 us. The RDMA paths'
repeat ranges overlapped, so the medians do not establish a consistent
winner among them.

## Load configuration

| Request name | Total connections | In-flight RPCs per connection | Workers per endpoint | Warmup | Measurement | Repeats per flavor |
|---|---:|---:|---:|---:|---:|---:|
| 64 B | 1 | 1 | 1 | 2 s | 5 s | 3 |

The client waited for each [Greeter](../../../../../crates/bench-common/proto/greeter.proto)
`SayHello` reply before sending the next request. The request name was
64 ASCII bytes; the reply contained the same name prefixed by `Hello `
(70 bytes total before encoding). Latency is the client round trip,
including protobuf, HTTP/2 and TLS processing on an established connection.
Connection setup and the TLS handshake preceded warmup. There was no
rate limit or concurrent multiplexing. RPC/s here is not peak throughput.

## Results

Each column is the median of three runs, not a pooled distribution.
CPU is client process time per completed RPC or as a percentage of one
core. Peak RSS is the client process high-water mark. The TCP reference
is the `tcp` row in this sweep, not the earlier smoke test or raw echo.

### Regular and adaptive polling

| Flavor | p50 (us) | p99 (us) | RPC/s | CPU (us/RPC) | CPU % | Peak RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 369 | 396 | 2,697.6 | 23.725 | 6.4 | 15.28 |
| `rdma-read` | 345 | 361 | 2,893.0 | 25.783 | 7.2 | 17.26 |
| `fabric-read` | 341 | 359 | 2,921.4 | 26.700 | 7.8 | 17.18 |
| `rsocket` | 344 | 389 | 2,885.6 | 60.935 | 17.6 | 17.16 |
| `dpdk-adaptive` | 406 | 428 | 2,448.2 | 21.240 | 5.2 | 18.66 |

Native RDMA and libfabric differed by only 4 us at p50 and 2 us at p99.
Blocking rsocket had a similar p50 but used more than twice the client CPU
per RPC. Adaptive DPDK used the least CPU per RPC, but had the highest
median p50 and p99. These CPU costs are at each flavor's achieved rate,
not a fixed-rate efficiency comparison.

### Busy polling

| Flavor | p50 (us) | p99 (us) | RPC/s | CPU (us/RPC) | CPU % | Peak RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| `rdma-read-busy` | 342 | 349 | 2,915.4 | 343.006 | 100.0 | 17.25 |
| `fabric-read-busy` | 344 | 350 | 2,899.8 | 344.851 | 100.0 | 17.22 |
| `rsocket-busy` | 324 | 331 | 3,072.4 | 325.182 | 100.0 | 17.05 |
| `dpdk` | 382 | 398 | 2,609.4 | 383.230 | 100.0 | 18.55 |

Busy polling reduced median p99 by 12 us for native RDMA, 9 us for
libfabric, 58 us for rsocket and 30 us for DPDK relative to their
non-busy rows. Busy DPDK's p99 was within 2 us of kernel TCP's, despite
using a full client core.

### Repeat variability

Each cell is **p50 / p99** in microseconds. The collector ran all three
repeats of each flavor before moving to the next row. Columns are not
paired trials.

| Flavor | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|
| `tcp` | 366 / 396 | 369 / 391 | 421 / 443 |
| `rdma-read` | 308 / 325 | 345 / 361 | 378 / 401 |
| `fabric-read` | 357 / 375 | 341 / 359 | 272 / 291 |
| `rsocket` | 344 / 366 | 415 / 438 | 343 / 389 |
| `dpdk-adaptive` | 406 / 422 | 406 / 453 | 406 / 428 |
| `rdma-read-busy` | 342 / 349 | 378 / 385 | 290 / 297 |
| `fabric-read-busy` | 399 / 403 | 327 / 334 | 344 / 350 |
| `rsocket-busy` | 324 / 331 | 324 / 330 | 359 / 368 |
| `dpdk` | 381 / 401 | 382 / 397 | 382 / 398 |

For example, native busy-poll p99 ranged from 297 to 385 us, a much
larger spread than the 12 us difference between its two polling medians.
DPDK's p50 varied by at most 1 us within each mode.

## Reproduction

```sh
just bench sweep --profile standard --workload grpc --payload 64 \
    --connections 1 --in-flight 1 --threads 1 \
    --flavor tcp,rdma-read,fabric-read,rsocket,dpdk-adaptive,rdma-read-busy,fabric-read-busy,rsocket-busy,dpdk \
    --output build/bench/grpc-latency
```

Both endpoints used the same flavor. All used Tonic 0.14.11 and OpenSSL
3.5.5. DPDK used queue-local Hyper HTTP/2 connections rather than Tonic
channels. Its adaptive mode armed MANA VF interrupts after eight idle
turns. Native `rdma-read` used SharedFd, `fabric-read` used a dedicated
FD and `rsocket` used a blocking poll thread.

See the [environment and deployment hashes](README.md#measured-software).
TCP and DPDK used the secondary NIC, while RDMA used the primary NIC
with the private MANA provider. Only rsocket also used the patched
librdmacm. This is an end-to-end comparison, not an isolated measurement
of TLS overhead or polling cost.

## Validation

- **27/27 samples passed, 378,073 completed RPCs, zero reported client
  errors.** No preflight exclusions, failed attempts, retries or manual
  recovery. AF_XDP was deliberately omitted because of the
  [MANA kernel warning](README.md#af_xdp-kernel-warning).
- All servers reported successful shutdown. This does not verify a TLS
  `close_notify` exchange. Offline replay reproduced the Markdown report
  and CSV byte for byte.
- Client `requester_rnr_nak` and server `responder_rnr_nak` each rose by
  three. These port-wide receiver-not-ready notifications cannot be
  attributed to a particular flavor. Timeouts, retry exhaustion and fatal
  errors did not increase. No new kernel warnings were found on either VM.
- Both DPDK endpoints recorded bidirectional VF traffic in all six runs.
  EAL reported no free 1 GiB hugepages; the hosts use 2 MiB pages.
  Both data NICs returned to `hv_netvsc` with their original addresses,
  routes, two VF channels and RSS tables. RDMA resources returned to
  baseline and all 128 hugepages were free on each VM.
