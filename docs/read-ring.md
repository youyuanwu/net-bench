# Read-ring flow control: independent notification and byte windows

**Status: implemented locally; the shallow native result varied across runs.**
The [72-run integrated MANA comparison](bench/azure-mana-f2als-v7/current/read-ring-scaling.md#integrated-read-ring-comparison)
recorded no RNRs, requester timeouts or 100 ms stalls on the new protocols.
Eleven of 12 loads met the throughput target. Native 64 B echo at depth
32 retained 89.6% of control throughput in that campaign. A separate
[balanced repeat](bench/azure-mana-f2als-v7/current/read-ring-scaling.md#native-depth-32-balanced-repeat)
with identical timing binaries reached 112.7% across eight pairs. The
loss did not reproduce; the measurements do not establish a stable gain.

Tag 8 and `LFR2` replace tag 6 and `LFR1` respectively. Rebuild both
peers before use. The [first Azure prototype](bench/azure-mana-f2als-v7/current/reposts.md)
missed the throughput target at shallow depth. [Early feedback](bench/azure-mana-f2als-v7/current/reposts.md#early-feedback-experiment)
reached at least 95% of original throughput at all six confirmed echo
loads. The [connection scaling and TLS gRPC study](bench/azure-mana-f2als-v7/current/read-ring-scaling.md)
met the rate target on completed pairs but stopped after two native
setup failures. A [libfabric gRPC follow-up](bench/azure-mana-f2als-v7/current/read-ring-scaling.md#libfabric-grpc-release-experiment)
isolated long final RPCs to concurrent teardown. [Preposting the setup
receive on both endpoints](bench/azure-mana-f2als-v7/current/read-ring-scaling.md#libfabric-token-preposting)
eliminated observed setup RNRs in a small, stopped experiment.
Those earlier prototype studies are separate from the integrated comparison.

This design covers native RDMA and libfabric read rings. It changes both
wire formats, not the stream I/O API. The two transports remain separate
protocols. No changes to credit rings, SEND/RECV, rsocket or rrsocket are
required.

## Decision

Return a notification slot when the receiver has **successfully reposted
the receive**, not when the application reads the payload. Keep the
consumed byte head for protecting ring memory. Fetch both values with one
RDMA READ. Advertise the actual receive window during setup instead of
inferring it from the local send pipeline.

For traffic from A to B, three independent resources gate admission:

| Resource | Charged by | Returned to A by |
|---|---|---|
| A's local send queue and source storage | Accepted local work | Successful local completion and collection |
| B's posted notification receives | One per data or padding WRITE | Observing B's cumulative repost count advance |
| B's payload ring | Data bytes and skipped wrap suffixes | Observing B's consumed head advance across whole records |

Keep the existing ordered WRITE-with-immediate data path. No reverse
credit SENDs, payload READs, new memory registrations or per-WRITE round
trips. The receiver need not poll the application to return notifications.
It still needs driver progress, and unread bytes still exert backpressure.

## Why another protocol revision

With 44 posted receives, the original sender could recycle locally
completed WRITEs before the peer replenished its queue. At 64 B/depth
256, [increasing the receive count to 258](bench/azure-mana-f2als-v7/current/matched.md#read-ring-stall-investigation)
eliminated the observed long gaps, but did not bound notification use for
arbitrary streams. It also reduced native busy-poll connection capacity.

The [experimental sender guards](bench/azure-mana-f2als-v7/current/matched.md#sender-guard-experiment)
charged every record until the sampled **byte head** passed it. Both
prevented long gaps in the test, but reduced 64-byte throughput by
25-57%, even at depth 32. Refreshing at half the window did not reliably
recover throughput. Neither the number of unread records nor the number
of local WRITEs in flight tells us how many receives the peer has reposted.

For example, suppose B advertises 43 slots. A sends 43 one-byte records;
B reposts all 43 receives but its application reads nothing. After a
refresh, A should have all 43 notification slots back, **43 bytes still
occupied**, and 43 spans in its byte ledger. Repeating this cycle must
eventually block on bytes, not overwrite the first unread byte.

This change removes one unnecessary dependency. It does **not** guarantee
that 43 slots cover a feedback round trip or that the extra publication
work is free. Test those questions separately.

## Setup and wire formats

Let `S` be the local send pipeline, `W_local` the notification window we
provide to the peer, and `W_peer` the window the peer provides to us.
The benchmark uses `S = 43` and `W_local = 128` (native) or `256`
(dedicated libfabric). Already-connected libfabric endpoints use 43.
The two directions may advertise different
windows. `W` excludes both the setup token and FIN. Require `3..=65535`
for the advertised `u16` window and preserve the existing minimum send
pipeline of three. Validate actual resources before advertising a window.

1. Prepost the token receive on each side before connect or accept.
   Native already does this. The [libfabric read-ring constructors](../libfabric-io/README.md#pipelined-read-ring-streams)
   do this for `LFR2` on the enabled endpoint and hand the posted receive
   to the async driver without reposting it.
   Allocate the payload and control regions, zero the control words and
   post `W_local + 1` notification receives behind the token. Send the
   token only after establishment, once the receives and grants it
   describes are ready.
2. Exchange one plain SEND per direction. Validate the entire peer token
   before admitting data or feedback READs. Use `W_peer` for accounting,
   never to allocate a local receive queue. Do not silently shrink a
   requested window, infer it from `S`, or substitute another protocol.
3. Require the new version on both ends. On a malformed or old token,
   fail setup and retire the endpoint using its normal error path. No
   fallback after publishing memory. Old peers must reject the new tag
   before attempting a READ of the expanded region.

The encodings keep both token lengths unchanged.

| Byte range | Native RDMA, 32 bytes | Libfabric, 58 bytes |
|---|---|---|
| `0..4` | Tag `08`, reserved zero byte, `W_local` as little-endian `u16` | ASCII `LFR2` |
| `4..8` | Start of existing payload descriptor | Native-endian `u16` value 1, then big-endian `u16` `W_local` |
| Remaining descriptors | Preserve `4..20` payload and `20..32` control, little-endian | Preserve `8..33` payload and `33..58` control, existing 25-byte descriptor encoding |

Native tag `06` and libfabric `LFR1` describe the old layout. Leave
native tag `05` unchanged and avoid experimental tag `07`. Native control
length is implied by the tag; libfabric's descriptor must explicitly say
12 bytes. Preserve native's matching-endian deployment requirement and
libfabric's byte-order check. Retain existing payload limits, access and
key checks. Check address arithmetic, alignment and disjoint ranges using
the **new** control length. Payload is remote-write-only; control is
remote-read-only.

### Control region

Three independently published, aligned, native-endian `u32` words:

| Bytes | Initial | Writer and meaning |
|---|---:|---|
| `0..4` | 0 | Receiver: first byte not released by the application, modulo ring capacity |
| `4..8` | 0 | Receiver: cumulative successful data/padding notification replacements, modulo 2^32 |
| `8..12` | 0 | Acceptor only: `u32::MAX` at the existing READY barrier |

Normal feedback is one **8-byte READ at offset 0** into a reusable
registered sample. READY is a separate **4-byte READ at offset 8** after
the FIN barrier. Never interpret a repost count of `u32::MAX` as READY.
Native credit-ring still uses an 8-byte region and READY at offset 4;
parameterize the shared shutdown helper by protocol rather than changing
the offset globally.

### Publication assumptions

Use aligned atomic release stores under the existing receive-state
serialization. Order successful receive posting before publishing a
replacement and payload consumption before publishing a new head. Do
not publish queue intent, a deferred post or a provider-buffered batch
that has not been submitted. No local non-atomic access to live words.

An 8-byte READ is **not** assumed to be an atomic snapshot. Require each
aligned 32-bit field within it to be coherent and untorn, with no
regression of that field across sequential completed samples. The peer
may update either word during the READ. A fresh head with an older repost
count and the reverse are both valid. Neither field grants the other
resource. Do not require the two deltas to match.

This extends the [existing DMA assumption](../rdma-io/docs/design/rdma-io-v3/ring-streams.md#head-publication-and-grant-release)
to subfields of a wider transfer. CPU atomic stores alone do not prove
RNIC visibility or ordering. Qualify posting visibility and per-word
reads on each supported provider; if unsupported, do not enable this
profile. A plausible torn value can pass range checks. Successful RXE
tests alone do not establish MANA correctness.

## Receiver

Process notifications in receive order on both backends:

1. Validate the completion kind, length, expected offset, byte capacity
   and wrap shape. A zero-length WRITE at a nonzero offset is padding,
   not EOF. Keep the existing backend-specific immediate formats.
2. Repost the completed notification slot. If posting would block, keep
   the event and buffer owned, retry through driver progress, and do not
   advance past this event. A hard or ambiguous failure must not return
   a slot. Preserve existing fault, drain and DMA ownership rules.
3. Commit the validated record to the receive state. For each successful
   replacement, increment `reposted_count` exactly once with wrapping
   arithmetic and publish it without waiting for an application read.
   Start with one store per replacement. A later batching experiment
   must publish every pending advance before sleeping or yielding.
4. Independently advance `consumed_head` only across a contiguous prefix
   of fully consumed or deliberately discarded, reposted records.
   A partial read returns no bytes to the writer until the record is
   complete. Skip padding only when preceding records have been released.
   Reposting must never discard unread payload.

Do not count initially posted slots, the setup token, FIN, flushed work
or a notification collected during teardown without replacement. Publish
from one serialized state transition so an older delayed publisher cannot
overwrite a newer count. A single application read can retire many spans
but does not increment `reposted_count` again.

## Sender

Per direction keep the existing byte ledger (`head`, `tail`, ordered
spans and byte occupancy), local outstanding work, and one feedback READ
slot. Add `W_peer`, `sent` and `seen_reposted`, initially zero for both
counters. Never cap the number of byte spans at `S` or `W_peer`: it can
exceed both. Bound metadata by usable ring bytes since every data or
padding span occupies at least one byte. Budget for that worst case.

```text
debt      = sent.wrapping_sub(seen_reposted)
available = W_peer - debt                    // require debt <= W_peer
required  = 1 + (padding_bytes != 0)          // nonempty application write
```

Before posting, require all of:

- Existing local SQ headroom for data, possible padding and a feedback
  READ, and available registered source storage.
- Enough peer ring space for data plus padding, preserving the one-byte
  gap and configured byte reserve.
- `required <= available`. Reserve both notifications before starting a
  wrap. Exact-end data needs only one. Empty application writes post nothing.

Serialize admission and posting against feedback application. Charge one
`sent` increment and one span for each accepted WRITE. On confirmed
rejection undo only the unposted reservation. If padding succeeded but
data did not, keep the padding charged and retry data at offset zero.
Do not return application bytes for padding. On uncertain submission stop
admission, retain DMA ownership and report the original fault. Local
completion, `flush`, a reply in the other direction and elapsed time
never return peer slots or bytes.

### Applying feedback

Keep at most one feedback READ outstanding per direction. Apply only a
successful, complete sample, serialized with the **current committed**
ledger, not a snapshot from when the READ was issued. Writes may overlap
the READ. Check both fields before mutating either:

```text
advance = sample.reposted_count.wrapping_sub(seen_reposted)
require advance <= debt
require sample.head < capacity
distance = (sample.head + capacity - head) % capacity  // widened arithmetic
require distance == 0 or exactly the sum of a prefix of posted spans

seen_reposted = sample.reposted_count
retire that byte prefix and set head = sample.head
```

The counter cannot advance by a full revolution between samples because
unobserved replacements are bounded by `W_peer`. For example, from
`seen_reposted = 0xffff_fffe` with three outstanding notifications, a
sample of `1` returns exactly three; `2` is invalid. The one-byte ring gap
prevents an unobserved full byte revolution. Reject impossible changes
as protocol errors, not as capacity or retry hints.

**Safety argument.** A conforming peer has processed at least as many
replacement posts as the sender has observed. Thus `debt` conservatively
bounds data/padding notifications still consuming or about to consume
receives. Limiting it to `W_peer` leaves one slot for FIN. Separately,
the byte ledger holds every span until the receiver publishes its release.
Even a sample returning all notification slots and no bytes cannot
authorize overwriting the ring.

### Progress and shutdown

For the first experiment request feedback on notification shortage, byte
pressure or the existing SQ guard. Retain the low-byte proactive refresh;
do not add a second timer or a per-record READ. Retry a rejected transient
READ through the driver, including after cancellation of the initiating
write. Wake a blocked writer on every completed sample, even unchanged,
so it can request another sample if necessary. Allow writes using cached
budgets while a READ is in flight. Never let data consume the reserved
local READ capacity.

Both senders also request a READ after an accepted write if
`available <= floor(W_peer / 4)` and none is outstanding.
Apply it to remaining **notification slots**, not the byte ledger
length. It changes only when to ask for feedback, never the admission
limit. The tested low-water marks were 32 of 128 slots for native and
64 of 256 for libfabric. The matching fractions do not establish a
general tuning rule.

Shutdown seals new writes, drains accepted local work and the outstanding
READ, then sends the existing ordered FIN without waiting for the last
byte or notification acknowledgement. After local FIN keep processing
the peer's open direction. Preserve EOF after buffered bytes, half-close,
the existing READY prerequisites, failure reporting and retirement
barriers. A sample or FIN is not proof that remote DMA has stopped.
Preserve deadlines: if both applications fill their byte rings without
reading, independent notification replenishment cannot guarantee progress.

## Integration and resource admission

| Layer | Change |
|---|---|
| [Native wire](../rdma-io/rdma-io/src/v3/stream/ring/wire.rs) and [stream](../rdma-io/rdma-io/src/v3/stream/read.rs) | Encode/decode the advertised window, use three registered words and an 8-byte sample. Keep `send_pipeline` local; `recv_pipeline` provides `W_local`. Pass the decoded `W_peer` to the sender. |
| [Native sender](../rdma-io/rdma-io/src/v3/stream/ring/read.rs), [byte ledger](../rdma-io/rdma-io/src/v3/stream/ring/ledger.rs) and [notification driver](../rdma-io/rdma-io/src/v3/stream/ring_io/receive.rs) | Separate notification debt from span count. Publish successful reposts independently of `ReceiveRing::credits()`, which counts released records. Select the correct READY word for each ring. |
| [Libfabric wire](../libfabric-io/libfabric-io/src/stream/read/wire.rs), [window](../libfabric-io/libfabric-io/src/stream/read/window.rs), [receiver](../libfabric-io/libfabric-io/src/stream/read/receive.rs) and [control memory](../libfabric-io/libfabric-io/src/rma.rs) | Update token, grant checks, sample slot and READY. Count successful slot reposts in the notification loop, not in `release()`. Keep the byte ledger for validating whole-prefix head advances. |
| [Libfabric endpoint](../libfabric-io/libfabric-io/src/endpoint.rs) and [completion state](../libfabric-io/libfabric-io/src/completion.rs) | For larger windows request sufficient CQ capacity before opening active and passive endpoints. Validate the stream's asynchronous depth against the actual endpoint. Do not raise unrelated transports' defaults. |
| [Controller](../bench/backends/verbs.py) and [archive](../bench/model.py) | Keep send pipeline, advertised receive window and application depth distinct. Record protocol version, both effective windows, queue reservations and binary hashes. Verify endpoint configuration against the plan. Preserve old archives without inventing new fields. |

Native needs `S + 1` send and `W_local + 2` receive entries per QP,
including token and FIN. Size shared CQs by direction across all QPs.
Check actual QP, CQ, MR, READ and locked-memory limits on **both** hosts.
For `S = 43` the native 1,024-entry busy CQ permits:

| Advertised window | Notification posts including FIN | RQ including token | Maximum connections from CQ alone |
|---:|---:|---:|---:|
| 43 | 44 | 45 | 22 |
| 64 | 65 | 66 | 15 |
| 128 | 129 | 130 | 7 |
| 256 | 257 | 258 | 3 |

The earlier **258-post** study included FIN but excluded the token; it
is not the **256-slot** configuration. Generic libfabric endpoints
retain the 128-depth cap. Dedicated read-ring endpoints require depth 258
per direction and a combined CQ of 516 entries. With local registration,
all 257 notification slots share a single MR. Count the notification
pool, eight-byte sample and 12-byte control region in admission. Reject unsupported
points before launch; never silently reduce the advertised value.

## Validation and rollout

1. **State machines first.** Test independent advances in both orders,
   unchanged and mixed-age samples, counter rollover, backward or excessive
   counts, mid-record heads, exact-end and padded wrap, rejected data after
   accepted padding, and cancellation with a READ outstanding. Model a
   stalled reader while reposts continue for more than one window, then
   exhaust bytes. Conversely, delay reposts while local WRITEs complete.
   Assert both budgets after every step.
2. **Protocol tests.** Cover both roles, asymmetric windows, malformed
   grants, old-version rejection and mixed old/new READY offsets. Withhold
   application reads while both drivers run: more than one window of tiny
   writes must progress while bytes remain. Withhold receiver progress
   instead: the sender must stop before using FIN's slot. Exercise full
   duplex, partial reads, abandoned readers, failure during refresh,
   shutdown with exhausted notifications and credit-ring compatibility.
   Run native RXE and libfabric verbs tests, including FD and busy polling.
3. **Stage 1: isolate the counter.** Hold `S = W_local = 43`, stock CQs,
   ring capacities and WRITE limits fixed. Compare against fresh original
   and head-only guard controls. Use the [matched echo grid](bench/azure-mana-f2als-v7/current/matched.md#sender-guard-experiment):
   two connections, two workers, 64 B at depths 32 and 256 and 64 KiB at
   depth four. Separate setup, warmup, measurement and drain. Record
   stalls per connection through drain, phase-specific RNRs and timeouts,
   READs per 1,000 WRITEs, unchanged samples and blocked time by resource.
4. **Stage 2: isolate the window.** Keep `S = 43`; repeat with 64, 128
   and 256 advertised slots where admitted. Keep CQ reservations constant
   across arms where possible and disclose changes. Check connection
   scaling separately. Rotate pair order, use fresh confirmations without
   hot-path instrumentation, and retain failed attempts. Include TLS gRPC
   and one-worker controls before proposing defaults.

**Acceptance target per transport and load:** no workload RNRs, requester
timeouts, reply gaps of 100 ms or more, data mismatches, connection
starvation, shutdown errors or resource leaks. Report setup counters
separately. Require at least 95% of the fresh original control's median
throughput at each matched load. Report CPU/op, tail latency, maximum
gaps and admitted connection counts alongside throughput. A hardware
exclusion is not a pass. If no configuration meets these targets, keep
the revision experimental rather than changing defaults or weakening
admission checks.
