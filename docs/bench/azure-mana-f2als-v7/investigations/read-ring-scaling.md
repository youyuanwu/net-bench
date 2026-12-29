# Read-ring connection scaling and TLS gRPC on Azure MANA

2026-12-27 UTC | [Design](../../../read-ring.md) | [Early feedback](reposts.md#early-feedback-experiment) | [Environment](../archive/2026-12-29/README.md#test-environment)

**2026-12-28 update:** In the [integrated comparison](#integrated-read-ring-comparison),
both new protocols avoided the observed stalls, but native 64 B echo at
depth 32 missed the throughput target. A [balanced repeat](#native-depth-32-balanced-repeat)
with identical timing binaries did not reproduce the loss. The original
study below used different binaries.

**Prototype results.** The early
feedback prototype reached at least 95% of the original median at all 20
tested loads. Two native gRPC setup attempts failed, one per implementation.
Three of four prototype libfabric FD gRPC runs at 16 connections recorded
individual RPCs over 100 ms. A [24-run follow-up](#libfabric-grpc-release-experiment)
reproduced the outliers during teardown and separated them from setup
retries. Keep the protocol experimental.

## Scope and selection

The controller accepted 92 runs (46 complete original/prototype pairs)
and stopped on the second hard error. All loads have two pairs. Six have
a third pair. There were 120 planned timing slots, one authorized replacement
of a setup failure, one unreplaced failure and 27 unattempted slots.
Failures are not zero-rate measurements. Using just the first two rounds
also leaves every median ratio above 95%; the small sample does not
establish equivalence.

Each endpoint used two workers. Echo used 64 B at depth 32. TLS unary
gRPC used a 64 B request name at depth 16 or a 64 KiB name at depth four.
Depth is per connection. The server and client used matching policies.
Each run had one second of warmup and three measured seconds. Treatment
order alternated between rounds for each load.

Original is the sender without a record-count guard. Early is the
[independent repost counter](reposts.md) with the previously selected
window / remaining-slot threshold: 128 / 32 native and 256 / 64 libfabric.
Both kept send depth 43. At 130 receive entries per native QP including
token and FIN, seven connections fit the shared 1,024-entry busy CQ
(910 entries) but eight do not (1,040). The FD rows use dedicated queues,
not an increased busy CQ. Seven connections is the crossover for comparing
polling modes. The libfabric prototype used a 516-entry combined CQ per
endpoint instead of the original 256.

## Matched results

Medians of accepted runs. Rates are completed operations/s at 64 B and
one-direction request payload Gbit/s at 64 KiB (`RPC/s * 65536 * 8 / 1e9`).
Change compares unrounded medians at **the same load and polling mode**.
Paired p99 and client CPU columns show original / early. Percentiles
are medians of per-run percentiles. CPU is not measured at a fixed rate.

### Busy polling

| Transport | Load | Connections | Pairs | Original | Early | Change | p99 us | CPU us/op |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Native | Echo 64 B | 2 | 2 | 185,716.8 | 196,207.7 | +5.6% | 394.5 / 357.0 | 9.97 / 9.40 |
| Libfabric | Echo 64 B | 2 | 2 | 191,122.7 | 212,748.7 | +11.3% | 463.5 / 318.0 | 10.46 / 9.39 |
| Native | gRPC 64 B | 2 | 2 | 78,749.3 | 77,836.5 | -1.2% | 562.5 / 520.0 | 24.35 / 24.74 |
| Libfabric | gRPC 64 B | 2 | 2 | 86,707.8 | 92,344.7 | +6.5% | 670.5 / 383.0 | 23.12 / 21.66 |
| Native | Echo 64 B | 7 | 2 | 696,588.5 | 665,533.3 | -4.5% | 382.5 / 387.0 | 2.53 / 2.63 |
| Libfabric | Echo 64 B | 7 | 2 | 677,442.7 | 692,326.7 | +2.2% | 565.0 / 434.5 | 2.95 / 2.88 |
| Native | gRPC 64 B | 7 | 2 | 209,259.0 | 210,499.5 | +0.6% | 773.0 / 747.0 | 9.50 / 9.41 |
| Libfabric | gRPC 64 B | 7 | 2 | 193,425.3 | 218,829.5 | +13.1% | 959.0 / 796.0 | 10.31 / 9.11 |
| Native | gRPC 64 KiB | 7 | 2 | 9.754 | 9.778 | +0.2% | 2,705.0 / 2,777.0 | 101.68 / 101.54 |
| Libfabric | gRPC 64 KiB | 7 | 2 | 6.122 | 6.158 | +0.6% | 4,379.0 / 4,293.0 | 171.11 / 170.02 |

### Dedicated FD

| Transport | Load | Connections | Pairs | Original | Early | Change | p99 us | CPU us/op |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Native | Echo 64 B | 7 | 3 | 645,815.3 | 640,743.0 | -0.8% | 418.0 / 422.0 | 2.17 / 2.25 |
| Libfabric | Echo 64 B | 7 | 3 | 656,673.3 | 639,691.0 | -2.6% | 576.0 / 425.0 | 2.56 / 2.67 |
| Native | gRPC 64 B | 7 | 3 | 195,946.7 | 200,158.0 | +2.1% | 906.0 / 736.0 | 9.93 / 9.79 |
| Libfabric | gRPC 64 B | 7 | 3 | 190,059.0 | 188,054.3 | -1.1% | 979.0 / 835.0 | 10.36 / 10.40 |
| Native | Echo 64 B | 16 | 3 | 1,361,472.7 | 1,410,044.0 | +3.6% | 482.0 / 462.0 | 1.39 / 1.35 |
| Libfabric | Echo 64 B | 16 | 3 | 1,312,739.0 | 1,295,832.3 | -1.3% | 544.0 / 527.0 | 1.51 / 1.53 |
| Native | gRPC 64 B | 16 | 2 | 206,025.5 | 207,191.7 | +0.6% | 1,850.0 / 1,764.5 | 9.55 / 9.48 |
| Libfabric | gRPC 64 B | 16 | 2 | 205,746.0 | 202,248.0 | -1.7% | 1,973.0 / 2,060.0 | 9.62 / 9.80 |
| Native | gRPC 64 KiB | 16 | 2 | 12.978 | 13.218 | +1.9% | 4,971.0 / 4,813.0 | 77.72 / 77.21 |
| Libfabric | gRPC 64 KiB | 16 | 2 | 9.891 | 9.880 | -0.1% | 6,339.0 / 6,321.0 | 103.37 / 103.84 |

From seven to 16 dedicated-FD connections the prototype more than doubled
64-byte echo throughput on both transports. Small RPC throughput grew much
less: native went from 200,158 to 207,192 RPC/s and libfabric from 188,054
to 202,248 RPC/s. Both RPC p99s more than doubled.

## Failures and tail latency

**Native setup.** Both failures were at 64 B/depth 16, before a timed
gRPC result. The server reported `rh2 accept failed` with WC status 12
(`IBV_WC_RETRY_EXC_ERR`), vendor `0x1c6`. The client reported connection
closure during ring setup. In each interval requester timeouts increased
by nine on the server and eight on the client. Server retry exhaustion
and fatal errors each rose by one. Neither interval recorded an RNR.

- Seven busy connections, early feedback: five token exchanges were
  logged on each side. The authorized replacement passed after an idle
  health check. Its timing is included.
- Sixteen dedicated-FD connections, original: the third attempt failed.
  The campaign stopped without another retry.

The same status occurred [before the prototype](../archive/2026-12-29/grpc-peak-bandwidth.md).
These logs do not identify the failed work request or prove a shared root
cause. A subsequent [instrumented setup failure](setup-retries.md)
identified the server's first token SEND, before ring traffic began.

**Libfabric FD.** At 16 connections the prototype recorded 64 KiB RPC
maxima of 150,143 and 183,935 us versus 63,615 and 91,583 us for the
original. One 64 B prototype run reached 192,255 us. The 150,143 us
run had no RDMA counter changes on either host. The other two had RNRs
and requester timeouts. The gRPC snapshots include setup and teardown:
they cannot explain individual slow RPCs. An RPC maximum is not a
per-connection reply gap. The original runs lack per-RPC timestamps;
the follow-up below is independent evidence, not a reclassification.

## Libfabric gRPC release experiment

**The last RPCs competed with teardown on the same two Tokio workers.**
The [unpaced client](../../../../crates/bench-common/src/grpc.rs) stops
issuing requests at the cutoff but counts accepted requests that finish
later. As the last task on each channel returns, that connection can
close while other connections still have outstanding RPCs.

On the same MANA hosts, repeat both 16-connection FD gRPC loads with
both protocols. Compare normal release against retaining one extra
client handle per channel until **all** RPC tasks have joined, then
dropping those handles before waiting for HTTP/2 and transport drain.
This changes neither the cutoff nor which completions enter the histogram.
Both policies used the same instrumented binaries. Three pairs per row,
reversing release order in the second round. No failed attempts.

| Protocol | Payload / depth | Median RPC/s normal / held | Worst RPC us normal / held | RPCs >=100 ms normal / held |
|---|---|---:|---:|---:|
| Original | 64 B / 16 | 202,266 / 202,314 | 8,104 / 6,431 | 0 / 0 |
| Original | 64 KiB / 4 | 19,153 / 19,144 | 51,986 / 10,561 | 0 / 0 |
| Early | 64 B / 16 | 200,862 / 204,675 | 161,428 / 6,988 | 3 / 0 |
| Early | 64 KiB / 4 | 18,886 / 18,903 | 156,554 / 9,726 | 4 / 0 |

Worst times are raw elapsed microseconds, not histogram bucket bounds.
All seven slow calls in three runs started within 3.621 ms of cutoff
and finished after it. The longest RPC completed **before** cutoff across
all 24 runs took 16,869 us. In the three affected runs, eight, nine and
four client endpoint closes started before the last RPC completed.
In all 12 held runs, no client close began before all RPC tasks joined.

### Where the time went

The [completion driver](../../../../libfabric-io/libfabric-io/src/completion.rs)
retires the endpoint, unlocks its state and drops that state synchronously.
There were 43 pending entries at every original close and 256 at every
early close. The verbs domain required local registration. Each
[receive slot](../../../../libfabric-io/libfabric-io/src/completion/slot.rs)
owns a [buffer](../../../../libfabric-io/libfabric-io/src/endpoint.rs)
whose destructor closes its memory registration.

| Client time per endpoint, median (us) | Original | Early |
|---|---:|---:|
| Retire endpoint and pending work | 648.5 | 657 |
| Unlock and drop remaining state | 5,883.5 | 35,436 |
| Total through state drop | 6,560 | 36,124 |

Each column covers 192 client closes; medians need not add. The trace
times the whole state drop, not individual deregistrations. In one
64 KiB early run, both client workers were simultaneously inside close
for about 133 ms before the final RPC finished. Holding channels moves
this work out of the RPC completion path; it does not eliminate the cost
or relax DMA ownership rules.

### Recovered retries were separate

The client sampled port counters after TLS setup, after warmup and after
all RPC tasks joined. In every trial the first sample already equaled the
post-drain totals for requester and responder RNRs and requester timeouts.
On both hosts, 50 ms polling placed every observed RNR increase before
the last local setup token completed. Some timeout sampling intervals
straddled that completion; none started after it. Use each host's own
clock. Port totals cannot identify a particular QP or work request.

| Protocol (12 runs each) | Client / server requester timeouts | Median client ring exchange (ms) |
|---|---:|---:|
| Original | 1 / 0 | 10.668 |
| Early | 21 / 9 | 203.663 |

Exchange timing includes posting the token receive, preposting
notifications and completing the token exchange. The
[libfabric ring](../../../../libfabric-io/libfabric-io/src/stream/read.rs)
does this after endpoint connection. A peer can be ready to send before
the other side has posted its token receive. This is a setup hypothesis,
not proof that the larger prepost causes the retries. No CM retries or
hard errors occurred. This is distinct from [native WC 12](setup-retries.md).

All 7,975,281 RPCs completed without reported errors. All 24 servers
shut down cleanly. Staging was removed, installed hashes were unchanged
and both hosts returned to idle. These diagnostic runs are not pooled
with the scaling study. The release change was diagnostic only.

## Libfabric wrapper fix

The next 12 runs used **normal channel release** on both sides of the
comparison. Both builds used the isolated early-feedback protocol, 256
notification slots plus FIN, send pipeline 43, refresh threshold 64 and
the same 16-connection FD gRPC loads. This is not a change to the stock
`LFR1` wire format or its 44 notification receives.

The modified wrapper gives each receive a distinct byte of one
[registered pool](../../../../libfabric-io/libfabric-io/src/completion/slot.rs).
The [shared Tokio driver](../../../../libfabric-io/libfabric-io/src/completion/tokio_fd.rs)
awaits endpoint cleanup on the blocking pool with at most four jobs at
once. The two changes were tested together, not independently. Successful
notification registrations fell from 4,112 to 16 per host per run.
All 256 unused slots were still pending at each close. Cleanup ran on
different threads from the token exchanges in the modified build.

| Client metric | Previous wrapper | Pool + blocking retirement |
|---|---:|---:|
| Median close through state drop (us) | 35,911.5 | 2,300.5 |
| Median unlock and state drop alone (us) | 35,171 | 645 |
| 64 B median RPC/s | 203,464 | 198,823 |
| 64 B median p99 / worst RPC (us) | 2,045 / 7,372 | 2,431 / 14,890 |
| 64 KiB median RPC/s | 18,411 | 18,719 |
| 64 KiB median p99 / worst RPC (us) | 6,515 / 271,721 | 6,371 / 39,018 |
| RPCs >=100 ms | 18 | 0 |

There were three pairs per payload, alternating build order, and 96
client closes per build. All 18 outliers crossed the cutoff. The result
supports fixing the wrapper rather than changing RPC accounting. It does
not show a universal latency improvement: the 64 B p99 rose and median
rate fell 2.3%. The 64 KiB median rate rose 1.7%.

**Setup remains separate.** Combined client and server requester timeouts
fell from 28 to one, but requester RNRs rose from 28 to 90. All 90 were
on the modified client, paired with 90 server responder RNRs. Client
counters had reached post-drain totals by TLS readiness. Median client
token exchange time per connection rose from 413 to 658 ms, even though
the median span from the first exchange start to the last completion
per cohort fell from 1,458 to 929 ms. Pooling does not guarantee that
the peer has posted its setup token receive.

All 3,949,596 RPCs completed without request errors, all 12 servers shut
down cleanly and both hosts returned to idle with unchanged installed
hashes. A subsequent local TCP regression test covered a peer disconnect
after credit-ring setup: the driver must collect the final CQ sweep and
fail an unfinished exchange rather than wait for a stopped poller. That
error-path correction was not part of the MANA timing builds.

## Libfabric token preposting

2026-12-28 UTC. **Post the 58-byte setup receive on both endpoints after
`fi_enable` and before `fi_connect` or `fi_accept`.** This was the only
tested order with no receiver-not-ready (RNR) events in either direction.
The ordering experiment used an isolated `LFR2` prototype. The
[LFR1 verification](#lfr1-verification) below tested the wrapper change.

In the preceding pooled runs, 72 of 96 client token exchanges took
657.512 to 672.119 ms. The other 24 took less than 4 ms. The
[generic connection path](../../../../libfabric-io/libfabric-io/src/endpoint.rs)
waits for `FI_CONNECTED` before handing back the endpoint. The
[ring driver](../../../../libfabric-io/libfabric-io/src/stream/read.rs)
only posts its token receive when first polled. The peer can finish
establishment and send its token in that gap.

### Ordering experiment

The same pair of diagnostic binaries ran all three policies. Keep the
pooled `LFR2` configuration, 16 connections, two workers, FD polling,
normal channel release and both TLS gRPC loads from the wrapper experiment.
Move **only** the token receive. Each endpoint still waits for
`FI_CONNECTED`, posts the 257 notification receives including FIN and
prepares the grants before sending its token. No wire or timer changes.
Rotate the three policies across three planned rounds per load.

| Token receive timing | Completed runs | Connections | Client / server requester RNRs | Median client SEND to CQ (us) | Median client exchange (us) | Client SENDs >=100 ms |
|---|---:|---:|---:|---:|---:|---:|
| Both after connection | 2 | 32 | 30 / 1 | 657,158.5 | 658,269 | 24 |
| Server before accept only | 3 | 48 | 0 / 1 | 326 | 3,063 | 0 |
| Both before connect / accept | 3 | 48 | 0 / 0 | 336 | 2,816 | 0 |

Each group includes both payload sizes. The two preposting groups each
have an extra 64 B run. Times are per connection on the client clock:
SEND post return to completion dispatch, and first ring exchange poll
through token validation. The latter excludes work moved before CM.
Including CM, the median per-run span from the first client connect
through the last validated token was 984, 314 and 312 ms respectively.
All 24 slow baseline SENDs took 656,955 to 657,955 us. Port counters are
not per-request traces: do not equate each RNR with a slow SEND or infer
a particular hardware timer.

Server-only preposting addressed the client SEND delays, but one server
requester RNR remained. With both sides preposting, the longest SEND to
CQ interval was 393 us on the client and 457 us on the server. In 45 of
48 exchanges the server dispatched its token RECV **before posting its
own SEND**. The new path must preserve early completions rather than
posting a second receive at stream startup.

Eight accepted runs completed 3,215,579 RPCs with zero request errors,
no RPCs of 100 ms or more, no requester timeouts and clean server shutdowns.
Client counters were already at post-drain totals by TLS readiness.
These results support a receive-readiness race, not a guarantee against
all connection failures.

### Stopped baseline attempt

Attempt nine (both receives late, 64 B) stopped the study. Neither a
replacement nor the remaining nine trials ran. Both hosts counted 16
REP/RTU exchanges, but each logged only 15 validated tokens, missing
connection four. The client counted one CM REQ retry. The server reported
`fi_cq_read` with error 5 and provider code 12. The [verbs CQ mapping](https://github.com/ofiwg/libfabric/blob/v2.1.0/prov/verbs/src/verbs_cq.c#L269)
reports `FI_EIO` and the verbs completion status, here TX retry exhaustion,
not RNR retry exhaustion. The client reported a broken pipe. No timed
result was produced.

Requester timeouts rose by eight on the client and nine on the server.
The server recorded one retry exhaustion and one fatal error. The cohort
also had 13 client requester RNRs. The retry pattern resembles the
[native setup failures](setup-retries.md), but the trace did not capture
CM ports, vendor syndrome or the failed work request. It cannot establish
port reuse or attribute those RNRs to the failed connection. Both hosts
returned to idle with stable counters, unchanged installed binaries and
no new kernel warnings.

### Implementation constraints

The [libfabric 2.1 CM contract](https://github.com/ofiwg/libfabric/blob/v2.1.0/man/fi_cm.3.md#L133)
permits receive buffers before connection, unlike outbound transfers.
For the tested RC path the [verbs provider](https://github.com/ofiwg/libfabric/blob/v2.1.0/prov/verbs/src/verbs_ep.c#L1049)
creates the server QP during enable. On the client it can
[queue the receive](https://github.com/ofiwg/libfabric/blob/v2.1.0/prov/verbs/src/verbs_ep.c#L137)
and [post it after QP creation](https://github.com/ofiwg/libfabric/blob/v2.1.0/prov/verbs/src/verbs_eq.c#L877)
before route resolution and `rdma_connect`.

Use a read-ring-specific connection path. A generic endpoint cannot
guess its first message or consume a user's receive. Keep the token buffer
and MR owned through CM failure or timeout. On success hand the original
operation ID, buffer, receive-depth charge and completion ticket to the
async registry **before its first poll**. Preserve the existing endpoint
retirement rules on failed close. The isolated TCP loopback test checked
ticket handoff, depth accounting and delivery of the following receive;
it did not exercise the RC wire protocol.

### LFR1 verification

The [benchmark](../../../../crates/libfabric-bench/src/lib.rs) now uses
the [dedicated setup path](../../../../libfabric-io/README.md#pipelined-read-ring-streams)
on both peers. The working-tree `LFR1` build retained the head-only
sender guard, send depth 43 and 44 pooled notification receives plus
the setup token. It used neither the experimental repost counter nor
the channel-holding workaround.

Eight uninstrumented checks on the same MANA pair covered FD and busy
polling, each with 16 connections and two workers per host. Each mode ran
64 B echo at depth 32, 64 B TLS gRPC at depth 16 and both workloads at
64 KiB/depth four. Each point ran once with one second of warmup and
three seconds of measurement.

All 128 connections completed setup. Neither host recorded any RNR,
requester timeout, CM retry or hard error. The clients completed
6,426,728 echoes and 1,425,363 RPCs without request errors. All eight
servers shut down cleanly. Both hosts returned to idle with unchanged
installed binaries and no new kernel warnings. These are setup and
interoperability checks, not a throughput comparison or a fix for
[MANA port reuse](setup-retries.md).

## Validation and reproduction

Accepted runs completed 92,469,086 echoes and 19,798,930 TLS RPCs with
zero reported request errors. Every accepted server emitted ready and
clean shutdown events. This does not establish TLS `close_notify`.
All 348 echo connections passed a 131,089-byte patterned exchange before
warmup and completed measured echoes. No client echo RNR or timeout was
observed after that setup check. Accepted native trials recorded no
counter changes. Accepted prototype libfabric FD trials recorded 15
client and 12 server requester timeouts including setup and shutdown;
the original recorded none. No new kernel warnings or residual resources
were observed. Staging was removed and installed hashes were unchanged.

Same [UK South Azure VM pair](../archive/2026-12-29/README.md#test-environment) and
[software revisions](reposts.md#reproduction-and-provenance). All eight
executables matched the earlier confirmation hashes: `cleanctrl` in
[the original study](reposts.md#reproduction-and-provenance) and
`cleancounter` in [early feedback](reposts.md#early-feedback-experiment).
Both prototype endpoints used `REPOST_WINDOW=128 REPOST_LOW=32` for
native or `REPOST_WINDOW=256 REPOST_LOW=64` for libfabric. These settings
require the isolated builds, not the installed programs.

Preview the planned grid for each policy offline. The runner also
checked the prototype's larger CQ, receive and registration requirements
against the discovered device limits before staging.

```sh
preview() {
    just bench sweep --dry-run --flavor "$1" --connections "$2" --threads 2 \
        --workload "$3" --payload "$4" --in-flight "$5" \
        --warmup 1 --duration 3 --repeats 3
}
busy=rdma-read-busy,fabric-read-busy
fd=rdma-read-fd,fabric-read
preview "$busy" 2,7 echo 64 32
preview "$busy" 2,7 grpc 64 16
preview "$busy" 7 grpc 65536 4
preview "$fd" 7,16 echo 64 32
preview "$fd" 7,16 grpc 64 16
preview "$fd" 16 grpc 65536 4
```

## Integrated read-ring comparison

2026-12-28 UTC. **The new protocols passed the observed reliability checks
but only 11 of 12 loads met the 95% throughput target.** Native 64 B echo
at depth 32 lost 10.4%. This is a fresh comparison, not a continuation
of the stopped prototype series.

### Matched loads

Each row is three adjacent control/new pairs on the same
[Azure MANA hosts](../archive/2026-12-29/README.md#test-environment). One second of warmup,
three measured seconds, unpaced. Echo used two workers, two connections
and busy polling. TLS unary gRPC used one worker and seven connections
with busy polling, or two workers and 16 connections with dedicated FD.
Worker counts are per endpoint; depth is per connection.

Rates are medians of completed operations/s at 64 B and one-direction
payload Gbit/s at 64 KiB. Change uses unrounded medians. The last two
columns are control / new medians of per-run p99 and client CPU time.
These are not fixed-rate CPU comparisons.

| Transport | Workload | Depth | Control | New | Change | p99 us | CPU us/op |
|---|---|---:|---:|---:|---:|---:|---:|
| Native | Echo 64 B | 256 | 230,394.7 | 253,084.3 | +9.85% | 461 / 379 | 8.12 / 7.43 |
| Libfabric | Echo 64 B | 256 | 219,476.7 | 262,302.3 | +19.51% | 1,883 / 1,974 | 9.05 / 7.60 |
| Native | Echo 64 B | 32 | 203,731.0 | 182,516.3 | **-10.41%** | 355 / 379 | 9.24 / 10.23 |
| Libfabric | Echo 64 B | 32 | 185,388.7 | 189,378.0 | +2.15% | 587 / 372 | 10.73 / 10.54 |
| Native | Echo 64 KiB | 4 | 3.310 | 3.196 | -3.45% | 1,230 / 1,268 | 304.66 / 310.02 |
| Libfabric | Echo 64 KiB | 4 | 1.881 | 2.140 | +13.79% | 1,377 / 1,288 | 555.66 / 488.32 |
| Native | Busy gRPC 64 B | 16 | 130,275.3 | 130,271.0 | <0.01% loss | 1,122 / 1,031 | 7.69 / 7.70 |
| Libfabric | Busy gRPC 64 B | 16 | 126,683.7 | 127,762.3 | +0.85% | 1,293 / 1,094 | 7.89 / 7.85 |
| Native | FD gRPC 64 B | 16 | 205,815.0 | 204,295.3 | -0.74% | 1,849 / 1,808 | 9.52 / 9.57 |
| Libfabric | FD gRPC 64 B | 16 | 205,024.0 | 205,608.0 | +0.28% | 2,039 / 1,996 | 9.62 / 9.61 |
| Native | FD gRPC 64 KiB | 4 | 13.037 | 12.927 | -0.84% | 4,915 / 4,935 | 77.89 / 78.41 |
| Libfabric | FD gRPC 64 KiB | 4 | 10.104 | 9.814 | -2.87% | 6,215 / 6,279 | 101.15 / 103.47 |

The shallow native loss appeared in all three pairs (-16.94%, -17.25%,
-6.09%). Neither arm had an RNR or timeout at this load. Both connections
made progress: the slower connection in each new run completed at least
94% of that run's mean per-connection count. Median client CPU/op and p99
both increased. These results differ from the [earlier prototype](reposts.md#early-feedback-experiment);
they do not isolate a cause. The schedule rotated workloads and reversed
transport order, but **did not reverse treatment order within a given
row**. Native ran new first at depth 32 in every round. See the
[balanced repeat](#native-depth-32-balanced-repeat) below.

### Progress and errors

All 72 runs completed: 540 connections, 15,851,740 measured echoes,
12,814,124 measured RPCs, zero reported request errors and 72 clean server
shutdowns. Every connection completed measured work. The 72 echo
connections also passed a separate 131,089-byte pattern check before
warmup. Timed echoes were not individually compared. TLS `close_notify`
was not observed by the benchmark.

| Arm (18 runs each) | Requester RNRs | Requester timeouts | Echo gaps >=100 ms | Worst echo gap | Worst RPC |
|---|---:|---:|---:|---:|---:|
| Native tag 6 | 4 | 0 | 4 | 656.649 ms | 9.135 ms |
| Native tag 8 | 0 | 0 | 0 | 2.391 ms | 9.710 ms |
| Libfabric LFR1 | 42 | 8 | 8 | 1,058.581 ms | 63.665 ms |
| Libfabric LFR2 | 0 | 0 | 0 | 8.317 ms | 64.616 ms |

The counters sum requester deltas across both hosts, not responder
observations of the same traffic. All increases occurred in four
depth-256 echo controls (one native and all three libfabric). The client
sample after pattern verification or TLS readiness and a 75 ms settling
delay showed no setup increments. Its monitor first saw increases 30-54 ms
into warmup on libfabric and during measurement on native. These are
port-wide observations, not per-WR timestamps. Echo gaps include the wait
for the first reply, warmup and drain; RPC maxima include warmup and
cutoff-crossing calls. The largest measured new RPC histogram value was
43.423 ms. No CM retries, hard errors, new kernel warnings or residual
RDMA resources were observed. This does not rule out the separate
[MANA setup failure](setup-retries.md).

### Build and scope

Isolated release builds used net-bench `d1c352e`, rdma-io `d18d659` and
libfabric-io `7f0f79c` as bases. Native control used the upstream tag-6
sender. Libfabric control used the upstream unguarded LFR1 sender with
the same preposted setup, pooled notifications and bounded Tokio
retirement as LFR2. Neither control used the interim head-only guard.
The integrated builds used the [working-tree protocols](../../../read-ring.md)
with send pipeline 43 and window / low water 128 / 32 and 256 / 64.
These comparisons include the larger receive queues and libfabric CQ,
not just the counter algorithm. The same client diagnostics were applied
to both arms. Staged executable hashes were checked, temporary binaries
removed and installed hashes verified unchanged.

<details>
<summary>SHA-256 of the local source patches against those bases</summary>

```text
86c29ce42ce29bf4e9c4b0cfe026e87a4386759dd373ccb9ce7d3e250b2f6029  integrated native crate
dd52c433fc656c0b1bcd4346db0b48572bfaec1067b1d37dee49cb1909f7a90e  integrated libfabric crate
8e8142773cc4bd56fccb6590127e5610805eac8d6c8208c13670b5e33b01a568  integrated benchmark crates
80426e7afab54177222d0f90bc179a3d4fee2b95bff440ce69c2fbb329d4a57a  common diagnostics
```
</details>

## Native depth-32 balanced repeat

2026-12-28 UTC. **The 10.41% loss did not reproduce.** In eight fresh
timing pairs, native tag 8 reached 112.7% of the tag 6 median, above
the 95% target. All four timing executable hashes matched the integrated
comparison. Do not pool these runs with the original three pairs or
interpret the new median as a stable speedup.

Both peers used `rdma-read-busy`, two workers, two connections, 64-byte
echoes at depth 32 per connection, one second of warmup and three measured
seconds. Each eight-pair block used AB, BA, BA, AB, AB, BA, BA, AB with
A = tag 6 and B = tag 8. The timing block retained the common client
pattern and progress checks but had no internal feedback probes.

| Timing metric | Tag 6 | Tag 8 |
|---|---:|---:|
| Median echoes/s | 186,185 | 209,840 |
| Range of echoes/s | 170,139-225,652 | 187,600-258,455 |
| Median p50 / p99 (us) | 328.5 / 399 | 286 / 349 |
| Median client CPU (us/op) | 9.69 | 8.60 |
| Worst reply gap including warmup and drain (us) | 3,040 | 2,159 |

Tag 8 won six of eight timing pairs. The median within-pair change was
+9.42% (range -2.97% to +38.09%). The change between arm medians was
+6.38% in the four tag-6-first pairs and +20.78% in the four tag-8-first
pairs. Even the order used in the earlier losing series now favored tag 8.
Order alone does not explain the earlier result.

### Feedback diagnostics

A separate eight-pair block instrumented both peers. Tag 6 and tag 8
medians were 187,692 and 197,755 echoes/s (+5.36%). These are not the
timing results above. Each table entry below is the median of 16
connection-level observations per arm and endpoint, covering the pattern
check, warmup, measurement and drain.

| Metric | Client 6 | Client 8 | Server 6 | Server 8 |
|---|---:|---:|---:|---:|
| Feedback READs per 1,000 WRITEs | 0.50 | 10.50 | 0.92 | 10.46 |
| Mean READ post-to-collection time (us) | 330.0 | 335.7 | 329.4 | 335.7 |
| WRITEs accepted with READ outstanding | 0.09% | 31.60% | 0.15% | 22.37% |
| Byte-pressure wait (ms) | 57.213 | 0.511 | 51.854 | 0 |
| Total admission wait (ms) | 57.277 | 0.520 | 51.854 | 0 |

READ time includes scheduling and overlaps WRITEs; it is not time
blocked. Tag 8 clients encountered 26 notification-pressure intervals
totaling **70.47 us across all 16 connections**. Servers encountered
none. The slowest diagnostic tag 8 run (169,173 echoes/s) spent only
15.8 us across both clients waiting for notification slots. Slot
exhaustion does not explain that slow run.

The median per-run server/client WRITE count ratio was 0.536 on tag 6
and 0.693 on tag 8. On tag 8 the slowest run had the highest ratio
(0.753). The server echoes available prefixes, so more WRITEs for the
same request count are consistent with less coalescing. This is a lead
for measuring receive batching and scheduling, not evidence of causation.
The traces do not isolate the CPU cost of posting or collecting READs.

Wait time counts completed intervals between blocked admission and
the next unblocked attempt or change of reason. After run 20 the
checker stopped on one open tag 6 client interval. A write can be
cancelled at cutoff without another admission attempt. No READ was
outstanding, both connections drained, and server shutdown and hardware
checks passed. The checker retained the count but excluded the unfinished
duration. The same sample was revalidated, then only the remaining 12
runs were executed. No sample was replaced.

All 32 runs passed: 64 connections and pattern checks, 9,766,415 timing
echoes and 9,166,412 diagnostic echoes. No reported errors, 100 ms gaps,
CM retries, RNRs, requester timeouts, new kernel warnings or leaked
resources. Both hosts returned to idle with installed hashes unchanged.
