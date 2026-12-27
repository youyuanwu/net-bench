# Rsocket and native RDMA read rings on Azure MANA

2026-12-26 UTC | [Test environment](README.md#test-environment) | [Matched results](#rsocket-versus-native-read-rings) | [Open questions](#open-questions)

## Consistent findings

**The small-message throughput gap and the large-message slowdown are
different problems.** Increasing the native byte window can help the
second without addressing the first.

- **Deep pipelines favor rsocket.** With 64-byte echoes, eight connections
  and depth 256, rsocket completed 3.88 million echoes/s versus 0.78 million
  for the default read ring. The native client kept about 42 requests
  outstanding per connection, even when the application allowed 256.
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

## Open questions

1. **What limits small-message concurrency?** Vary send pipeline and
   receive replenishment independently at fixed ring capacity. Measure
   accepted WRITEs, outstanding echoes, RNRs and CPU while respecting
   completion queue limits. Can native approach rsocket's depth without
   sacrificing connection capacity?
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

## Method and source identity

The [environment record](README.md#test-environment) describes the two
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
