# Matched echo and TLS gRPC on Azure MANA

2026-12-27 UTC | [Environment](README.md#test-environment) | [Latency](#latency) | [Worker scaling](#worker-scaling) | [Validation](#validation) | [Reproduction](#reproduction)

**At two connections, DPDK led 64-byte echo and kernel TCP led 64 KiB
echo with both worker counts.** For unary TLS gRPC, librdmacm `rsocket`
had the highest median at both sizes with one worker, and native Rust
`rrsocket` with two. The three-run ranges overlapped: at 64 B with two
workers, `rrsocket` delivered 86,002-108,351 RPC/s and `rsocket`
87,427-105,952. The median ordering is not a reliable separation.

These are **matched loads, not peaks**. Two connections fit the default
`rrsocket-busy` completion queue (388 receive entries per connection,
1,024 total). Other transports can use many more connections. In particular,
do not compare these rates directly to the [independent peak searches](README.md).
This study used the final native gRPC drain and deadline fixes, unlike the
[earlier matched timings](../../investigations/rrsocket.md).

## Latency

One worker per endpoint, one connection and one outstanding 64-byte request.
The lowest median p99 was 280 us for `rdma-read-busy` echo and 295 us for
`rsocket-busy` gRPC. Busy polling spent about a full client core even at
this load. For example, `dpdk-adaptive` reduced gRPC client CPU from
383.63 to 20.41 us/RPC while p99 rose from 394 to 425 us.

| Flavor | Echo p50 / p99 (us) | CPU us/echo | gRPC p50 / p99 (us) | CPU us/RPC |
|---|---:|---:|---:|---:|
| `tcp` | 278 / 341 | 9.91 | 335 / 361 | 23.64 |
| `rdma-read` | 354 / 375 | 11.95 | 326 / 345 | 25.89 |
| `rdma-read-fd` | 338 / 358 | 11.39 | 343 / 359 | 26.40 |
| `rdma-read-busy` | 275 / 280 | 277.52 | 327 / 334 | 327.53 |
| `fabric-read` | 354 / 376 | 10.15 | 325 / 342 | 27.21 |
| `fabric-read-busy` | 311 / 316 | 312.24 | 311 / 318 | 312.37 |
| `rrsocket` | 321 / 342 | 11.63 | 380 / 399 | 25.43 |
| `rrsocket-fd` | 357 / 378 | 13.11 | 360 / 384 | 25.09 |
| `rrsocket-busy` | 308 / 313 | 310.82 | 362 / 369 | 363.42 |
| `rsocket` | 404 / 435 | 39.44 | 364 / 378 | 61.27 |
| `rsocket-busy` | 344 / 348 | 343.99 | 288 / 295 | 289.27 |
| `dpdk` | 368 / 377 | 369.05 | 382 / 394 | 383.63 |
| `dpdk-adaptive` | 391 / 403 | 11.78 | 407 / 425 | 20.41 |

## Worker scaling

Both endpoints changed from one to two workers. The connection count stayed
at two **total**, not two per worker. The five non-TCP implementations used
busy polling. Change is relative to the same flavor with one worker, before
rounding. Paired p99 and client CPU columns show **one / two workers**.
CPU is measured at each run's achieved throughput, not at a fixed offered rate.

TCP nearly doubled 64-byte echo throughput with little change in CPU per
echo. None of the busy-poll paths gained more than 13% on any of these
loads, and all used more client CPU per operation with two workers.

### 64-byte requests

Depth per connection: 256 echoes or 16 concurrent RPCs. Rates are complete
echoes or RPCs per second.

| Workload | Flavor | 1 worker | 2 workers | Change | p99 us | CPU us/op |
|---|---|---:|---:|---:|---:|---:|
| Echo | `tcp` | 132,909 | 264,145 | +98.7% | 3,331 / 2,351 | 7.50 / 7.52 |
| Echo | `rdma-read-busy` | 255,629 | 198,826 | -22.2% | 424 / 448 | 3.90 / 9.32 |
| Echo | `fabric-read-busy` | 264,153 | 236,675 | -10.4% | 704 / 1,888 | 3.77 / 8.45 |
| Echo | `rrsocket-busy` | 1,235,829 | 1,265,406 | +2.4% | 494 / 441 | 0.81 / 1.53 |
| Echo | `rsocket-busy` | 1,234,320 | 1,209,163 | -2.0% | 474 / 511 | 0.81 / 1.08 |
| Echo | `dpdk` | 1,435,976 | 1,556,187 | +8.4% | 397 / 361 | 0.70 / 1.28 |
| gRPC | `tcp` | 54,417 | 68,850 | +26.5% | 789 / 680 | 18.01 / 20.59 |
| gRPC | `rdma-read-busy` | 85,663 | 76,641 | -10.5% | 590 / 586 | 11.67 / 24.99 |
| gRPC | `fabric-read-busy` | 79,834 | 88,282 | +10.6% | 686 / 640 | 12.48 / 22.58 |
| gRPC | `rrsocket-busy` | 87,559 | 98,030 | +12.0% | 448 / 430 | 11.46 / 19.72 |
| gRPC | `rsocket-busy` | 90,799 | 89,280 | -1.7% | 461 / 444 | 11.01 / 18.97 |
| gRPC | `dpdk` | 64,043 | 70,155 | +9.5% | 652 / 489 | 15.61 / 28.41 |

**The read-ring p99s hide long stalls.** In two of three two-worker echo
runs for each read ring, maximum latency exceeded 650 ms. The largest
recorded values were 657,919 us for native RDMA and 946,175 us for
libfabric. A [separate receive-depth experiment](#read-ring-stall-investigation)
reproduced long gaps and showed why even the measured maximum can miss them.

### 64 KiB requests

Depth four per connection. Payload Gbit/s counts the request once per
completed operation (`operations/s * 65536 * 8 / 1e9`). This excludes the
reply, framing and TLS overhead. The gRPC payload is the Greeter request name.

| Workload | Flavor | 1 worker Gbit/s | 2 workers Gbit/s | Change | p99 us | CPU us/op |
|---|---|---:|---:|---:|---:|---:|
| Echo | `tcp` | 6.504 | 6.158 | -5.3% | 922 / 885 | 47.47 / 52.70 |
| Echo | `rdma-read-busy` | 3.337 | 2.865 | -14.1% | 1,199 / 1,374 | 157.13 / 352.59 |
| Echo | `fabric-read-busy` | 2.006 | 2.048 | +2.1% | 1,283 / 1,263 | 261.32 / 511.99 |
| Echo | `rrsocket-busy` | 5.331 | 4.855 | -8.9% | 479 / 503 | 98.34 / 201.60 |
| Echo | `rsocket-busy` | 5.333 | 5.045 | -5.4% | 452 / 497 | 97.98 / 160.04 |
| Echo | `dpdk` | 2.841 | 3.183 | +12.1% | 840 / 765 | 184.57 / 328.88 |
| gRPC | `tcp` | 2.578 | 3.182 | +23.4% | 2,851 / 2,081 | 163.01 / 189.50 |
| gRPC | `rdma-read-busy` | 3.203 | 2.990 | -6.6% | 2,381 / 2,469 | 163.68 / 330.80 |
| gRPC | `fabric-read-busy` | 1.948 | 2.162 | +11.0% | 3,553 / 3,169 | 268.23 / 483.35 |
| gRPC | `rrsocket-busy` | 4.187 | 4.360 | +4.1% | 1,368 / 1,368 | 125.22 / 222.86 |
| gRPC | `rsocket-busy` | 4.596 | 4.172 | -9.2% | 1,202 / 1,490 | 114.47 / 185.56 |
| gRPC | `dpdk` | 1.251 | 1.302 | +4.1% | 3,669 / 3,703 | 419.23 / 802.47 |

## Validation

All 74 planned loads passed admission. The 78 latency and 144 scaling
samples completed 85,113,497 echoes and 9,577,340 RPCs with zero client
request errors. Every server reported ready and successful shutdown. This
does not prove TLS `close_notify` or error-free transport teardown.
Offline replay regenerated all seven reports and CSVs byte for byte.

- The TCP servers logged 23 peer resets across the 12 two-connection echo
  runs. The clients reported successful measurements. No latency run
  logged a reset.
- Collection paused twice for port counter checks: the first `fabric-read`
  latency echo and the first one-worker `fabric-read-busy` depth-256 echo.
  Both had clean endpoint exits. The original logs and JSON were retained
  and revalidated, not replaced or counted twice. A controller startup
  interruption before the first trial produced no measurement.
- Requester timeouts rose by one on the server and 14 on the client, all
  during `fabric-read-busy` depth-256 echo intervals. Requester/responder
  receiver-not-ready counters rose by 25/65 on the server and 51/26 on the
  client. These counters are port-wide; they do not identify an individual
  request or establish the cause of a stall.
- No new retry exhaustion, fatal errors, kernel warnings or residual RDMA
  resources were observed. Kernel taint stayed at 0 on the server and 512
  on the client. Both secondary NICs returned to Linux after each of 36
  DPDK trials. Staging was removed and installed hashes were unchanged.

## Reproduction

The [UK South VM pair](README.md#test-environment) ran Ubuntu 26.04.1 LTS,
kernel `7.0.0-1024-azure`, two physical cores per `Standard_F2als_v7` and
128 free 2 MiB hugepages at rest. TCP and DPDK 25.11.3 used the secondary
network; all RDMA paths used `roceP30832p0s0/1` and the private MANA
CQ rearm backport on `61.0-2ubuntu3`. Only `rsocket` used private librdmacm.
See [measured software](README.md#measured-software) for library hashes.

Both read rings used 4 KiB messages and depth 43, with 128 KiB native and
64 KiB libfabric receive rings. Native `rrsocket` used 128 KiB per
direction, send depth 384 and 384 advertised receive credits. DPDK used
one queue per worker; adaptive polling used eight idle turns.
[AF_XDP was excluded](README.md#af_xdp-kernel-warning).

Each cell is a median of three consecutive runs, including medians of
per-run percentiles rather than pooled histograms. The controller ran
latency first, followed by all one-worker loads, then all two-worker loads.
Runs were not randomized, so time variation can affect comparisons.
The commands reproduce the grids on prepared hosts with matching binaries.
The temporary runner used `warn` logging, checked host health after each
sample and selected staged paths only for the unprivileged RDMA/TCP pair.
Add `--dry-run` for offline preview.

```sh
lat=tcp,rdma-read,rdma-read-fd,rdma-read-busy,fabric-read,fabric-read-busy,rrsocket,rrsocket-fd,rrsocket-busy,rsocket,rsocket-busy,dpdk,dpdk-adaptive
scale=tcp,rdma-read-busy,fabric-read-busy,rrsocket-busy,rsocket-busy,dpdk
just bench sweep --flavor "$lat" --threads 1 --workload echo,grpc --payload 64 \
    --connections 1 --in-flight 1 --warmup 1 --duration 3 --repeats 3
for t in 1 2; do
    just bench sweep --flavor "$scale" --threads "$t" --workload echo --payload 64 \
        --connections 2 --in-flight 256 --warmup 1 --duration 3 --repeats 3
    just bench sweep --flavor "$scale" --threads "$t" --workload grpc --payload 64 \
        --connections 2 --in-flight 16 --warmup 1 --duration 3 --repeats 3
    just bench sweep --flavor "$scale" --threads "$t" --workload echo,grpc --payload 65536 \
        --connections 2 --in-flight 4 --warmup 1 --duration 3 --repeats 3
done
```

<details>
<summary>Source revisions and SHA-256 digests</summary>

Controller and staged endpoints: net-bench `d1c352e`, rdma-io `d18d659`.
Installed libfabric and DPDK endpoints matched the [previous gRPC deployment](README.md#measured-software):
server sources `65504e8`, paced clients from the `ce2475b` study,
libfabric-io `7f0f79c`, dpdk-net `6c8cfe0`. The installed privileged
supervisor matched `402de21`; its DPDK handoff matched the current tree.

```text
7d1108db4a3fa76f7d353be0a0ed5dcf9c79b4513cedcb1ea41c639040a5532a  rdma-bench-server
f150d1d9bc652760e2f0870d35f3464c6003a16442c13b4fa1afdc0ee6a6e6fc  rdma-bench-client
fbb7fe0b151b3a89225877138bb57f505f30937c6c4bd358941c9d8ac0a7e76b  libfabric-bench-server
c1ec382e9f3286b2ebfaf6f0bb27e02bed58c72b108b7032217198f3f6ccb434  libfabric-bench-client
9aa7983ca64c6eb6a67356cfcf654142b4ec1dfbe256c7be6c543561d8299584  dpdk-bench-server
85685515098961f40ab5b909daaa70a789e360a685f4c52f9a7341f5ad4a706a  dpdk-bench-client
```

</details>

## Read-ring stall investigation

**Increasing posted notification receives from 44 to 258 eliminated the
observed long reply gaps in both implementations at this load.** This is a
separate experiment, not a change to the scoreboard or transport defaults.

### Why the send pipeline does not protect the receiver

Each WRITE with immediate data consumes a posted receive on the peer.
The [native sender](../../../../../rdma-io/rdma-io/src/v3/stream/ring/read.rs)
and [libfabric sender](../../../../../libfabric-io/libfabric-io/src/stream/read/sender.rs)
limit locally outstanding operations and check available **bytes** using
a remote head READ. Neither limits the count of records sent since the last
known peer head to the peer's posted receive count.

For example, a batch of 41 aligned 64-byte WRITEs fits the 43-entry
pipeline with its posting guard. If those WRITEs complete locally before
the peer replenishes its 44 receives, only three receives remain. A fourth
new WRITE can hit receiver-not-ready (RNR) even though the 45 records use
just 2,880 bytes. An unchanged head sample does not prevent that WRITE.
Local completion does not imply remote software has processed the
notification. The [earlier pipeline study](../../investigations/ring-posting.md#send-depth-and-receive-coverage)
found the same distinction between send depth and receive coverage.

### Paired test

On the same hosts on 2026-12-27, each transport ran eight pairs in balanced
order at 64 B, two connections, depth 256, two workers per endpoint, busy
polling, one second warmup and three measured seconds. Both endpoints
changed together. The send pipeline stayed at 43. The experiment counted
gaps of at least 100 ms between completed echoes on each connection,
including time from task start to the first reply, through warmup and drain.
Two simultaneous gaps on different connections count twice. The maximum
latency column uses only the normal measurement window.

| Transport | Posted | Runs with gaps | Gaps | Gap range (ms) | Runs with measured latency >=100 ms | Largest measured latency (us) | Median echoes/s |
|---|---:|---:|---:|---:|---:|---:|---:|
| Native | 44 | 4/8 | 8 | 656-657 | 2/8 | 657,919 | 232,726 |
| Native | 258 | 0/8 | 0 | - | 0/8 | 1,367 | 265,218 |
| Libfabric | 44 | 8/8 | 18 | 626-1,019 | 1/8 | 843,775 | 249,388 |
| Libfabric | 258 | 0/8 | 0 | - | 0/8 | 5,179 | 253,243 |

The [echo client](../../../../../crates/bench-common/src/echo.rs) records
an unpaced request only if its first byte was accepted after warmup and
its reply completed before cutoff. Sixteen of 18 libfabric gaps began
in the first 100 ms. Two native gaps ended after cutoff. Even when a
stall was inside the measurement window, it affected too few requests
to show up at p99: only 160 native and 40 libfabric measured echoes took
at least 100 ms across all 32 runs.

The client sampled port counters after connection setup, including the
libfabric one-byte preflight echo and a 75 ms settling delay, before
starting warmup. Deltas below run from that sample through teardown.
They are port-wide, not per-connection counts.

| Transport | Posted | Client requester / responder RNR | Client requester timeouts |
|---|---:|---:|---:|
| Native | 44 | 8 / 0 | 0 |
| Native | 258 | 0 / 0 | 0 |
| Libfabric | 44 | 66 / 33 | 18 |
| Libfabric | 258 | 0 / 0 | 0 |

Seven additional client requester RNRs occurred before the libfabric
44-receive workload. No server RNRs or timeouts were observed in either
258-receive arm. The intervention strongly implicates insufficient
notification coverage; it does not identify a particular firmware timer
or show that every RNR causes a long stall. All 32 runs completed, with
24,207,836 measured echoes, zero reported errors and clean server shutdowns.
No new hard errors, kernel warnings, residual resources or installation
changes were observed.

### Resource cost and reproduction

The 258 posts cover 256 one-WRITE requests, a possible wrap padding
notification and FIN. The setup token uses a separate receive. This
bound is specific to this echo load, not arbitrary byte streams.
At 259 receive entries per QP, the native 1,024-entry busy CQ would
admit only three connections instead of 22. Libfabric normally caps
asynchronous depth at 128. **Do not raise both defaults to 258 based
on this test.** The [sender guard experiment](#sender-guard-experiment)
below instead bounded outstanding records without increasing queue sizes.

The experiment used isolated builds of the revisions above. For native
set `ReadRingConfig.recv_pipeline` to posted minus one, keeping the same
busy CQ. For libfabric both arms used a 259-entry asynchronous depth
and 518-entry combined CQ per endpoint, with only the number of one-byte
notification slots preposted in `Ring::exchange` varying. Both ports
advertised 384 transmit and receive entries. This keeps CQ capacity
constant within the libfabric A/B, not identical to the stock scoreboard.
Use the two-worker 64-byte echo command above with `rdma-read-busy` and
`fabric-read-busy` only, one run per arm per pair. The stock CLI alone
does not change notification provisioning.

<details>
<summary>Temporary instrumented endpoint SHA-256 digests</summary>

```text
66d51b7d654b78182ad1f70dd57d730afebb566079aa4e4e18aaada4a1b7c00f  stall-rdma-server
5fdffa9f44e95ce9830c8a49c3a49bbcbfd9b444f385c820ac17708c2074096f  stall-rdma-client
b9bb7f4e269deef1605982ef2b81d380d152317c8cbda4eaf54252bd8d41bd97  stall-libfabric-server
3ecc5770970082d291269b3868ae80cc9e09b5972d4dd886ca0293cb3f42c96f  stall-libfabric-client
```

</details>

## Sender guard experiment

**Both guards eliminated the observed long reply gaps but reduced
64-byte throughput in every matched comparison.** These were experimental
builds, not the endpoints used in the scoreboard.

Both senders limited the record ledger to 43 data or padding WRITEs beyond
the last sampled peer head, leaving the 44th receive for FIN. Wrap needed
two slots. Neither local completion nor an unchanged head restored slots.
The first guard requested a head READ on notification pressure. The second
also requested one after a WRITE with at least 22 records outstanding.
Both retained the existing byte and local queue checks, low-byte refresh,
and limit of one head READ in flight.

Each experiment ran 16 fresh pairs with the same unguarded control binaries,
alternating which arm ran first. The two sides used stock queue sizes,
including the stock libfabric CQ. The workload, timing and progress probes
matched the [paired test](#paired-test) above, with additional 64 B/depth 32
and 64 KiB/depth four controls. The two campaigns were separate, not
interleaved with each other or the 258-receive experiment.

Rates below are median echoes/s at 64 B and one-direction payload Gbit/s
at 64 KiB. Each cell shows **control / guarded**. Changes use unrounded
medians relative to that campaign's own controls.

| Transport | Bytes / depth | Pairs per campaign | On pressure | Change | Half-window refresh | Change |
|---|---:|---:|---:|---:|---:|---:|
| Native | 64 / 256 | 4 | 240,338.5 / 179,533.8 | -25.3% | 197,063.0 / 130,702.2 | -33.7% |
| Libfabric | 64 / 256 | 4 | 248,039.7 / 136,703.0 | -44.9% | 249,021.7 / 150,773.0 | -39.5% |
| Native | 64 / 32 | 2 | 186,166.8 / 124,925.7 | -32.9% | 197,779.2 / 145,360.7 | -26.5% |
| Libfabric | 64 / 32 | 2 | 188,842.0 / 81,865.5 | -56.6% | 209,102.3 / 139,694.5 | -33.2% |
| Native | 65,536 / 4 | 2 | 3.191 / 3.437 | +7.7% | 3.807 / 3.288 | -13.6% |
| Libfabric | 65,536 / 4 | 2 | 2.017 / 2.051 | +1.7% | 1.934 / 1.823 | -5.8% |

At depth 256, 13 of 16 unguarded runs had at least one reply gap of
100 ms or more, versus zero of 16 guarded runs. Neither arm showed a
long gap at the other loads. No guarded client recorded a workload RNR
or requester timeout after the pre-traffic snapshot. Seven client
requester RNRs occurred during guarded libfabric setup. All 16 client
requester timeouts occurred in unguarded depth-256 libfabric intervals.

The ledger counts records **since the last observed head**, not currently
unanswered echoes. Even at depth 32, a reply does not update the cached
head. A sender can therefore exhaust 43 slots while earlier records have
already been consumed. Earlier refresh reduced the relative throughput
loss at depth 32 but was not consistently better across loads. No
per-READ timing was collected to isolate the cost.

All 64 trials completed 26,426,139 measured echoes with zero reported
request errors and clean server shutdowns. Both hosts retained their boot
IDs, kernel taint, installed hashes and idle resource counts. No new kernel
warnings, retry exhaustion or fatal errors were observed. Temporary
binaries were removed.

<details>
<summary>Experimental builds and SHA-256 digests</summary>

The same source revisions and client progress probes as the paired test
were used. The controller ran two connections, two workers, busy polling,
one second of warmup and three measured seconds, using the echo commands
above with depths 256, 32 and 4 as listed. Both endpoints in each arm
used the same guard policy. No CLI flag selects these experimental builds.

```text
9361b46c82b94b6082ea9fd9f27863f7b927e22698623ff3bb7506031982455b  control native server
58e78b0e50fbed3c61252052c72028b38f44bc2dce8ca5ecd798b06f8b1d5f3e  control native client
ecc7f62caee14e773e4b8d15d2604ba7456b0de73f66b8375fb7a3b92cc274aa  control libfabric server
ac97f0f13760b729baad419442a4f38c85a313eb462adc68ed6af0a8129df1db  control libfabric client
61c651354f1e35b06f4c46d6d15467365e45f914c5a94863200f3762bd782584  pressure native server
54d2c0f852e9b6ebdf79313ff2e8597b8f1cd3d53bcf74c7b0bcbd1a76df8831  pressure native client
890d8c5641abfe309e8cdddfd99ce96082b9425e8af8a1c354b0735476091548  pressure libfabric server
7b2a2cb59b169c34ca0431e616e91683b09c8bca7705b136f4df12f47149502e  pressure libfabric client
9099a75f368ae3a8c98c29e23f0b9521f424c1b86709221784743a224a3c3a54  half-window native server
d5025b2f4106e3d87ef023577385aecefa25441d5ed460d931822f3441a97e02  half-window native client
4c6c6f94b9f899bf8992ed26f9c9a335099052465160053b1d52fba8915746f6  half-window libfabric server
628b803a6e89a4c0d47f1344d448ecd794772af75f07e874306282a8287f187d  half-window libfabric client
```

</details>
