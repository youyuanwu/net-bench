# Current Azure MANA campaign

The [January 1, 2027 HTTP/3 comparison](http3.md) measured five QUIC
flavors against a fresh HTTP/2 TCP baseline on a same-zone PPG pair.
Its results and attempt counts are separate from the December campaign.

All six phases of the December campaign ran on December 29-30, 2026. Across 2,056 attempts,
2,045 accepted measurements recorded 1,718,203,909 echoes and 218,800,082
RPCs with zero client request errors. These counts include discovery
probes, not just ranked results. The reports retain all 11 failed attempts.
Only reference `rsocket-busy` in the 64-byte echo search remains unranked.

| Date (UTC) | Case | Coverage |
|---|---|---|
| 2027-01-01 | [gRPC over HTTP/3](http3.md) | Five QUIC flavors and TCP; latency, matched loads, fixed-rate CPU, scaling, peaks and exclusions |
| 2026-12-30 | [Peak TLS gRPC bandwidth](grpc-peak-bandwidth.md) | 64 KiB request names, 356 attempts, 18 confirmed flavors |
| 2026-12-30 | [Peak echo bandwidth](peak-bandwidth.md) | 64 KiB echo, 362 attempts, 18 confirmed flavors |
| 2026-12-30 | [Peak TLS gRPC throughput](grpc-peak-throughput.md) | 64-byte request names, 335 attempts, 18 confirmed flavors |
| 2026-12-30 | [Peak echo throughput](peak-throughput.md) | 64-byte echo, 314 original attempts plus 41 two-worker follow-ups; 17 confirmed, one unranked |
| 2026-12-30 | [Fixed-rate CPU efficiency](efficiency.md) | 216 trials across 18 flavors, 64-byte echo and TLS gRPC at 5,000 and 10,000 requests/s |
| 2026-12-30 | [Matched bandwidth](matched-bandwidth.md) | 108 trials across 18 flavors, 64 KiB echo and TLS gRPC at depth 4 |
| 2026-12-30 | [Matched throughput](matched-throughput.md) | 216 trials across 18 flavors, 64-byte echo and TLS gRPC at depths 4 and 32 |
| 2026-12-29 | [Single-request latency](latency.md) | 108 trials across 18 flavors, 64-byte echo and TLS gRPC at depth 1 |

The previous
[depth-32 scoreboard](../archive/2026-12-29/matched-depth32.md) and
[full collection](../archive/2026-12-29/README.md) are archived separately.

The new round covers echo and TLS gRPC: latency, CPU efficiency, peak
throughput, peak bandwidth and matched comparisons. Check the
[environment and exclusions](../README.md) before collecting results.
Keep measured settings and build identities with each report following
the [publication guide](../../README.md#publishing-a-standalone-collection).
