# Rsocket and native RDMA rings on Azure MANA

2026-12-26 to 27 UTC | [Test environment](../archive/2026-12-29/README.md#test-environment) | [Read rings](#rsocket-versus-native-read-rings) | [Pipelines](#send-depth-and-receive-coverage) | [Credit rings](#two-region-credit-ring) | [rrsocket](#rrsocket-busy-polling) | [Open questions](#open-questions)

## Consistent findings

**The small-message throughput gap and the large-message slowdown are
different problems.** Increasing the native byte window can help the
second without addressing the first.

- **Deep pipelines favor rsocket.** With 64-byte echoes, eight connections
  and depth 256, rsocket completed 3.88 million echoes/s versus 0.78 million
  for the default read ring. The native client kept about 42 requests
  outstanding per connection, even when the application allowed 256.
  [Increasing the send pipeline](#send-depth-and-receive-coverage)
  closed most of the gap at depth 64, but not at depth 254, where
  some connections made almost no progress.
- **Native can win on bandwidth without winning on cost or latency.**
  Enlarged rings beat rsocket at eight connections with 64 KiB echoes.
  At 12 connections with 32 KiB echoes, native needed adaptive flow control
  to win. Rsocket had lower p99 in every matched short-run comparison
  with 4-64 KiB echoes and used less client CPU per echo in 71 of 72.
- **Both transports can slow to about 14 Gbit/s on live connections.**
  Even default rsocket dropped from 35 to 14.4 Gbit/s at constant load.
  Native timing measurements locate most of the added delay on the reply
  path. They do not establish hardware or Azure host throttling.
- **No tested adaptive policy was consistently better.** It more than
  doubled native bandwidth at some echo loads, but six of 12 sustained
  adaptive runs ended below 15 Gbit/s. Neither TLS gRPC size showed a
  consistent advantage over rsocket.
- **Returning credit-ring space in halves changed latency more than
  throughput.** At 64 KiB and depth four, [the prototype](#two-region-credit-ring)
  cut median p99 from 1376 to 754 us at nearly the same rate. Deeper
  credit windows helped small echoes but did not catch rsocket.

The evidence does not justify changing the default ring size, enabling
adaptation by default, or choosing one endpoint to control all workloads.

## Rsocket versus native read rings

These are **matched application loads**, not independently optimized
peaks or fixed-rate CPU tests. Both endpoints used two workers and busy
polling. The client issued requests without pacing. Echo clients tried
writes first; servers echoed available bytes immediately. Each cell is
the median of three six-second runs after two seconds of warmup, with
the five variants interleaved in varying order.

| Variant | Buffer configuration | Flow control |
|---|---|---|
| Rsocket | Default 128 KiB send and receive buffers | Receiver returns credits and reusable half-buffers |
| Native | 128 KiB rings, 4 KiB maximum WRITE, 44 posted receives | Sender reads the receiver's consumed position (head) |
| Enlarged | 256 KiB rings, 8 KiB maximum WRITE, 64 posted receives | Same head protocol, no extra byte limit |
| Client adaptive | Same as Enlarged | Limit outbound request bytes at the client |
| Server adaptive | Same as Enlarged | Limit outbound reply bytes at the server |

All native variants used completion lanes and send pipeline 43. Compare
either adaptive column with **Enlarged** to isolate feedback. The change
from Native to Enlarged also changes WRITE size, receive depth and
transport instrumentation. Only Rsocket and Native used default settings.

### Small requests

Thousands of completed operations/s, **64-byte payload**. Depth is the
maximum outstanding application requests per connection.

| Workload | Connections | Depth | Rsocket | Native | Enlarged | Client adaptive | Server adaptive |
|---|---:|---:|---:|---:|---:|---:|---:|
| Echo | 8 | 16 | 385.4 | 387.8 | 398.9 | 391.2 | 421.2 |
| Echo | 8 | 64 | 1504.6 | 842.3 | 994.7 | 996.1 | 1001.5 |
| Echo | 8 | 256 | 3880.9 | 776.3 | 993.8 | 731.5 | 953.4 |
| TLS gRPC | 15 | 16 | 228.5 | 215.1 | 215.0 | 214.5 | 214.8 |

At depth 16, both default transports kept nearly 16 echoes outstanding
per connection. At depth 256, the estimates were **245.3 for Rsocket,
41.7 for Native and 41.8 for Enlarged**. These are medians of
`echoes/s * mean latency in seconds / connections`, not hardware queue
measurements. The native send pipeline limits the number of outstanding
WRITEs independently of free ring bytes. No 64-byte run triggered an
adaptive drain.

At depth 256, Rsocket's p99 was **higher** than Native's (729 vs 440 us),
but its client CPU cost was **lower** (0.466 vs 2.405 us/echo). Unpaced
echo latency starts at the first accepted byte. It excludes waiting for
admission, so the lower native p99 describes much less concurrent work.

### Larger requests

Request payload Gbit/s, counting one direction only. For TLS gRPC the
payload is the request name, excluding protocol and TLS overhead.

| Workload | Connections | KiB | Depth | Rsocket | Native | Enlarged | Client adaptive | Server adaptive |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Echo | 15 | 4 | 16 | 21.372 | 15.103 | 18.724 | 19.155 | 18.686 |
| Echo | 15 | 4 | 64 | 34.140 | 23.089 | 14.016 | 33.165 | 27.761 |
| Echo | 15 | 16 | 16 | 36.639 | 23.085 | 14.258 | 30.150 | 36.170 |
| Echo | 12 | 32 | 8 | 29.835 | 18.387 | 14.296 | 34.708 | 32.391 |
| Echo | 8 | 64 | 4 | 20.015 | 13.018 | 22.994 | 22.448 | 23.413 |
| Echo | 15 | 64 | 4 | 36.854 | 21.930 | 14.321 | 32.136 | 34.835 |
| TLS gRPC | 15 | 64 | 4 | 18.231 | 14.604 | 17.097 | 17.585 | 17.492 |

The two 64 KiB echo rows show why a single default is hard to choose.
At eight connections, Enlarged beat Rsocket in all three blocks and
neither controller drained. At 15, Enlarged fell below Native in all
three blocks. Adaptation recovered much of the gap, but Rsocket still
won all three blocks against both adaptive senders.

For the six larger echo loads, the 72 pairwise comparisons reuse 18
rsocket runs against four native variants. For TLS gRPC across both
sizes, Rsocket had lower p99 and client CPU per RPC in all 24 comparisons.
At 64 KiB, Rsocket versus Client adaptive measured 3201 vs 3759 us p99
and 53.105 vs 58.388 client CPU us/RPC. Neither controller drained at
either gRPC load. These costs exclude server CPU.

### What longer runs revealed

Three fresh **30-second** runs per variant at two echo loads, rotating
each variant through each position. Rates are Gbit/s in repeat order.
p99 and CPU are medians of run values. The last column counts runs whose
final whole second was below 15 Gbit/s, not necessarily sustained drops.

| Connections / KiB / depth | Variant | Run 1 | Run 2 | Run 3 | Median | p99 us | Client CPU us/echo | Ended below 15 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 12 / 32 / 8 | Rsocket | 29.602 | 29.996 | 30.004 | 29.996 | 511 | 13.100 | 0/3 |
| 12 / 32 / 8 | Client adaptive | 31.694 | 25.975 | 33.018 | 31.694 | 1082 | 14.938 | 2/3 |
| 12 / 32 / 8 | Server adaptive | 31.744 | 33.146 | 23.767 | 31.744 | 926 | 14.845 | 1/3 |
| 15 / 64 / 4 | Rsocket | 36.920 | 18.862 | 35.328 | 35.328 | 540 | 22.592 | 1/3 |
| 15 / 64 / 4 | Client adaptive | 33.189 | 33.183 | 14.070 | 33.183 | 1308 | 28.824 | 1/3 |
| 15 / 64 / 4 | Server adaptive | 32.256 | 35.309 | 25.129 | 32.256 | 2381 | 29.089 | 2/3 |

The 18.862 Gbit/s rsocket run averaged **35.054** for six seconds,
then 23.83 in the seventh. Every remaining second was between **14.412
and 14.430**. A six-second test would have missed the transition entirely.
Similarly, the first 32 KiB Client adaptive run exceeded 34 Gbit/s for
26 seconds but finished at 12.698. The medians alone hide both failures.
Three repeats per variant are too few to estimate the probability of a drop.

## What the controlled experiments established

The following studies varied individual settings or changed load on live
connections. Their controls are local to each study; do not pool their
rates with the five-way comparison.

### Receive depth and byte capacity solve different problems

With 64 KiB echoes, eight connections, depth four and **4 KiB WRITEs**,
increasing the native ring from 128 to 256 KiB at 44 posted receives
raised median throughput from 13.123 to 19.886 Gbit/s, but introduced
63 receiver-not-ready (RNR) events over six runs. Raising the receive
count to 64 reached 22.440 Gbit/s with zero RNRs.

Across connection counts, all 42 runs with enough receives for every
aligned 4 KiB record had zero RNRs. Of the other 27 runs, 24 recorded
311 RNRs in total. The bound here is `floor((capacity - 129) / 4096)`;
it does not cover arbitrary short records or padding. More receives also
consume completion queue entries: the 1024-entry busy queue admits 15
connections at 64 posts, versus 22 at 44 posts.

**RNRs do not explain the plateau.** At 15 connections, the 256 KiB
ring with 64 posts still delivered 14.098 Gbit/s without any RNRs.
Conversely, all 213 RNRs in the five-way comparison occurred in native
64-byte echo at depths 64 and 256, not in the larger echo loads.

### Timing matters more than the number of posting calls

- **Batching:** Linking up to eight WRITEs and notification receives
  cut counted posting calls by 65% on read rings and 69% on credit rings.
  Median 64 KiB bandwidth changed by -0.22% and -2.75% respectively
  (eight connections, depth four, six pairs each). Larger WRITEs alone
  also failed to give a consistent gain.
- **Head refresh:** At 15 connections with 4 KiB echoes, moving the
  proactive head READ from record 61 to 62 won all 18 matched pairs
  across depths 15-17. At depth 16 it gained 5-7% at fixed capacity.
  Adding one record of capacity without moving the READ did not help.
- **Reply timing:** At 15 connections with 64 KiB echoes and depth four,
  waiting for the whole request before replying raised native bandwidth
  from 14.316 to 34.305 Gbit/s in the 8 KiB WRITE comparison. It won
  nine of nine pairs with the same eight WRITEs per direction. Immediate
  replies were faster at lower connection counts.
- **Pacing:** At that same load with immediate replies, a 208.334 us
  minimum gap between request starts per connection reached 29.909 Gbit/s
  versus 14.317 unpaced. A shorter 166.667 us gap delivered 14.320.
  Yielding to Tokio after a fixed number of WRITEs did not reproduce
  the gain. This is not a portable pacing recommendation.

### Both transports depend on traffic history

At 15 connections with 64 KiB echoes, one native run changed application
depth from two to four and back to two without reconnecting. Throughput
went from 23.376 to 14.267 to 14.109 Gbit/s, even though outstanding
payload returned close to its starting value. Four follow-ups recovered
above 20 Gbit/s after 0.50 to 6.25 seconds on the same connections.

For rsocket, doubling send storage alone changed depth-four throughput
from 36.803 to 36.699 Gbit/s. Doubling receive storage alone reduced it
to 14.352. In a separate fixed-depth comparison with default buffers,
trying reads before writes reduced throughput from 37.152 to 15.029.
These changes can trigger a slowdown but are not necessary for it, as
the [long default-buffer run](#what-longer-runs-revealed) shows.

### Where the 14 Gbit/s delay appears

Across 12 forced native transitions, the extra delay followed the
**server role** when the VMs swapped roles. The table shows median
changes in per-record mean times versus the preceding two seconds on
the same connections (15 connections, 64 KiB echo, 8 KiB WRITEs).

| Interval | Added time, us |
|---|---:|
| Request post to server receive completion ready | -1 |
| Server receive collection to reply post | +561 |
| Reply post to client receive completion ready | +824 |
| Reply post to server local WRITE completion ready | +825 |
| Server local completion ready to collection | 0 |

The two reply completion intervals **overlap**. The local measurement
corroborates the remote one without relying on synchronized clocks.
Server turnaround includes waiting for send space, not just CPU work.
Completion timestamps follow software polling and routing, not packet
arrival. The data cannot separate NIC, host, fabric and polling delays.

Both VFs advertised 16 Gbit/s, matching the
[published VM allocation](https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/compute-optimized/falsv7-series).
Yet the same pair sustained over 30 Gbit/s of request payload alone.
Guest congestion counters stayed zero, but so did RDMA byte and packet
counters during known traffic. The guest measurements neither prove
shaping nor rule out congestion.

### Why adaptation remains experimental

The prototype shares one outbound limit across connections on an endpoint.
It starts at 128 KiB per connection and grows toward the physical limit.
It checks both head READ latency and bytes released in 50 ms intervals.
After three qualifying intervals of high latency and low progress it
temporarily reduces the window to 32 KiB, restarts at 128 KiB and limits
subsequent growth. It does not change the wire protocol.

Using latency alone caused repeated unnecessary drains in 64 KiB TLS
gRPC. Adding progress feedback restored 30-second median bandwidth from
11.653 to 17.449 Gbit/s, close to 17.415 without adaptation. That avoided
a regression rather than demonstrating a gRPC speedup.

Server control won eight earlier 30-second echo pairs at 15 connections
and 64 KiB, but did not consistently win the wider sweep or the later
confirmations. A single good latency interval can clear retry history
while progress is still poor. One 32 KiB server run drained 13 times
during measurement without classifying any attempt as a retry. Even
correctly detected retries can fail: the slowest long 64 KiB client run
recorded 16 drains, including 13 retries.

## Send depth and receive coverage

**At eight connections and application depth 64, a native pipeline of
64 reached 96.6% of rsocket throughput. At depth 254, even a pipeline
of 254 reached only half.** The remaining problem includes severe
differences in progress between connections, even without RNRs.

The December 27 follow-up held native rings at 128 KiB and WRITEs at
4 KiB maximum. Two busy-poll workers per endpoint ran unpaced 64-byte
echo with two seconds of warmup and six measured seconds. Send is the
configured send pipeline. Posted is the number of notification receives
per connection, including the FIN slot but excluding the setup token.
The reported application depth is per connection, not a queue size.

### Separating the two limits

Eight connections, depth 64, 1024-entry completion queues (CQs). Medians
of three interleaved runs, except RNRs, which are totals. Active is the
time average of outstanding requests per connection, integrating each
request from first accepted byte to completed reply within the measurement
window. Pipeline blocks count client admission attempts rejected by the
local send guard per 1000 accepted requests, including warmup and drain.
One stall can produce many retries.

| Send | Posted | Echoes/s | Active | Pipeline blocks/1000 | RNRs |
|---:|---:|---:|---:|---:|---:|
| 43 | 44 | 927,336 | 42.0 | 1499.3 | 32 |
| 43 | 127 | 940,504 | 42.2 | 1494.8 | 0 |
| 64 | 65 | 1,445,350 | 62.4 | 434.4 | 0 |
| 64 | 127 | 1,427,088 | 62.4 | 423.0 | 0 |
| 126 | 127 | 1,473,033 | 63.0 | 0.1 | 0 |

More receives alone removed RNRs but barely changed concurrency.
With 127 receives fixed, increasing send depth from 43 to 64 raised
throughput 52%. Increasing it again to 126 nearly eliminated pipeline
blocks but added only 3% throughput. The extra capacity has a cost:
the standard CQ admits 22, 15 or 8 connections at 44, 65 or 127 posts.

Across all 94 accepted timed native 64-byte runs, none of the 44 with
at least one posted receive per possible outstanding request recorded
RNRs. Of the other 50, 42 recorded 490 RNRs. All 33 runs with maximum
latency above 100 ms recorded RNRs; their maxima were 657-662 ms.
This association is not proof of the delay mechanism. The coverage
rule is specific to these one-WRITE requests, not arbitrary streams.

### Confirmation without hot-path instrumentation

Fresh runs removed the per-WRITE counters and extra timing, retaining
only each connection's completed count after shutdown. Each row shows
medians of three accepted runs unless noted. Percentages compare median
rates at the same load. The deeper loads used a separate build with
2048-entry native CQs, checked against both devices' limits.

| Connections / depth | Send / posted | Echoes/s | vs rsocket | Client CPU us/echo | p99 us |
|---|---|---:|---:|---:|---:|
| 8 / 64 | Rsocket | 1,520,262 | 100% | 0.994 | 402 |
| 8 / 64 | 43 / 44 | 943,942 | 62.1% | 1.960 | 434 |
| 8 / 64 | 64 / 65 | 1,468,950 | 96.6% | 1.313 | 524 |
| 8 / 64 | 126 / 127 | 1,466,831 | 96.5% | 1.266 | 519 |
| 4 / 256 | Rsocket | 2,484,567 | 100% | 0.551 | 496 |
| 4 / 256 | 254 / 256 | 1,952,819 | 78.6% | 1.020 | 654 |
| 8 / 254 | Rsocket | 3,886,510 | 100% | 0.463 | 719 |
| 8 / 254 | 126 / 255 | 1,912,446 | 49.2% | 1.040 | 664 |
| 8 / 254 | 254 / 255 (2 runs) | 1,934,286 | 49.8% | 1.026 | 688 |

At depth 64, pipeline 64 beat the default in all three pairs and cut
client CPU per echo by 33%, but p99 rose from 434 to 524 us. Separate
instrumented controls at eight connections found little change moving
from 43/44 to 126/127 at depth 16 (384,225 vs 393,472 echoes/s) or for
64 KiB echo at depth four (12.398 vs 12.686 Gbit/s).

At eight connections and depth 254, both deeper native configurations
used about 1.99 client cores. With 254/255, the slowest connection
completed only **150 and 136 echoes/s** in the two accepted runs while
the fastest completed 639,950 and 633,124. The third attempt had a
connection with zero measured completions and was rejected. No RNRs
were recorded in any of the three. Rsocket's slowest connection exceeded
429,000 echoes/s in every repeat. Aggregate p99 excludes time waiting
to start a request and gives little weight to a starved connection.

## Two-region credit ring

The December 27 credit-ring comparison used the same busy-poll echo
workload, two workers per host and 128 KiB send and receive buffers.
Each cell is the median of three interleaved five-second measurements
after two seconds of warmup, in **echoes/s**.

Tag 7 was an experiment, not an upgrade. The benchmark retained tag 5.
In the table, **Old** denotes tag 5 and **New** denotes tag 7.

The baseline (tag 5) reclaims individual records and reserves
one 4 KiB send slot per credit. The prototype (tag 7) advertises
the inbound notification window and uses two 64 KiB regions. It batches
credit returns at half the window or a completed region. Credits can
return before the corresponding bytes are reusable. The sender leases
only the bytes needed for each WRITE from a registered ring, so more
credits no longer require a larger payload buffer.

Both native versions retain the 4 KiB WRITE limit. Unlike rsocket,
tag 7 grants both regions at setup and infers reuse from an ordered
record acknowledgement rather than transmitting another descriptor.
It does not implement rsocket's adaptive transfer sizing or wire format.

| Bytes | Connections | Depth | Old 32 | New 32 | New 62 | Rsocket |
|---:|---:|---:|---:|---:|---:|---:|
| 64 | 8 | 16 | 389,595 | 399,679 | 394,542 | 396,563 |
| 64 | 8 | 64 | 425,653 | 400,397 | 783,707 | 1,532,068 |
| 64 | 4 | 256 | 203,906 | 215,629 | 389,994 | 2,353,381 |
| 4096 | 8 | 16 | 384,556 | 380,114 | 379,988 | 367,362 |
| 4097 | 8 | 16 | 204,404 | 197,252 | 269,978 | 359,793 |
| 65536 | 8 | 1 | 17,757 | 18,658 | 18,248 | 18,418 |
| 65536 | 8 | 4 | 25,259 | 25,338 | 25,454 | 37,322 |

- **Same window:** New 32 beat rsocket in all three 64 KiB depth-one
  pairs, but the median advantage was only 1.3%. Rsocket used less
  client CPU per echo in all 21 comparisons with New 32. At depth four,
  New 32 improved p99 over Old 32 in every pair but trailed rsocket
  (754 vs 528 us). Unpaced latency excludes time before first admission.
- **Larger windows:** At 64 bytes and depth 64, New 32 lost 5.9% versus
  Old 32. Raising the new window to 62 almost doubled its throughput.
  At four connections and depth 256, a separate 126-credit variant
  reached 845,492 echoes/s. A 1024-entry CQ admits only four connections
  at 126 credits (`2 * 126 + 3` entries each), versus eight at 62.
- **Fragmentation remains:** One extra byte above 4096 still requires
  at least two WRITEs and credits. A larger window reduced the penalty
  but did not eliminate it. These measurements do not isolate the
  individual contributions of storage, credit batching and region reuse.

## rrsocket busy polling

**Keep one CQ sweep per driver turn.** Neither experiment consistently
improved both payload sizes. These tests used native Rust `rrsocket-busy`
at both ends, not the librdmacm `rsocket` reference or the custom rings.
The baseline was net-bench `a799fe5` with rdma-io `761cc92` and FIFO
send-buffer leases. Each probe changed only the native driver:

- **Wake flag:** Recheck setup, device and CM readiness on notification
  rather than on every busy turn. Still sweep the CQs every turn.
- **Four sweeps:** Keep the original readiness checks. After an empty
  receive/send CQ sweep, retry up to three times within the same turn.
  Yield after the first nonempty sweep.

Each experiment alternated the baseline and probe order across four pairs
per load. Two connections, one second warmup, three seconds measured,
one or two Tokio workers per endpoint. Changes compare medians against
each experiment's own baseline. Lower client CPU per echo and p99 are
better. Wins count pairs with higher probe throughput.

| Probe | Bytes / depth | Workers | Echoes/s, baseline to probe | Rate change | CPU/echo change | p99 change | Wins |
|---|---|---:|---:|---:|---:|---:|---:|
| Wake flag | 64 / 256 | 1 | 1,230,821 to 1,206,429 | -2.0% | +2.1% | -2.9% | 1/4 |
| Wake flag | 64 / 256 | 2 | 1,272,464 to 1,294,101 | +1.7% | -0.9% | -2.6% | 3/4 |
| Wake flag | 65536 / 4 | 1 | 9,542 to 9,150 | -4.1% | +4.3% | +7.6% | 2/4 |
| Wake flag | 65536 / 4 | 2 | 9,242 to 8,667 | -6.2% | +10.1% | +0.8% | 1/4 |
| Four sweeps | 64 / 256 | 1 | 1,231,979 to 1,242,238 | +0.8% | -0.8% | -12.0% | 3/4 |
| Four sweeps | 64 / 256 | 2 | 1,313,663 to 1,265,783 | -3.6% | +1.0% | +4.9% | 1/4 |
| Four sweeps | 65536 / 4 | 1 | 8,476 to 9,631 | +13.6% | -11.8% | -4.7% | 3/4 |
| Four sweeps | 65536 / 4 | 2 | 8,896 to 9,289 | +4.4% | -14.9% | -4.3% | 4/4 |

Four separate two-worker runs sampled both endpoints with `perf` at
997 Hz (`cpu-clock:u`). At 64 KiB, Tokio readiness polling accounted for
10.9% of client and 15.4% of server baseline samples. Neither profile
showed samples there with the wake flag, but the client still used
more CPU per echo in all four unprofiled pairs. Removing a hot function
from a busy loop did not reduce its overall cost.

Four sweeps reduced two-worker client CPU at 64 KiB from 216 to 184 us
per echo, but raised two-worker 64-byte p99 from 412 to 432 us. Four
short pairs per load on one VM pair do not justify changing the shared
driver default for all transports. The 64 timed runs completed 121,743,723
echoes without reported errors. Neither probe was retained.

## Open questions

1. **Why do some connections stop progressing?** At eight connections
   and depth 254, measure per-connection time between application polls,
   completion dispatch and ordered WRITE retirement. Compare bounded
   work per turn with the existing driver before increasing queues
   further. Track the slowest connection as well as aggregate throughput.
2. **What causes the shared 14 Gbit/s rate?** Compare one-way and duplex
   traffic and measure time between completion polls. A different VM
   bandwidth allocation or host-side telemetry could help distinguish
   shaping from queueing. Similar rates do not prove a common mechanism.
3. **Can recovery remain stable under changing load?** Require sustained
   progress before clearing retry history, then test whether the ceiling
   can safely grow again. Report time spent slow, recovery time and tail
   latency in longer runs, including sparse and mixed workloads.
4. **Which results transfer?** These tests used one VM pair and busy
   polling. Repeat on other providers and completion modes, and compare
   CPU at equal achieved rates before recommending library defaults.
5. **What still limits credit-ring throughput?** Measure time waiting
   for record credits versus region reuse and local WRITE retirement.
   Vary WRITE sizing separately from the window to isolate fragmentation.

## Method and source identity

The [environment record](../archive/2026-12-29/README.md#test-environment) describes the two
`Standard_F2als_v7` hosts, primary MANA RoCEv2 port and private provider
backport. Only rsocket used the patched librdmacm. These are not stock
rdma-core results. No TCP reference or XDP run is included.

The controller and temporary release endpoints used net-bench
`d819b03e43df9b1fe8cc6ba0d0684dcbbf7075cf` with rdma-io advanced to
`f72e23e76129cb24e85cc29e69653a1ee4ea1474`. The default pair added
only shared workload timing and response checks. The experimental pair
also added transport instrumentation and window control. Neither pair
replaced the installed endpoints.

| Matched comparison | Server SHA-256 | Client SHA-256 |
|---|---|---|
| Rsocket and Native | `f336c5ae4768425d6418973bcf05cbaaf5087ed6cd2980098f89f922652c7a73` | `379c63641338ad6880e6f500548cada5681379bc5fc2261d3fe36e04b7db3440` |
| Enlarged and both adaptive variants | `0036c3ea3f5da0d424b03592234a86e846220da8762f14b0ba0aadd650e61e27` | `81f409415277f49e051ea83749812e304183e591cf3441ec3a81a751380d73e4` |

Equivalent CLI load for the two default flavors only. This does not
build the probes, reproduce the interleaving or select the measured
binary revisions:

```sh
just bench sweep --workload echo --threads 2 --connections 15 \
  --in-flight 4 --payload 65536 --warmup 2 --duration 6 --repeats 3 \
  --flavor rsocket-busy,rdma-read-busy
```

The matched study had 165 short trials, 18 sustained trials and ten
response-checked smokes. They completed 469,899,600 echoes and 22,559,043
RPCs without reported application errors. The totals include 4,560 RPCs
finishing at or after cutoff. One separate native setup failed with
status 12/vendor `0x1c6`; only missing trials ran after an idle check.
One accepted enlarged-ring echo run recorded an out-of-sequence event.
No monitored counters changed in the sustained trials.

Local archives under `build/bench/` are not part of the checkout.
`rsocket-matched/` holds the per-run results, time bins, decisions,
plans, hashes and failure logs. `window-placement/` holds the experiment
patches. Supporting controls are in `receive-depth/`, `doorbell-batching/`,
`write-sizing/`, `window-geometry/`, `reply-sizing/`, `write-bursts/`,
`request-pacing/`, `scaling-cliff/`, `rsocket-depth/`, `echo-priority/`,
`mana-signals/`, `window-transfer/`, `window-recovery/` and `placement-sweep/`.

### Pipeline follow-up run record

The December 27 probes used net-bench `73333df` and rdma-io `ef4db7f`.
The local `build/bench/small-pipeline/` archive includes source patches,
binary identities, plans, logs and results. There were 107 instrumented
timed runs, 26 confirmations and 12 patterned smokes accepted, totaling
1,248,337,423 echoes. Four other attempts had a connection with no
measured requests, all at eight connections with 254/255: one smoke
and two timed attempts at depth 256, and one confirmation at depth 254.
The smoke passed on retry; the failed timed repeat at 256 failed again
and was not replaced. One accepted 43/44 trial recorded a requester
timeout. Both hosts returned to idle with installed hashes unchanged.

| Pipeline probe | Server SHA-256 | Client SHA-256 |
|---|---|---|
| 1024-entry CQ | `806fce2465f24417637b8e4222270e7eb665a186b271a67ba8ab484e54fc9b71` | `f3f64e42d1507ad83f56311015cc4e9a6f0d0911c19770f491fb0d4380b5b49d` |
| 2048-entry CQ | `dc323439ccdd8f0da35b3a2968580fcbd1344888f4d86a4a05882fcd9622462f` | `d325e3d24722dfa9d6cca844fa7a1ee2c4d92a55c788c6456bb9889e69d719c5` |
| Confirmation | `c5085cc59d2a3fb36bd3b7d145c37e6a9473bae72a12f718dbb1ef76eb31d207` | `5f2e1adf0dc1c336146720556cdbd93a5cf8daeb2600c33970bab28e3034668c` |

### Credit-ring run record

The local `build/bench/credit-regions/` archive contains the common
window override and response checks (`probe.patch` on net-bench
`73333df`), tag 7 changes (`library.patch` on rdma-io `ef4db7f`),
`20261227T014243Z` (nine patterned smokes) and `20261227T014430Z`
(87 timed trials). The ordinary CLI uses 32 credits, not the probe's
larger windows. All 96 samples completed 173,764,276 echoes without
reported errors or monitored counter increments. Both hosts returned
to idle with installed binaries unchanged.

| Credit comparison | Server SHA-256 | Client SHA-256 |
|---|---|---|
| Tag 5 and rsocket | `738bf8cf1ce016c081dc602c391ade62879ea8c557c9171a04ec94006c0574c1` | `ea5bfc1c7deec40c15154a9d9a56285b8c44e8b0bdf2efd4fbe387e98ef9c67f` |
| Tag 7 | `e77a2f4fa9deb60fb8d0b7d688b7156631dbb462a033c2df701a28da042419a9` | `d0e9553573b1c5688c7f99c851fc7e8b872a4f8374f1a0cb0560e1f1d58e9324` |
