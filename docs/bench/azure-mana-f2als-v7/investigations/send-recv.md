# Azure MANA: SEND/RECV readiness and pipeline sizing

2026-12-28 UTC | [Environment](../archive/2026-12-29/README.md#test-environment) | [Libfabric protocol](../../../../libfabric-io/docs/protocol/send-recv.md) | [Native protocol](../../../../rdma-io/docs/protocol/send-recv.md)

**Posting receives before establishment fixed startup in these tests, but
did not keep an eight-slot window from emptying under load.** With both
peers already preposting, sizing the send and receive pools for the request
pipeline raised median throughput by 4.16x at echo depth 32, 18.11x at
depth 128 and 9.1% for TLS gRPC at depth 16. No receiver-not-ready (RNR)
events or requester timeouts were observed with the new sizing. The cost
was longer connection setup at higher depths and more memory for gRPC.

## Two different causes of RNR

1. **Startup.** The old libfabric driver posted receives on its first
   poll. A peer could send before that poll. In a separate 16-run
   comparison, posting the whole window before `fi_connect` or `fi_accept`
   reduced client pre-traffic requester RNRs from 5 to 0 and timeouts
   from 4 to 0. Median time for the first echo exchange across two
   connections fell from 975.4 to 4.9 ms. This was an early prototype
   against libfabric `68991f7`, before the final API cleanup.
2. **Traffic.** A completed SEND frees local storage, not a remote receive.
   The receiver retains its slot until the application consumes or discards
   the last byte. In a separate 40-run depth-32 echo sweep, all 24 runs
   with 8, 16 or 24 receives had workload RNRs; none of the 16 with 32 or
   40 did. Enlarging only the receive pool was not a complete solution:
   with eight sends, median p99 rose from 694.5 us at eight receives to
   1,365.5 us at 32. This is not a universal receive-depth threshold.

## Matched sizing comparison

Each endpoint used two workers. For each load, four pairs ran in balanced
order, each variant first twice. Each trial had one second of warmup and
three seconds of unpaced measurement. Rates and percentiles are medians
of four per-run values; ratios divide the medians. The acceptance target
was at least 95% of control throughput on **each** load. All four passed.

Both variants preposted the complete receive window on both peers:

- **Fixed:** eight sends and eight receives, each 64 KiB.
- **Sized:** for per-connection `--in-flight` depth `n`, use `n + 1`
  sends and `max(8, 2*n)` receives plus three on the connector or two on
  the acceptor. Echo buffers hold one payload up to 64 KiB. TLS gRPC
  keeps 64 KiB buffers. The combined completion queue reserves the sum
  of the two depths. Insufficient provider capacity fails setup.

This compares the **whole policy**, not just receive count. Send capacity,
CQ sizing and, for echo, buffer size changed too. The library's default
configuration is not the benchmark's depth-derived configuration.

### Busy-poll echo

`fabric-send-busy`, 64 B per request, two connections. Each row covers
four trials. Peak depth is the range of the maximum outstanding request
count reached by each of the eight connections, not an average.

| Depth | Pools | Echoes/s | p99 (us) | Peak depth | Worst reply gap (ms) | Client requester RNRs / timeouts | Connect (ms) |
|---:|---|---:|---:|---:|---:|---:|---:|
| 4 | Fixed | 24,402 | 363.5 | 4 | 4.126 | 0 / 0 | 58.1 |
| 4 | Sized | 23,893 | 344 | 4 | 30.101 | 0 / 0 | 44.7 |
| 32 | Fixed | 48,409 | 623 | 17-26 | 915.404 | 103 / 2 | 48.9 |
| 32 | Sized | 201,172 | 354.5 | 32 | 3.326 | 0 / 0 | 87.8 |
| 128 | Fixed | 44,629 | 709.5 | 18-25 | 1,035.163 | 74 / 2 | 54.7 |
| 128 | Sized | 808,404 | 352.5 | 128 | 5.016 | 0 / 0 | 221.4 |

The fixed pools never reached depth 32 or 128. The sized pools reached
the requested depth on every connection and won all eight deeper pairs.
At depth 4, median throughput was 2.1% lower despite winning three pairs;
the worst gap increased without a corresponding RNR or timeout.

The client checked a 131,089-byte pattern on each connection before
warmup. During traffic, the ordinary histogram counts requests issued
after warmup and completed before cutoff. The separate reply-gap probe
includes the first reply, warmup and drain. Five gaps of at least 100 ms
occurred with fixed pools and none with sized pools. The table counts
client requester events during traffic and drain; the server also had 34
requester RNRs and one timeout with fixed pools, none with sized pools.
Connect time covers both connections, excluding the first exchange.

### FD TLS gRPC

`fabric-send`, four connections, 16 concurrent unary RPCs per connection,
64 B request name. The sized client had 17 send and 35 receive slots per
connection; the server had 17 and 34. Sized won all four pairs.

| Metric | Fixed | Sized |
|---|---:|---:|
| RPC/s | 122,604 | 133,716 |
| p50 / p99 / p99.9 (us) | 508 / 794 / 1,324.5 | 468.5 / 711.5 / 942 |
| Worst RPC including warmup (ms) | 3.746 | 2.416 |
| Client CPU (us/RPC) | 14.21 | 13.22 |
| Client / server requester RNRs | 79 / 29 | 0 / 0 |
| Connect all four (ms) | 117.5 | 196.3 |
| TLS channel setup (ms) | 9.8 | 9.7 |
| Total readiness (ms) | 127.8 | 205.9 |
| Client peak RSS (MiB) | 33.0 | 42.1 |

Readiness is the median of each trial's combined time, not the sum of
two medians. Most of the increase occurred before TLS. The client's
configured slot storage grew from 4 to 13 MiB across four connections.
The benchmark uses the byte streams directly, not the standalone Tonic
adapter. Successful server shutdown does not establish TLS `close_notify`.

## Checks and scope

All 24 echo and eight RPC trials passed request-count and server lifecycle
checks: 13,922,832 echoes and 3,093,431 RPCs, zero reported request errors.
The client sampled port counters around setup, the pre-traffic check and
traffic through drain. Neither variant had client setup RNRs or timeouts.
Both hosts returned to their idle RDMA resource counts. Port totals are not
per-connection traces. These short runs do not establish peer flow control:
a sender can still exhaust a slow reader's finite receive pool.

A separate 12-run `rdma-send-busy` check at native `6473a70` measured
25,698, 203,137 and 804,982 median echoes/s at depths 4, 32 and 128.
No RNRs or timeouts were observed. This was not a paired comparison
against libfabric.

## Measured revisions

The sizing trials used isolated release builds with matching client
diagnostics within each comparison. The production sources correspond to
net-bench `8521dd2` / libfabric `906a190` (fixed) and net-bench `02c7e97`
/ libfabric `0ab0769` (sized). Both used libfabric 2.1.0 verbs and the
[private MANA CQ rearm backport](../archive/2026-12-29/README.md#test-environment). The echo
and gRPC probes differed; do not pool them or the earlier prototype runs.

| Local evidence ID | Coverage |
|---|---|
| `20261228T082453Z-send-sweep` | Independent RX/TX sweep |
| `20261228T151928Z-send-ready` | Initial preposting comparison |
| `20261228T161800Z-native-send` | Native echo check |
| `20261228T183544Z-fabric-sizing` | Paired libfabric echo |
| `20261228T185228Z-fabric-sizing-grpc` | Paired libfabric TLS gRPC |
