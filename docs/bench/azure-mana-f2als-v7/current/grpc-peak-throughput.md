# Peak throughput: 64-byte unary gRPC over TLS

2026-12-30 UTC | [Azure MANA environment](../README.md) | [Interruptions](#interruptions) | [Reproduction](#reproduction)

**Both DPDK modes reached about 380,000 RPC/s** with two workers,
32 connections and 10 concurrent RPCs per connection. Adaptive DPDK's
median was 0.66% higher, but the repeat ranges overlapped. Its 382,010
RPC/s was 2.74 times the independently tuned TCP rate and 1.50 times
the fastest verbs rate, `fabric-read-busy`.

## Best confirmed loads

All 18 flavors completed confirmation. Every winner used **two workers
per endpoint**. Connections are totals; depth is per connection. Rates,
client p99 and client CPU time are medians of three fresh confirmations.
Min-max spans the three rates. The request name was 64 bytes; the reply
string was 70 bytes before encoding.

| Flavor | Connections | Depth | RPC/s | Min-max RPC/s | p99 us | CPU us/RPC |
|---|---:|---:|---:|---:|---:|---:|
| `dpdk-adaptive` | 32 | 10 | 382,010 | 380,676-382,118 | 1,072 | 5.183 |
| `dpdk` | 32 | 10 | 379,517 | 378,892-385,981 | 1,180 | 5.217 |
| `fabric-read-busy` | 4 | 64 | 254,458 | 233,348-258,362 | 1,342 | 7.821 |
| `rsocket-busy` | 16 | 10 | 233,521 | 233,406-234,783 | 960 | 8.410 |
| `rdma-send` | 4 | 64 | 228,889 | 219,892-231,713 | 1,665 | 8.423 |
| `rsocket` | 10 | 64 | 225,819 | 225,574-227,043 | 5,463 | 8.573 |
| `rdma-read-fd` | 6 | 64 | 224,174 | 214,629-224,251 | 2,821 | 8.651 |
| `rdma-read-busy` | 4 | 64 | 223,023 | 219,336-228,650 | 1,891 | 8.717 |
| `rdma-read` | 4 | 64 | 221,982 | 217,574-223,800 | 1,847 | 8.703 |
| `fabric-read` | 6 | 64 | 219,526 | 207,684-221,513 | 4,143 | 8.901 |
| `rrsocket` | 5 | 40 | 215,850 | 215,810-217,818 | 1,349 | 8.978 |
| `rdma-send-busy` | 7 | 64 | 214,829 | 210,893-217,120 | 3,793 | 9.049 |
| `rdma-send-fd` | 6 | 64 | 214,640 | 210,717-223,783 | 2,907 | 9.029 |
| `fabric-send` | 8 | 64 | 213,847 | 212,667-215,564 | 4,823 | 8.745 |
| `rrsocket-fd` | 4 | 64 | 211,756 | 211,195-213,490 | 1,927 | 9.076 |
| `rrsocket-busy` | 2 | 64 | 182,628 | 181,770-183,440 | 1,141 | 10.721 |
| `fabric-send-busy` | 8 | 40 | 177,336 | 169,899-177,592 | 13,183 | 11.172 |
| `tcp` | 4 | 64 | 139,398 | 134,509-140,244 | 3,229 | 13.716 |

- Reference `rsocket-busy` had the lowest p99 among winners. It led
  native busy read-ring by 4.71% at their respective best loads, not
  the 21.06% seen at [matched depth 32](matched-throughput.md#depth-32).
  The reference's [echo confirmation fault](peak-throughput.md#reference-rsocket-busy-poll-fault)
  did not recur here. Rust `rrsocket` is a separate implementation.
- The three native read-ring medians were within 1% of each other.
  Shared FD at four connections and depth 40 reached 220,199 RPC/s,
  retaining 99.20% of its depth-64 rate while reducing p99 from 1,847
  to 1,019 us. The two rate ranges overlapped.
- These are the best tested loads, not hardware limits. Several winners
  reached the maximum depth. The CPU column compares different achieved
  rates; see [fixed-rate efficiency](efficiency.md) for equal offered loads.

## Interruptions

**Attempt 122 failed during connection setup.** The original `rdma-send`
search used 4 and 15 connections at depths 16 and 64. With one worker,
15 connections and depth 64, ten connections established before the server
rejected the eleventh. The server reported ibverbs protocol error 71 and
MANA logged `HWC: Failed hw_channel req: 0xc000009a`. The client saw CM
rejection status 28. Both endpoints exited with errors and no measurement.
The evidence does not establish which resource, if any, was exhausted
or what connection count is safe.

After both hosts returned to idle and passed fresh checks, a separate
`rdma-send` search started at 4 and 8 connections. Its six earlier probes
did not enter selection or ranking. The remaining SEND/RECV grids were
also capped at eight connections, or seven for native busy polling. The
failed load was not retried.

**Attempt 320 completed but paused during validation.** Two server
AppArmor status messages reported that the `rsyslogd` profile was unchanged
and replacement was skipped. All 32 connections reconciled, both endpoints
exited cleanly and the port counters were unchanged. The original
127,104-RPC `rsocket-busy` probe was validated and retained, not rerun.
Before resuming, the controller stopped twice without launching endpoints:
once on an audit suppression notice and once on rereading that same log
entry. Fresh checks from the verified log offset passed. The remaining
15 measurements completed in the original search.

## Validation

- 335 attempts yielded 186 accepted discovery probes, 40 refinements,
  108 confirmations and one setup failure. The 334 accepted samples
  completed 158,120,064 RPCs with zero client request errors, including
  991,115 RPCs from the six probes outside the completed searches.
  Offline replay of all 18 completed searches reproduced both CSVs and
  the Markdown reports byte for byte.
- All 7,896 MANA readings from 282 accepted verbs trials and 28 from
  the failed setup matched independent snapshots. None of the seven
  monitored hardware counters increased. The CM rejection and hardware
  channel error were observed separately. Eleven discovery probes had
  maximum RPC latency at least 100 ms; no refinement or confirmation did.
  Successful RPCs do not establish TLS `close_notify`.
- All 32 DPDK trials showed bidirectional VF traffic. Clients split
  connections evenly across active queues. Of 24 two-queue server trials,
  15 had uneven splits; all were retained. Both NICs returned to Linux
  after every handoff. Minimum eligible 4 MiB block counts were 144
  server and nine client at the [four-block gate](latency.md#reproduction).
  No compaction was needed.
- Both hosts finished with unchanged boots, zero kernel taint, 128 free
  2 MiB hugepages, unchanged aggregate RDMA resources and installed hashes.
  Temporary endpoints were removed.

## Reproduction

The [UK South pair](../README.md#test-environment) used `Standard_F2als_v7`
with two physical cores per VM, Ubuntu 26.04.1 LTS and kernel
`7.0.0-1024-azure`. Verbs used `roceP30832p0s0/1` with the private MANA
CQ rearm backport. Only reference rsocket used patched librdmacm. TCP
and DPDK used the secondary NIC. XDP remained
[excluded](../README.md#af_xdp-kernel-warning).

The [six endpoint hashes, providers and ring settings](latency.md#reproduction)
were unchanged: controller `d409bea`, local native `4213865` rather than
the parent pin, libfabric-io `088603f` and dpdk-net `6c8cfe0`. Native
read-ring retained 128 KiB and 4 KiB WRITEs. SEND/RECV used 64 KiB slots:
at depth `d`, `d + 1` sends and `max(2*d, 8)` receives plus three client
or two server control slots. DPDK used one queue per worker.

The [peak controller](../../../../README.md#peak-discovery) probed one
and two workers per endpoint with unpaced traffic. Discovery and refinement
used 1 s warmup and 1 s measurement. Refinement tested adjacent integer
midpoints on one axis at a time at the fastest probe's worker count.
The two fastest distinct probes advanced to three new runs each (2 s
warmup, 5 s measurement). Only the confirmation medians determined rank.

Equivalent example for the completed searches below. Substitute each
flavor and its axes, omitting `--mana-counters` for TCP and DPDK. The
command alone does not implement the additional host and handoff checks.

```sh
just bench peak --workload grpc --payload 64 --threads 1,2 --flavor rdma-read \
    --connections 4,15 --in-flight 16,64 --mana-counters
```

| Flavors in search order | Total connections | Depth per connection |
|---|---|---|
| `tcp` | 4,16,32 | 16,64 |
| `rdma-read` | 4,15 | 16,64 |
| `rdma-read-busy` | 2,7 | 16,64 |
| `rdma-read-fd`, `fabric-read`, `fabric-read-busy` | 2,4,8 | 16,64 |
| `rdma-send` | 4,8 | 16,64 |
| `rdma-send-busy` | 2,7 | 16,64 |
| `rdma-send-fd`, `fabric-send`, `fabric-send-busy` | 4,8 | 16,64 |
| `rsocket` | 4,16,32 | 4,16,64 |
| `rrsocket-fd` | 4,16 | 16,64 |
| `rrsocket` | 2,5 | 16,64 |
| `rrsocket-busy` | 1,2 | 16,64 |
| `dpdk`, `dpdk-adaptive` | 16,32 | 4,16 |
| `rsocket-busy` | 4,16,32 | 4,16,64 |
