# Latency: 64-byte echo

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md) | Collection `20261225T004117.202157Z`

`fabric-read` had the lowest median round-trip latency: **337 us p50
and 357 us p99**. Its median p99 was 20 us below kernel TCP's 377 us.
The repeat ranges overlapped, so this difference did not hold consistently.
Kernel TCP used the least client CPU per request at **9.438 us/op**.

## Load configuration

| Payload | Total connections | In-flight depth per connection | Workers per endpoint | Warmup | Measurement | Repeats per flavor |
|---|---:|---:|---:|---:|---:|---:|
| 64 B | 1 | 1 | 1 | 2 s | 5 s | 3 |

Depth 1 means the client waited for the complete echo before sending the
next request. There was no pipelining, rate limit or TLS.

## Results

**Provisional `xdp-adaptive` row:** both hosts logged a [MANA kernel
warning](README.md#af_xdp-kernel-warning) in all three runs. Its effect
on latency and CPU cost was not measured.

Each metric is the median of three runs. Percentiles are not pooled.
CPU and peak resident memory are client-side only. CPU % is the share
of one core used by the client process during measurement.

| Flavor | p50 (us) | p99 (us) | Req/s | CPU (us/op) | CPU % | Peak RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 362 | 377 | 2,750.0 | 9.438 | 2.4 | 9.29 |
| `rdma-read` | 357 | 379 | 2,761.8 | 11.594 | 3.2 | 11.58 |
| `fabric-read` | 337 | 357 | 2,942.8 | 10.194 | 3.0 | 8.36 |
| `rsocket` | 349 | 360 | 2,853.2 | 39.254 | 11.2 | 11.29 |
| `dpdk-adaptive` | 391 | 404 | 2,549.6 | 11.767 | 3.0 | 10.00 |
| `xdp-adaptive` | 392 | 417 | 2,538.0 | 47.281 | 12.0 | 9.14 |

### Repeat variability

Each cell shows **p50 / p99** in microseconds. The collector ran each row
three times before starting the next, in the order shown. Columns are
not paired trials.

| Flavor | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|
| `tcp` | 399 / 412 | 276 / 288 | 362 / 377 |
| `rdma-read` | 394 / 413 | 337 / 357 | 357 / 379 |
| `fabric-read` | 392 / 413 | 286 / 307 | 337 / 357 |
| `rsocket` | 422 / 435 | 349 / 360 | 279 / 300 |
| `dpdk-adaptive` | 391 / 406 | 391 / 401 | 391 / 404 |
| `xdp-adaptive` | 392 / 419 | 392 / 417 | 392 / 416 |

Kernel TCP's p99 ranged from 288 to 412 us, and the three RDMA paths
also varied substantially. DPDK and AF_XDP had more stable p99 values
(401-406 and 416-419 us). Their median p50 values differed by only 1 us,
but AF_XDP consumed about four times the client CPU per request.

## Method

```sh
just bench collect --case latency
```

The standard profile ran all six default flavors over SSH with the same
flavor on both hosts. Request rate at depth 1 is not peak throughput.
The reference is `tcp` at this same load, not a separately tuned TCP run.

- `tcp` used Tokio readiness, `rdma-read` used SharedFd, `fabric-read`
  used a dedicated FD, and `rsocket` used a blocking poll thread.
- Both adaptive endpoints waited after **eight consecutive idle rounds**.
  DPDK armed MANA VF RX interrupts while keeping packet I/O on NetVSC.
  AF_XDP waited for socket readiness. Equal round counts do not imply
  equal spin times or CPU costs.

See the [host configuration and deployment hashes](README.md) for the
split NIC routes and private MANA and rsocket fixes. The [busy-poll
collection](latency-busy.md) used the same load but ran separately with
different DPDK and XDP binaries. It is not a paired test of polling modes.

## Validation

- **18/18 samples passed, 250,096 requests, zero errors.** No exclusions,
  failed attempts or manual recovery. The report was regenerated offline
  from the archived samples.
- The client `requester_rnr_nak` and server `responder_rnr_nak` counters
  each increased by two. These port-wide receiver-not-ready notifications
  cannot be attributed to a particular flavor. Timeouts, retry exhaustion
  and fatal errors did not increase. RDMA resources returned to baseline.
- Both endpoints logged the eight-round threshold in every adaptive run.
  DPDK verified bidirectional VF traffic. It reported no free 1 GiB
  hugepages; the hosts used 2 MiB pages. libbpf skipped XDP metadata
  sections. Both AF_XDP endpoints recorded RX wakeups and zero drops,
  ring-full events, empty fill rings or invalid descriptors.
- Both data NICs returned to `hv_netvsc` with their original addresses,
  routes, two VF channels and RSS tables. No XDP program remained attached.
