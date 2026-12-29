# Native rrsocket vs librdmacm rsocket on Azure MANA

2026-12-27 UTC | [Test environment](../archive/2026-12-29/README.md#test-environment) | [FIFO experiment](#fifo-send-storage) | [Shutdown checks](#shutdown-and-interoperability) | [Reproduction](#reproduction)

**At two connections, native Rust `rrsocket` led on 64-byte throughput with
two workers, but used more client CPU per operation at every busy-poll
throughput load.** At 64 KiB the librdmacm `rsocket` reference led in all
four comparisons. The largest gap was one-worker echo: 4.490 vs 5.304 Gbit/s.
With one outstanding request and non-busy polling, the native client used
less CPU for both workloads.

These are matched, unpaced loads on one VM pair, **not independent peaks**
or CPU measurements at equal achieved rates. The timings include the FIFO
optimization but **predate the gRPC shutdown fix**. Two native gRPC attempts
failed; the tables use successful replacements. The later correctness runs
below do not replace any timings.

## Matched comparison

Both endpoints used the same implementation and worker count in each run.
The client and server ran on separate two-core `Standard_F2als_v7` VMs in
UK South, using primary MANA RoCEv2 port `roceP30832p0s0/1`. Both used the
private MANA CQ rearm backport. Only the reference loaded the patched
librdmacm. The native implementation uses system librdmacm for connection
management and implements the [rsocket v1 stream protocol](../../../../rdma-io/docs/design/rdma-io-v3/rrsocket.md)
in Rust. These are not stock rdma-core results.

Each value is the median of three accepted runs, with one second of warmup
and three measured seconds per run. The schedule rotated the load order
and alternated which implementation ran first. The 72 accepted samples
completed 46,646,983 echoes and 3,540,598 unary TLS RPCs with zero reported
errors. No planned loads were excluded. Latency percentiles are medians of
per-run percentiles, not pooled histograms.

### Latency

64 bytes, one connection, one worker per endpoint, one outstanding request.
The first polling option in each row is native, the second is the reference.
SharedFd and blocking `rpoll` are different ways of waiting for work.

| Workload | Polling | rrsocket p50 / p99 (us) | rsocket p50 / p99 (us) | rrsocket CPU us/op | rsocket CPU us/op |
|---|---|---:|---:|---:|---:|
| Echo | SharedFd / blocking | 339 / 360 | 315 / 328 | 11.96 | 38.98 |
| Echo | Busy / busy | 308 / 314 | 344 / 349 | 310.05 | 345.58 |
| gRPC | SharedFd / blocking | 309 / 328 | 416 / 436 | 24.86 | 61.05 |
| gRPC | Busy / busy | 328 / 396 | 376 / 382 | 331.53 | 376.79 |

SharedFd saved client CPU but did not always lower latency: native echo
p99 was 32 us higher than blocking rsocket. With busy polling, native gRPC
had a lower p50 but a higher p99.

### Busy-poll throughput and client CPU

Two connections. Depth is outstanding requests **per connection**. Both
implementations default to 128 KiB of send and receive storage per connection.
Native rrsocket reserves 384 sends (four for controls) and 388 receives
(384 DATA credits plus four control slots). The shared busy-poll CQs hold
1,024 entries per direction, so a third native connection would not fit.
The reference can run larger cohorts; its [peak results](../archive/2026-12-29/peak-throughput.md)
answer a different question.

Rate change is relative to rsocket, computed before rounding. CPU is client
process CPU time divided by completed operations, excluding server CPU.

| 64 B workload | Depth | Workers | rrsocket ops/s | rsocket ops/s | Rate change | rrsocket CPU us/op | rsocket CPU us/op |
|---|---:|---:|---:|---:|---:|---:|---:|
| Echo | 256 | 1 | 1,252,407 | 1,285,427 | -2.6% | 0.798 | 0.778 |
| Echo | 256 | 2 | 1,351,256 | 1,245,805 | +8.5% | 1.436 | 1.068 |
| gRPC | 16 | 1 | 82,909 | 89,599 | -7.5% | 12.061 | 11.161 |
| gRPC | 16 | 2 | 87,213 | 84,394 | +3.3% | 22.087 | 19.986 |

Payload Gbit/s counts one direction: `ops/s * 65536 * 8 / 1e9`. For gRPC
the payload is the request name, excluding the reply's `Hello ` prefix,
HTTP/2 framing and TLS overhead.

| 64 KiB workload | Depth | Workers | rrsocket Gbit/s | rsocket Gbit/s | Rate change | rrsocket CPU us/op | rsocket CPU us/op |
|---|---:|---:|---:|---:|---:|---:|---:|
| Echo | 4 | 1 | 4.490 | 5.304 | -15.3% | 116.374 | 98.853 |
| Echo | 4 | 2 | 4.650 | 4.859 | -4.3% | 216.501 | 167.260 |
| gRPC | 4 | 1 | 4.160 | 4.675 | -11.0% | 126.045 | 112.519 |
| gRPC | 4 | 2 | 4.477 | 4.502 | -0.6% | 220.964 | 170.801 |

The narrower two-worker bandwidth gap reflects both native throughput
increasing and reference throughput decreasing. For native 64 KiB echo,
the second worker added only 3.6% bandwidth while raising client CPU per
echo by 86%. Three short runs per cell cannot establish a durable advantage
for small differences such as the 0.6% gRPC gap.

## FIFO send storage

Before the FIFO change, 24 mixed-peer busy-poll echo runs varied the client
and server independently. With two workers and two connections, switching
only the client from rsocket to rrsocket increased CPU per echo in all six
pairs at each size. The median paired increase was 57.1% at 64 B/depth 256
and 30.8% at 64 KiB/depth four. Separate native client `perf` profiles
at 997 Hz attributed 9.88% of 64-byte samples to acquiring registered
ranges and 4.54% to releasing leases, versus 0.18% and 0.11% at 64 KiB.

Native rrsocket collects DATA completions in posting order. It can therefore
reserve and return registered send bytes with FIFO cursors instead of
scanning all live ranges. The following **native vs native** experiment
alternated the original and FIFO builds, changing both endpoints together.
It used the same two-connection echo loads and timing as above. Wins count
pairs in which FIFO delivered more echoes/s.

| Payload / depth | Workers | Original echoes/s | FIFO echoes/s | Rate change | CPU us/echo, original to FIFO | Wins |
|---|---:|---:|---:|---:|---:|---:|
| 64 B / 256 | 1 | 969,735 | 1,236,671 | +27.5% | 1.031 to 0.809 | 6/6 |
| 64 B / 256 | 2 | 1,256,385 | 1,391,017 | +10.7% | 1.553 to 1.407 | 5/6 |
| 64 KiB / 4 | 1 | 9,201 | 9,080 | -1.3% | 108.60 to 110.36 | 4/8 |

The 40 runs completed 88,814,464 echoes without reported errors. FIFO
improved deep small-message throughput, not large-message bandwidth.
Neither [busy-poll driver experiment](ring-posting.md#rrsocket-busy-polling)
was retained. The comparison above uses one CQ sweep per driver turn.

## Shutdown and interoperability

Two of 74 timing attempts failed on native gRPC clients with work completion
status 21, vendor `0x3ff`: 64 B SharedFd latency and 64 KiB busy polling
with one worker. Both were second repetitions. The original logs did not
identify which operation failed. No reference or echo attempt failed.

A separate five-connection SharedFd reproduction identified the failing
operation: after completing SHUTDOWN, the client posted DISCONNECT when
Tonic released the stream. The peer was already disconnecting. The trace
showed no CM failure. It does not establish the firmware cause or prove that
the two uninstrumented failures were identical.

Both native gRPC roles now [drain on release](../../../../rdma-io/docs/design/rdma-io-v3/rrsocket.md#grpc-connection-release):
finish write shutdown, discard abandoned input and return credits until
peer EOF. This avoids a competing second close without suppressing WC 21.
The benchmark bounds each drain to four seconds from release, or less if
the benchmark deadline expires first. Transport success does not confirm
TLS `close_notify`.

| Separate native gRPC checks | Trials passed | Connections | Completed RPCs |
|---|---:|---:|---:|
| Drain enabled, retirement tracing | 25/25 | 90 | 1,716,254 |
| Drain enabled, ordinary release build | 12/12 | 39 | 708,569 |
| Later driver fixes and per-connection deadline | 15/15 | 54 | 1,055,769 |

None of the 180 instrumented endpoint traces showed a follow-up DISCONNECT
after SHUTDOWN. Each campaign covered SharedFd at one and five connections
(64 B/depth one), dedicated FD at eight (64 B/depth four), and busy polling
at two (64 KiB/depth four, one and two workers). No RPC errors were reported.

The final build also passed six echo trials (189,456 echoes): all four
native/reference client-server pairings at 65,537 bytes with busy polling,
plus native SharedFd and dedicated FD at 4,097 bytes. All 21 final cross-host
trials produced clean server shutdown events. Three live integration tests
covered abandoned partial reads, wrapped vectored writes and half-close
with a reply larger than the window. These MANA checks did not exercise the
two RXE-only regressions for uncertain control posts and early peer retirement.

No new kernel warnings, RDMA counter changes or residual resources were
observed in the matched comparison or final checks. Kernel taint stayed at
0 on the server and 512 on the client (pre-existing). Staging did not
replace the installed endpoints.

## Reproduction

The SSH runs used temporarily staged release binaries on the
[Azure VM pair](../archive/2026-12-29/README.md#test-environment) with Ubuntu rdma-core
`61.0-2ubuntu3` and the [private libraries](../archive/2026-12-29/README.md#measured-software).
The following sweeps describe the 72 timing samples on hosts prepared
with matching binaries. They reproduce the loads, not the custom interleaving
or replacement of failed attempts. Add `--dry-run` to preview offline.

```sh
export RUST_LOG=warn
just bench sweep --workload echo,grpc --flavor rrsocket,rsocket,rrsocket-busy,rsocket-busy \
    --threads 1 --connections 1 --payload 64 --in-flight 1 --warmup 1 --duration 3 --repeats 3
for workers in 1 2; do
    just bench sweep --workload echo --payload 64 --in-flight 256 \
        --flavor rrsocket-busy,rsocket-busy --connections 2 --threads "$workers" --warmup 1 --duration 3 --repeats 3
    just bench sweep --workload grpc --payload 64 --in-flight 16 \
        --flavor rrsocket-busy,rsocket-busy --connections 2 --threads "$workers" --warmup 1 --duration 3 --repeats 3
    just bench sweep --workload echo,grpc --payload 65536 --in-flight 4 \
        --flavor rrsocket-busy,rsocket-busy --connections 2 --threads "$workers" --warmup 1 --duration 3 --repeats 3
done
```

<details>
<summary>Source revisions and staged SHA-256 digests</summary>

The three timing plans recorded net-bench `a799fe5-dirty` and rdma-io
`761cc92`. The FIFO A/B used `ab4c197-dirty` with `78a0bbb` and the patch
committed as `761cc92`. Its FIFO binaries matched the timing plans exactly.
The earlier mixed-peer and profile runs used `025810e-dirty` and the same
original binary hashes. Each line below identifies the server or client
executable, not a hash of the controller.

```text
dc12e9605ffe0d7dcc27d7d33c180d236c638cfccbd6763bb948892774b5ef44  original server
e71f00d70b265d12f06f5eb4011c519a4bd78df1aca3b9e012f9cb289c480eab  original client
b153c60ebece4fc62bbf88b493e0baa4f47efae67234ee816f1d305c8acff9a1  FIFO server
212a9ad4006265d97685e1156d6a14222ca0218be37880ffaefed965b0150921  FIFO client
```

The first drain checks used patches over `a799fe5` / `761cc92`, first
with tracing, then without it (runtime changes committed as `c9a0d61` /
`4dfdcd8`). The final qualification used `d2a312f` plus the deadline
patch committed as `1b406c5`, with rdma-io `bddaafe`.

```text
e9930fc0f24896c604d03394b5d9c146fe80f9bbeb241d04063c5ec8b7e25490  traced server
36ecf3287cabb83e27070a4074db823aa448208116348fa5f62307570e5a9dee  traced client
531bb6f32ebc61d3fce4141abf998d88627cdfadf3a2214f899fce82551dd3b0  drain server
c87ae109a4396ed745fadb840f2123ed1dfdba8fa9a99c6683fe5455cfc80414  drain client
7d1108db4a3fa76f7d353be0a0ed5dcf9c79b4513cedcb1ea41c639040a5532a  final server
f150d1d9bc652760e2f0870d35f3464c6003a16442c13b4fa1afdc0ee6a6e6fc  final client
```

</details>
