# Azure MANA: setup retry exhaustion after RDMA-CM source-port reuse

2026-12-27 UTC | [Scaling study](read-ring-scaling.md#failures-and-tail-latency) | [Environment](../archive/2026-12-29/README.md#test-environment)

**Open.** On the tested Azure MANA pair, three native read-ring
connections reached `ESTABLISHED` but failed on the first 32-byte setup
SEND with `IBV_WC_RETRY_EXC_ERR` (WC 12, vendor `0x1c6`). Each reused
the same client RDMA-CM source port as an earlier connection between
the same IP addresses and server port 50051. The client saw the server's
token, but the server never successfully received the client's token.
No timed workload started.

## Recognizing the issue

| Observation | [Automatic allocation](#failed-connection) | [Controlled reuse](#controlled-source-port-comparison) | [Short interval](#reuse-interval-test) |
|---|---:|---:|---:|
| Client CM source port | 40908 | 55608 | 53890 |
| Predicted RoCEv2 UDP source port | 56615 | 53607 | 49512 |
| Prior to new QP number on each host | 24 to 32 | 8 to 20 | 60 to 12 |
| Client disconnect to next connect (s) | 15.923 | 17.040 | 15.634 |
| Client connect to established (us) | 4,819,999 | 4,711,897 | 4,880,405 |
| Server accept to established (us) | 10,127 | 8,064 | 7,669 |
| CM REQ retries | 1 | 1 | 1 |
| Client / server requester timeouts | 8 / 9 | 9 / 8 | 8 / 9 |
| Client / server token RECV status | 0 / 5 | 0 / 5 | 0 / 5 |
| Client / server token SEND status | 21 / 12 | 12 / 21 | 21 / 12 |

The CM port is not the UDP port on the wire. Exact CM port reuse also
repeats the [predicted UDP port](#do-cm-and-rc-share-a-flow), but different
CM ports can map to that same UDP port. Stale flow state is a hypothesis.
The traces do not identify a lost packet, prove a missing ACK or locate
the fault in the RNIC, firmware or network.

### What to collect

1. Keep both endpoint logs. Either side can report WC 12; the other may
   report only `connection closed during ring setup`. Match completions
   to the posted work request by QP, direction and WR ID. A later WC 21
   after disconnect is not a successful flush.
2. Record the actual CM addresses and ports across process restarts.
   Measure reuse from the prior client `Disconnected` event to the next
   connect on the same client clock, not from the previous connect.
3. Compare before/after counters on both hosts under
   `/sys/class/infiniband/<device>/ports/1/`. Check `cm_tx_retries/req`
   separately from `hw_counters/requester_timeout`,
   `hw_counters/requester_retries_exceeded` and `hw_counters/total_fatal_error`.
   These are port totals, not per-QP events. None of the three failures
   increased requester or responder RNR counters. They occurred before
   TLS, gRPC or ring payload traffic, unlike [notification exhaustion](../archive/2026-12-29/matched.md#read-ring-stall-investigation).

### Mitigation status

**No port quarantine is implemented.** A [separate comparison](#long-delay-comparison)
completed 576 exact reuses after 51.606 to 52.709 s and 576 paired fresh
connections without retries. An exact reuse after just 7.260 s also
succeeded. These observations establish neither a failure rate nor a
minimum safe delay.

A candidate workaround is to exclude recently disconnected CM source
ports for 60 s on MANA. This is an **untested policy**, not a measured
timeout or a benchmark setting. It would need to coordinate client
processes, verify the port actually bound and handle exhaustion explicitly.
Restarting a client does not guarantee a fresh port. Do not retry a WR
on a failed QP or hide the original error. Any connection-level retry
must retire the failed endpoint and coordinate both peers.

## Reproduction

On the same UK South `Standard_F2als_v7` pair, two workers per endpoint
opened 32 native read-ring connections with dedicated FD completion
queues. Each batch used new endpoint processes. The 64-byte echo at
depth one lasted one second with no warmup, solely to check the cohort
after setup. The client connects sequentially and starts measurement
only after opening the full cohort.

The first 35 batches completed 1,120 connections and 3,262,232 echoes
with zero reported errors and clean server shutdowns. The sixth
connection of batch 36 failed after five more successful exchanges.
The stop condition fired immediately: no retry of this batch and no
remaining batches out of the planned 40. This stopped sample is not an
estimate of the underlying failure rate.

Both sides logged CM events, post return codes and completion queue (CQ)
dispatch. Each token completion was matched by queue pair (QP), direction
and posted work request ID, not the opcode of a failed completion.
The two traces matched by CM port and peer QP number for all 1,126
connections. No payload, memory key or descriptor contents were logged
by the probes.

## Failed connection

Times below are microseconds relative to the `ESTABLISHED` event observed
on **each endpoint's own clock**. Do not subtract times across hosts.
Both endpoints reported QP 32 locally and as the peer QP. All four
token posts returned success. The SEND work request ID was 128 and the
RECV ID was 129 on each side.

| Event | Client | Server |
|---|---:|---:|
| Token RECV post returned | -4,820,141 | -10,290 |
| Enter CM connect / accept | -4,819,999 | -10,127 |
| CM established | 0 | 0 |
| Token SEND post returned | 311 | 190 |
| Token RECV completion | 1,460: success | 9,404,425: flush, 5 / `0x1c7` |
| Token SEND completion | 9,410,055: general error, 21 / `0x3ff` | 9,404,338: retry exhaustion, 12 / `0x1c6` |
| CM disconnect observed by client | 9,409,232 | - |

The [exchange](../../../../rdma-io/rdma-io/src/v3/stream/ring_io/setup.rs)
awaits its SEND before collecting the preposted RECV. It also races
`qp.closed()`. On the client the receive completion was already dispatched,
but the disconnect won the race before the SEND result. This explains the
client's generic `connection closed during ring setup` error. The later
WC 21 is not evidence that it initiated the failure or a reason to
reinterpret general errors as flushes.

The earlier 1,125 exchanges had four successful token completions each.
Median SEND post-return to CQ dispatch was 328 us on the client and
332 us on the server; maxima were 601 and 408 us. On 1,123 successful
exchanges the server dispatched the token RECV **before** userspace
observed `ESTABLISHED`. The preposted receive makes this legal. It is
not a reason to delay posting until after CM setup.

## What the counters show

The failing batch was the only one with a CM request retry. Client
connect to `ESTABLISHED` took 4,819,999 us, versus a successful median
of 18,400 us and maximum of 76,231 us. The client counted seven REQ
transmissions including one retry; the server counted six REQs received.
Both recorded six successful REP/RTU exchanges in their respective
directions. The retry preceded an eventual successful CM establishment,
not a CM rejection.

The Linux [CM send handler][cm-count] adds the original transmission and
its retries together on completion. The monitor's single `+2` REQ sample
therefore does not put both sends in the same 250 ms interval. Across all
batches the client counted 1,127 REQ transmissions including one retry,
the server counted 1,126 received REQs and no duplicate REQs, and both
sides counted 1,126 REP and RTU messages in their respective directions.
These counters cannot identify which copy arrived.

| Port counter delta during batch 36 | Client | Server |
|---|---:|---:|
| Requester timeouts | 8 | 9 |
| Requester retries exceeded | 0 | 1 |
| Total fatal errors | 0 | 1 |
| Requester / responder RNR | 0 / 0 | 0 / 0 |

The 250 ms port monitor saw requester timeouts on both sides starting
about one second after the token posts and recurring approximately once
per second. CM-supplied RTS attributes on both sides included timeout
18 (nominally 1.074 s), retry count 7 and RNR retry count 7, identical
to successful connections. These are initialization parameters, not a
readback of hardware state. Port counters are not per-QP traces.

The [MANA definitions](https://github.com/linux-rdma/rdma-core/blob/v61.0/providers/mana/gdma.h#L252)
and [completion mapping](https://github.com/linux-rdma/rdma-core/blob/v61.0/providers/mana/cq.c#L386)
distinguish TX retry exhaustion (`0x1c6`, WC 12), RNR retry exhaustion
(`0x164`, WC 13) and a nonempty receive queue at disable (`0x1c7`, WC 5).
The [managed QP paths](https://github.com/linux-rdma/rdma-core/blob/v61.0/librdmacm/cma.c#L1937)
set up the responder and [requester](https://github.com/linux-rdma/rdma-core/blob/v61.0/librdmacm/cma.c#L2365)
before exposing the established connection. The trace does not suggest
increasing posted receives or ignoring a failed completion.

## Interpretation

The observed asymmetry is consistent with impaired client-to-server
progress: the client received the server token, but the server did not
complete its receive of the client token or its own SEND successfully.
The client also did not complete its SEND successfully. A completion
trace cannot distinguish packet loss from delivery, ACK processing or
offload state problems. The failed QP had not yet enabled ring payload
WRITEs, head READs or notification feedback.

Before this trace, 15 archived failed attempts had the exact status/vendor
pair: nine server-only reports, five client-only reports and one on both
ends. Fourteen used read-ring and one credit-ring; 12 were echo and three
gRPC. Both busy polling and FD were represented. All had empty client
results. This is a search of failures, not a denominator, and only the
new trace identifies the failing WR directly.

## Do CM and RC share a flow?

**They use different queues but the same predicted client UDP source
port in this trace.** The [Ubuntu Azure source tag][azure] for ABI
`7.0.0-1024-azure` gives a more specific model than upstream Linux alone.
For IPv4 RoCEv2 the [CM route][route] and [UDP port helpers][fold] give:

```text
label = (31 * cm_source_port + 50051) & 0xfffff
udp_source_port = 0xc000 | ((label & 0x3fff) ^ (label >> 14))
```

The [CM REQ][req] uses a [management address handle][mad] built from the
primary path. [MANA's address vector][ah] folds its label directly. The
[RC receive-ready transition][rtr] copies the CM address attributes;
[MANA's RC configuration][rc] uses the same fold unless the label is
zero, when it falls back to QP numbers. All 1,126 labels were nonzero.
The [passive side][passive] also reads the label from the REQ rather than
recomputing it from reversed ports.

For CM port 40908 this predicts label `0x41d37` and UDP source port
56615. CM ports 40379 and 56762 give different labels but the same UDP
port. **These are driver inputs inferred from source, not a packet
capture.** The successful RTU and client token RECV also rule out a
simple account in which all traffic stopped in both directions. Shared
port selection does not establish identical forwarding or a common fault.

Linux [chooses an ephemeral CM port][alloc] starting at a random point,
checking live bindings and skipping the last automatically chosen port.
It [releases the binding][release] on ID destruction. The separate
[IB CM TIMEWAIT path][timewait] removes records keyed by remote CA GUID
and communication ID or QP number; it is not a TCP-style quarantine of
the CM source port.

### Reclassifying the 1,126 handshakes

In client connection order, group by predicted UDP source port with both
IP addresses and the service fixed. There were 1,088 distinct predicted
ports: 1,050 appeared once and 38 twice. "First" means within this trace,
not necessarily since boot. CM times below exclude the failed handshake.

| Observation | Successful / attempted | Median client CM (us) | Max client CM (us) |
|---|---:|---:|---:|
| First predicted UDP port use | 1,088 / 1,088 | 18,436 | 76,231 |
| Same predicted UDP port, different CM port | 18 / 18 | 16,785 | 52,223 |
| Same CM port | 19 / 20 | 14,981 | 28,158 |

- The failed reuse was batch 34, connection 4 (QP 24) to batch 36,
  connection 6 (QP 32). Client starts were 17.716 s apart; **15.923 s**
  elapsed from the earlier client `Disconnected` event to the new start.
  Batch 34 had 32 DREQ/DREP exchanges without CM retries or hardware
  counter changes. Another exact reuse succeeded only 7.260 s after
  disconnect.
- Two different-port aliases succeeded while the prior QPs were still
  connected, with starts 55.940 and 78.290 ms apart. Another alias
  succeeded 16.117 s after disconnect, close to the failed interval.
- Both QP numbers were deterministic by connection ordinal. QP 32/32
  worked in all 35 previous batches. Only one reuse repeated both CM
  port and QP pair, successfully, after 272.384 s from disconnect.
  All 2,252 logged initial send PSNs were distinct.

One failure in a stopped, retrospectively partitioned trace cannot
establish that reuse increases risk. Neither a repeated UDP port alone
nor an exact CM port match invariably breaks setup.

## Controlled source-port comparison

The follow-up used the same load with explicit client CM ports throughout.
Each planned four-batch block seeded two disjoint groups of 32 predicted
UDP ports, then revisited each group two batches later. The comparison
rotated the prior connection ordinal by two to change QP pair. Three
cases were interleaved: same CM port, different CM port with the same
predicted UDP port, and fresh CM and predicted UDP ports. "Fresh" is
relative to this campaign. Seed results are separate.

The [native resolver](../../../../rdma-io/rdma-io/src/v3/cm.rs) currently
passes no source address. The [low-level wrapper](../../../../rdma-io/rdma-io/src/cm.rs)
also turns an explicit source into a null pointer. The isolated diagnostic
retained `0.0.0.0:port` through the FFI call, left device discovery on
automatic binding, checked the selected port on both peers and disabled
benchmark-level connection retries. The stock wrapper does not explain
the first failure, which requested automatic binding.

An initial controller quoting error stopped the supervisor before the
listener started, with no CM activity. After correction, three complete
batches produced 281,343 echoes without request errors and three clean
server shutdowns. Batch four stopped on its third connection, the first
hard error. Two earlier exchanges in that batch succeeded; there was no
timed result. None of the remaining 36 batches ran.

| Arm | Successful handshakes / attempted | Max successful client CM (us) |
|---|---:|---:|
| Seed | 64 / 64 | 39,093 |
| Fresh | 11 / 11 | 21,391 |
| Same predicted UDP port only | 12 / 12 | 28,258 |
| Exact CM port reuse | 11 / 12 | 43,124 |

All 99 attempts matched the planned ports on both endpoints. The
receive-ready (RTR) initialization attributes returned by `rdma_init_qp_attr`
on **both sides** matched the predicted label, peer QP and peer starting
send PSN in every case. All 198 send PSNs were distinct. This validates
the CM inputs, not hardware state or the wire tuple.

### Controlled failure

In the controlled failure both sides supplied label `0xb114b`, unchanged
from the successful seed connection. All four posts succeeded. Relative
to each endpoint's own `ESTABLISHED`, the client received the server
token at +3,117 us and exhausted SEND retries at +9,227,799 us. The
server saw disconnect at +9,226,688 us, a flushed RECV at +9,227,142 us
and WC 21 on SEND at +9,227,548 us. Only the client recorded retry
exhaustion and a fatal error (+1 each). Neither side recorded RNRs.
Both also counted one duplicate DREQ and one DREP retry during teardown.
The hosts returned to idle aggregate resources with stable counters,
unchanged installed hashes and no new kernel warnings.

**Which endpoint exhausts retries is not a reliable indicator of which
direction made progress.** In both traces only the server-to-client
token completed at the receiver. Changing QP numbers and initial PSNs
did not prevent the recurrence.

All 11 successful controlled exact reuses were in batch three, 18.193 to
18.972 s after disconnect. The failed one was the first exact reuse of
batch four. Successful aliases spanned 17.001 to 19.010 s. This leaves
timing and batch effects unresolved. The earlier automatic run also
had a successful exact reuse after 7.260 s. Do not pool the stopped
campaigns, infer a safe delay or treat these counts as failure rates.

## Reuse interval test

The next campaign used byte-identical controlled-test binaries. Eight
32-connection batches first established a fresh-port baseline. Each
subsequent batch was to interleave 16 fresh ports, eight exact reuses
from one batch earlier (about 16 s) and eight from three batches earlier
(about 52 s). The plan rotated these groups across connection positions
and moved each reused port to a different QP pair. Fresh assignments
excluded predicted UDP ports seen in either earlier trace as well as
those already assigned in this campaign. The client used its own last
disconnect timestamp to pace the later batches.

| Group | Successful handshakes / attempted | Observation |
|---|---:|---|
| Fresh baseline | 256 / 256 | Max client CM 63,680 us; no CM retries or hardware counter changes |
| Fresh in mixed batch | 1 / 1 | Client CM 14,212 us; teardown error below |
| Short exact reuse | 0 / 1 | Client CM 4,880,405 us; server WC 12 |
| Long exact reuse | Not reached | No evidence for this interval |

The eight complete batches delivered 749,090 echoes with zero request
errors and clean shutdowns. Batch nine stopped at connection two, the
**first attempted reuse**. No timed result was accepted for that batch
and the remaining 31 batches did not run.

CM port 53890 moved from connection 13 (QP 60/60) in batch eight to
connection two (QP 12/12) in batch nine. The client starts were 17.221 s
apart, **15.634 s from disconnect to the next start**. Both endpoints
reported RTR label `0xa4141` on both uses, predicting UDP source port
49512. All 258 attempted connections matched planned ports and labels,
peer QP numbers and peer starting PSNs. All 516 send PSNs were distinct.

The client counted three REQ transmissions including one retry; the
server received two REQs. Both counted two REP/RTU exchanges. Passive
accept took 7,669 us on the failed connection. Relative to each side's
own `ESTABLISHED`, the client received the server token at +1,538 us.
The server's token SEND exhausted retries at +9,268,999 us; its RECV
flushed 88 us later. The client reported WC 21 on its token SEND after
disconnect. Requester timeouts increased by nine on the server and
eight on the client. Only the server recorded retry exhaustion and a
fatal error (+1 each). Neither side recorded RNRs.

The already-established fresh connection also logged client WC 21
after disconnect during cohort teardown. That was **QP 8, WR 256**,
not its successful token SEND (WR 128) or the failed setup on QP 12.
The error is not counted as a second handshake failure or a clean
shutdown. Both hosts returned to idle with stable counters, unchanged
installed hashes and no new kernel warnings.

This recurrence makes recent exact reuse worth avoiding in a diagnostic
control, but 257 successful fresh handshakes do not prove prevention.
The first-error stop prevented a comparison of short and long delays.

## Long-delay comparison

To test the longer interval without another short reuse preempting it,
the next campaign ran four seed batches and 36 comparison batches. Each
comparison batch paired adjacent connection positions, one fresh and
one exact reuse per pair, reversing the order in the next batch. Each
position saw each treatment 18 times. Reused ports came from fresh or
seed connections four batches earlier, always on a different QP pair.
Fresh ports excluded all 1,415 predicted UDP ports seen in the three
earlier traces as well as ports assigned in this run.

The client waited until at least 51.6 s after the last disconnect in
the source batch. Measured from **each port's own** client disconnect to
its next connect, the 576 intervals ranged from **51.606 to 52.709 s**
(median 52.038 s). The binaries matched the earlier controlled builds
byte for byte. There was no short-delay arm.

| Group | Successful / attempted | Median client CM (us) | p99 (us) | Max (us) |
|---|---:|---:|---:|---:|
| Seed | 128 / 128 | 17,743.5 | 53,255 | 56,064 |
| Fresh in paired batches | 576 / 576 | 18,813 | 38,896 | 235,363 |
| Exact reuse at about 52 s | 576 / 576 | 18,810 | 39,726 | 71,006 |

Times are per handshake from client connect to `ESTABLISHED`, with
nearest-rank p99. The median within-pair difference (reuse minus fresh)
was +160.5 us. All 1,280 connections matched the expected CM ports,
labels, QP pairs and peer starting PSNs. Each completed both token SENDs
and RECVs. Both endpoints counted exactly 1,280 REQ, REP, RTU, DREQ and
DREP messages in their respective directions, with **no CM retries,
duplicates, requester timeouts, RNRs or other hardware counter changes**.

Four handshakes took over 100 ms on one endpoint. The three slow passive
establishments (179 to 196 ms) occurred about 120 s apart, one in each
group. In each case the server dispatched the token RECV before observing
`ESTABLISHED`. The slow client establishment was on a fresh port. None
showed the CM retry or failed token completion of the WC 12 traces.
The timing alone does not identify the cause of these delays.

All 40 batches completed, with 3,704,689 echoes, zero request errors and
40 clean server shutdowns. Both hosts returned to idle with unchanged
installed hashes and no new kernel warnings.

**Implication:** a recent-port exclusion policy is worth testing, but
52 s is a tested interval, not a demonstrated cutoff. The shorter tests
stopped on failures and some even shorter reuses succeeded. This run
did not test a production allocator, port exhaustion or reuse across
independent client processes without controller coordination.
Provider-side evidence is still needed to locate the loss of progress.

[azure]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/commit/?h=Ubuntu-azure-7.0.0-1024.25
[route]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cma.c?h=Ubuntu-azure-7.0.0-1024.25#n3281
[fold]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/include/rdma/ib_verbs.h?h=Ubuntu-azure-7.0.0-1024.25#n4956
[req]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cm.c?h=Ubuntu-azure-7.0.0-1024.25#n1543
[mad]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cm.c?h=Ubuntu-azure-7.0.0-1024.25#n297
[ah]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/hw/mana/ah.c?h=Ubuntu-azure-7.0.0-1024.25#n32
[rtr]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cm.c?h=Ubuntu-azure-7.0.0-1024.25#n4146
[rc]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/hw/mana/qp.c?h=Ubuntu-azure-7.0.0-1024.25#n835
[passive]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cm.c?h=Ubuntu-azure-7.0.0-1024.25#n1717
[alloc]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cma.c?h=Ubuntu-azure-7.0.0-1024.25#n3750
[release]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cma.c?h=Ubuntu-azure-7.0.0-1024.25#n1990
[timewait]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cm.c?h=Ubuntu-azure-7.0.0-1024.25#n990
[cm-count]: https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-azure/+git/resolute/tree/drivers/infiniband/core/cm.c?h=Ubuntu-azure-7.0.0-1024.25#n3831

## Provenance

Original tag-6 ring, 128 KiB per direction, 4 KiB WRITE limit, pipeline
43 and 44 notification receives plus the token. Isolated diagnostic
builds used net-bench `d1c352e` and rdma-io `d18d659`, Ubuntu rdma-core
`61.0-2ubuntu3`, system librdmacm and the [private CQ rearm provider](../archive/2026-12-29/README.md#measured-software).
The diagnostic did not alter wire messages, retry parameters or queue
sizes. The following previews the planned load, not the tracing or stop
condition:

```sh
just bench sweep --dry-run --flavor rdma-read-fd --workload echo \
    --threads 2 --connections 32 --in-flight 1 --payload 64 \
    --warmup 0 --duration 1 --repeats 40
```

```text
7795beeff04f43c6f19bc72f72568a7f56a88bcb1c385b5a7d7602b9d688c01e  diagnostic server
4517651766f01af372e38d68cc4f7d9aa0fdb6f8669ebe0afb0fb6dc867ba910  diagnostic client
090d7fdf900a1d1ca6865f584feaf398f208e8fc107d673456bede32b0b6b59c  MANA provider
```

The controlled follow-up used the same source revisions and provider,
with explicit binding and extra RTR tracing in isolated builds:

```text
34079a0061b87a5751b37afde213e40753d8c38f2398f8ff4135d1aa25674605  port-test server
926b144728a6c5ef201d5edc8c54f225b7ca107127a1bfbce33090f81e78ab62  port-test client
```

Both monitors exited, staging was removed and installed hashes were
unchanged. Both hosts returned to their idle aggregate RDMA counts with
unchanged boot IDs, active ports, kernel taint and hugepage availability.
No new kernel warnings were observed. The error counters remained elevated
but stable after the failure.
