# Peak bandwidth: 64 KiB echo

2026-12-30 UTC | [Azure MANA environment](../README.md) | [Interruptions](#interruptions) | [Reproduction](#reproduction)

**Blocking reference rsocket led at 37.050 Gbit/s**, 2.16 times the
independently tuned kernel TCP rate. Rust `rrsocket-fd` followed at
35.844 Gbit/s. Both used 16 connections, but the reference used one
configured worker and depth three, versus two workers and depth four
for Rust. The reference's slowest confirmation exceeded the fastest
Rust confirmation at their respective winning loads.

## Best confirmed loads

All 18 flavors completed confirmation. Workers are per endpoint, not a
limit on all process threads. Connections are totals; depth is the maximum
number of outstanding echoes per connection. Each metric is the median of
three fresh runs at the winning load. The range spans the three payload
rates. Latency is client round-trip p99, not a pooled percentile.

An echo carries 65,536 bytes each way. **Count the request once**:
`Gbit/s = echoes/s * 65536 * 8 / 1e9`. This is neither wire speed nor the
sum of both directions. CPU is client process seconds per GiB of request
payload (`cpu_seconds * 16384 / completed_echoes`). These are best tested
loads, not hardware ceilings. For equal loads see [matched bandwidth](matched-bandwidth.md).

| Flavor | Workers | Connections | Depth | Gbit/s | Min-max Gbit/s | Echoes/s | p99 us | CPU s/GiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `rsocket` | 1 | 16 | 3 | 37.050 | 36.785-37.292 | 70,666 | 599 | 0.389 |
| `rrsocket-fd` | 2 | 16 | 4 | 35.844 | 35.249-35.914 | 68,368 | 610 | 0.436 |
| `rdma-read-fd` | 2 | 64 | 1 | 28.835 | 28.424-28.884 | 54,998 | 2,000 | 0.582 |
| `fabric-read-busy` | 2 | 32 | 6 | 23.703 | 18.923-23.769 | 45,209 | 2,004 | 0.719 |
| `rdma-read` | 2 | 15 | 8 | 22.239 | 21.695-23.780 | 42,417 | 1,527 | 0.640 |
| `fabric-read` | 2 | 64 | 1 | 21.992 | 21.743-22.158 | 41,946 | 2,093 | 0.769 |
| `dpdk` | 2 | 16 | 8 | 21.913 | 21.386-22.176 | 41,796 | 989 | 0.779 |
| `rsocket-busy` | 2 | 16 | 2 | 21.817 | 19.711-36.692 | 41,613 | 1,373 | 0.595 |
| `dpdk-adaptive` | 2 | 16 | 6 | 21.699 | 21.569-21.799 | 41,387 | 999 | 0.785 |
| `rdma-send-busy` | 1 | 16 | 1 | 18.269 | 16.050-18.357 | 34,845 | 535 | 0.470 |
| `fabric-send-busy` | 2 | 16 | 1 | 17.983 | 17.116-18.058 | 34,299 | 549 | 0.949 |
| `rdma-send` | 1 | 16 | 1 | 17.907 | 17.634-18.222 | 34,155 | 546 | 0.189 |
| `fabric-send` | 2 | 16 | 1 | 17.630 | 17.462-18.262 | 33,627 | 559 | 0.400 |
| `rdma-send-fd` | 2 | 16 | 1 | 17.421 | 17.321-17.885 | 33,228 | 565 | 0.364 |
| `tcp` | 2 | 12 | 8 | 17.128 | 17.067-17.153 | 32,668 | 5,935 | 0.896 |
| `rrsocket` | 1 | 5 | 8 | 12.014 | 11.588-12.993 | 22,916 | 519 | 0.455 |
| `rdma-read-busy` | 1 | 7 | 4 | 11.474 | 10.607-11.758 | 21,886 | 1,295 | 0.749 |
| `rrsocket-busy` | 2 | 2 | 6 | 4.773 | 4.659-4.908 | 9,104 | 517 | 3.405 |

- Rust dedicated FD beat native dedicated FD read-ring by 24.31%.
  Both winning loads allowed 64 outstanding echoes, spread over 16
  versus 64 connections. The native result reached the connection
  ceiling of its grid. Shared CQ limits restricted `rdma-read` and
  `rdma-read-busy` to 15 and seven connections, and `rrsocket` and
  `rrsocket-busy` to five and two respectively.
- **Reference busy polling varied widely.** At 16 connections and depth
  three, the [previous winning load](../archive/2026-12-29/peak-bandwidth.md),
  the three two-worker runs reached 14.442, 21.686 and 37.759 Gbit/s.
  Its depth-two finalist won by median, not by fastest individual run.
  Do not infer a consistent slowdown from the change in medians.
- All five SEND/RECV flavors selected 16 connections at depth one.
  Native shared FD had the lowest client CPU cost among winners.
  DPDK's two winning ranges overlapped; both reached the reduced
  connection ceiling described below.

## Interruptions

- **Attempt 46:** The client logged two AppArmor status messages for
  an unchanged `rsyslogd` profile and an audit suppression notice.
  The original `rdma-read-busy` probe completed 6,038 echoes and was
  retained after validation. The client's daily upgrade job ended
  about eight seconds after the closing snapshot. Background activity
  may have affected early results. A subsequent pre-launch check stopped
  on `systemd-detect-virt` audit denials. Collection resumed only after
  matching discovery, inactive update jobs and three low I/O pressure
  checks. No endpoint was launched during that pre-launch stop.
- **Attempt 98:** A `fabric-read` confirmation at 32 connections and
  depth two completed 192,937 echoes without errors. Independent port
  snapshots showed 10 server `requester_oos_nak`, 12 client
  `responder_oos` and four client `responder_dup_request` increments.
  These are not independent counts of failed echoes. The original
  confirmation was retained, not repeated, and the three counters were
  also monitored continuously thereafter. No other trial showed changes
  in those counters. The winning 64-connection load was unaffected.
- **Attempt 286:** The initial DPDK search used 16 and 24 connections
  at depths 2, 4 and 8. At 24 connections and depth four, both client
  queues reported 12 connections. A client worker timed out and a server
  worker reported an invalid socket state for sending. Both processes
  failed. No unexpected kernel messages or hardware increments appeared,
  and both NICs returned to Linux. The failed load was not retried.
  After fresh stability checks, both DPDK modes used new 12/16-connection
  grids. The four original probes did not enter selection or ranking.

## Validation

362 attempts yielded 216 accepted discovery probes, 37 refinements,
108 fresh confirmations and one failed DPDK probe. The 361 accepted
measurements completed 27,367,403 echoes with zero client request errors,
including 163,637 echoes from the incomplete DPDK search. Offline replay
reproduced both CSVs and the Markdown report for all 18 completed searches
byte for byte.

- All 8,736 standard MANA readings from 312 verbs trials matched
  independent snapshots. None of those seven counters increased. The
  three counters at attempt 98 were separate from the standard set.
- TCP servers logged 296 peer resets and six broken pipes in 21 runs.
  Raw TCP stops reading at cutoff without draining replies. Echo
  diagnostics were off; configured depth was not independently observed.
- All 28 successful DPDK trials showed bidirectional VF traffic. Clients
  split the connections evenly across two queues; 12 server splits were
  uneven and retained. The [four-block gate](latency.md#reproduction)
  observed minima of 117 server and four client eligible 4 MiB blocks
  across 29 handoffs. No compaction was needed.
- Both VMs finished with unchanged boots, zero kernel taint, 128 free
  2 MiB hugepages, unchanged aggregate RDMA resources and installed
  hashes. Temporary endpoints were removed.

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
read-ring retained 128 KiB and 4 KiB WRITEs. SEND/RECV used 64 KiB
slots: at depth `d`, `d + 1` sends and `max(2*d, 8)` receives plus
three client or two server controls.

The [peak controller](../../../../README.md#peak-discovery) tested unpaced
echo without TLS. Discovery and refinement used 1 s warmup and 1 s
measurement. Refinement tried adjacent integer midpoints on one axis
at a time at the fastest probe's worker count. The two fastest distinct
probes advanced to three new runs each (2 s warmup, 5 s measurement).
Only confirmation medians determined rank.

Equivalent example for the completed searches below. Substitute each
flavor and its axes. Omit `--mana-counters` for TCP and DPDK. DPDK used
`--threads 2` only because of [earlier one-worker stalls](../archive/2026-12-29/peak-bandwidth.md#validation-and-interruptions).
The command alone does not implement the extra health and handoff checks.

```sh
just bench peak --workload echo --payload 65536 --threads 1,2 --flavor rdma-read \
    --connections 4,15 --in-flight 1,4,8 --mana-counters
```

| Flavors in search order | Total connections | Depth per connection |
|---|---|---|
| `tcp` | 8,16,32 | 4,8 |
| `rdma-read` | 4,15 | 1,4,8 |
| `rdma-read-busy` | 2,7 | 1,4,8 |
| `rdma-read-fd`, `fabric-read` | 32,64 | 1,2,4 |
| `fabric-read-busy` | 16,32 | 1,4,8 |
| `rdma-send`, `rdma-send-busy`, `rdma-send-fd`, `fabric-send`, `fabric-send-busy` | 2,8,16 | 1,4 |
| `rrsocket-fd` | 8,16,32 | 2,4 |
| `rrsocket` | 2,5 | 1,4,8 |
| `rrsocket-busy` | 1,2 | 1,4,8 |
| `dpdk`, `dpdk-adaptive` | 12,16 | 4,8 |
| `rsocket`, `rsocket-busy` | 8,16,24 | 2,3,4 |
