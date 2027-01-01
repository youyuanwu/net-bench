# Benchmark results and methodology

For new measurements, see [Running benchmarks](../running.md).
The [historical reports](#historical-reports) below came from rust-rdma-io.
They document the software, hardware and sampling methods used at the time.
Their commands and defaults are not instructions for the standalone runner.

## Current results

- [gRPC over HTTP/3 on Azure MANA](azure-mana-f2als-v7/current/http3.md):
  January 1, 2027 same-zone PPG comparison of TCP, Quinn, MsQuic, s2n-quic,
  Quiche and adaptive DPDK Quinn. Includes matched loads, fixed-rate CPU,
  one- versus two-core results, confirmed peaks and failures.
- [Azure MANA on Standard_F2als_v7](azure-mana-f2als-v7/README.md):
  [December 2026 campaign](azure-mana-f2als-v7/current/README.md) covering
  [single-request latency](azure-mana-f2als-v7/current/latency.md),
  [matched throughput](azure-mana-f2als-v7/current/matched-throughput.md),
  [matched bandwidth](azure-mana-f2als-v7/current/matched-bandwidth.md) and
  [fixed-rate CPU efficiency](azure-mana-f2als-v7/current/efficiency.md) across 18 flavors,
  [peak echo throughput](azure-mana-f2als-v7/current/peak-throughput.md) with 17 confirmed flavors,
  [peak TLS gRPC throughput](azure-mana-f2als-v7/current/grpc-peak-throughput.md) with 18 confirmed flavors,
  [peak echo bandwidth](azure-mana-f2als-v7/current/peak-bandwidth.md) with 18 confirmed flavors,
  [peak TLS gRPC bandwidth](azure-mana-f2als-v7/current/grpc-peak-bandwidth.md) with 18 confirmed flavors,
  [investigations](azure-mana-f2als-v7/investigations/README.md) and
  [December 24-29 collection](azure-mana-f2als-v7/archive/2026-12-29/README.md).

## Archived Azure results

| Date (UTC) | Environment | Case | Coverage |
|---|---|---|---|
| 2026-12-29 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Depth 32 after credit-ring removal](azure-mana-f2als-v7/archive/2026-12-29/matched-depth32.md) | 108 completed echo and TLS gRPC trials across 18 flavors, including 12 DPDK trials after a client reboot |
| 2026-12-29 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [23-flavor matched scoreboard](azure-mana-f2als-v7/archive/2026-12-29/matched-flavors.md) | 276 fresh 64-byte echo and TLS gRPC trials at depths 4 and 32; throughput, p99, client CPU and RDMA counters |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Read-ring stall investigation](azure-mana-f2als-v7/archive/2026-12-29/matched.md#read-ring-stall-investigation) | Native RDMA and libfabric notification coverage, RNRs and per-connection reply gaps |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Matched echo and TLS gRPC](azure-mana-f2als-v7/archive/2026-12-29/matched.md) | Six transport families, 13 latency flavors and one vs two workers at 64 B and 64 KiB |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Peak gRPC payload bandwidth](azure-mana-f2als-v7/archive/2026-12-29/grpc-peak-bandwidth.md) | TLS, 64 KiB request name, seven flavors, 42 fresh confirmations |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Peak gRPC throughput](azure-mana-f2als-v7/archive/2026-12-29/grpc-peak-throughput.md) | TLS, 64 B request name, seven flavors, 42 fresh confirmations |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Fixed-rate gRPC client CPU efficiency](azure-mana-f2als-v7/archive/2026-12-29/grpc-efficiency.md) | TLS, six flavors at 5k, 10k, 20k and 30k RPC/s, 72 matched samples |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Unary gRPC latency](azure-mana-f2als-v7/archive/2026-12-29/grpc-latency.md) | TLS, 64 B request name, one outstanding RPC, nine flavors, three repeats each |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Peak echo bandwidth](azure-mana-f2als-v7/archive/2026-12-29/peak-bandwidth.md) | 64 KiB, seven flavors, 48 fresh confirmations; payload Gbit/s per direction |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Client CPU efficiency](azure-mana-f2als-v7/archive/2026-12-29/efficiency.md) | 64 B, six flavors at 10k, 50k and 100k req/s, 54 matched samples |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Peak echo throughput](azure-mana-f2als-v7/archive/2026-12-29/peak-throughput.md) | 64 B, seven flavors at independently selected loads, 48 fresh confirmations; XDP excluded |
| 2026-12-25 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Echo latency](azure-mana-f2als-v7/archive/2026-12-29/latency.md) | 64 B, one outstanding request, six paths, three repeats each |
| 2026-12-24 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Busy-poll echo latency](azure-mana-f2als-v7/archive/2026-12-29/latency-busy.md) | 64 B, one outstanding request, five paths, three repeats each |

## Azure investigations

| Date (UTC) | Environment | Case | Coverage |
|---|---|---|---|
| 2026-12-28 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Interrupted 23-flavor rerun](azure-mana-f2als-v7/investigations/matched-echo.md#partial-rerun) | 11 depth-4 echo samples; DPDK client VMBus ring allocation failed before traffic on attempt 12 |
| 2026-12-28 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Matched 64-byte echo](azure-mana-f2als-v7/investigations/matched-echo.md#completed-five-flavor-study) | 30 trials at depths 4 and 32 across TCP and native/libfabric SEND/RECV and read-ring |
| 2026-12-28 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [SEND/RECV readiness and pipeline sizing](azure-mana-f2als-v7/investigations/send-recv.md) | 16 libfabric sizing pairs across echo and TLS gRPC, plus a separate native echo check |
| 2026-12-28 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Native depth-32 balanced repeat](azure-mana-f2als-v7/investigations/read-ring-scaling.md#native-depth-32-balanced-repeat) | Eight timing and eight feedback diagnostic pairs; earlier loss did not reproduce |
| 2026-12-28 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Integrated read-ring comparison](azure-mana-f2als-v7/investigations/read-ring-scaling.md#integrated-read-ring-comparison) | 36 pairs; native 64 B echo at depth 32 missed the throughput target |
| 2026-12-28 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Libfabric token preposting](azure-mana-f2als-v7/investigations/read-ring-scaling.md#libfabric-token-preposting) | Late vs server-only vs both endpoints; eight completed runs and one stopped baseline attempt |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [RDMA-CM source-port reuse](azure-mana-f2als-v7/investigations/setup-retries.md) | Native setup WC 12 / `0x1c6`, diagnostic counters and fresh vs reused ports |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Read-ring connection scaling and TLS gRPC](azure-mana-f2als-v7/investigations/read-ring-scaling.md) | Partial study: 46 matched pairs, two native setup failures and libfabric FD tail latency |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Early read-ring feedback](azure-mana-f2als-v7/investigations/reposts.md#early-feedback-experiment) | Remaining-slot thresholds and fresh three-way echo comparisons |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Independent read-ring repost counters](azure-mana-f2als-v7/investigations/reposts.md) | Four notification windows, original and head-only controls, fresh native and libfabric confirmations |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Native rrsocket vs librdmacm rsocket](azure-mana-f2als-v7/investigations/rrsocket.md) | Matched echo and TLS gRPC latency, throughput, client CPU, FIFO send storage and shutdown qualification |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [rrsocket busy polling](azure-mana-f2als-v7/investigations/ring-posting.md#rrsocket-busy-polling) | Control wakeups and bounded empty CQ sweeps against the FIFO baseline |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Two-region credit ring](azure-mana-f2als-v7/investigations/ring-posting.md#two-region-credit-ring) | Tag 5 baseline, experimental tag 7 windows and matched rsocket echoes |
| 2026-12-27 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Send depth and receive coverage](azure-mana-f2als-v7/investigations/ring-posting.md#send-depth-and-receive-coverage) | Small echo pipeline stalls, RNRs, CPU and per-connection progress versus rsocket |
| 2026-12-26 | [Azure MANA, Standard_F2als_v7](azure-mana-f2als-v7/archive/2026-12-29/README.md) | [Rsocket and native RDMA read rings](azure-mana-f2als-v7/investigations/ring-posting.md) | Matched echo and TLS gRPC, deep pipelines, the 14 Gbit/s slowdown, adaptive flow control and [open questions](azure-mana-f2als-v7/investigations/ring-posting.md#open-questions) |

## Reading a comparison

- **Echo** measures a complete request and reply without TLS or application
  framing. **gRPC** adds TLS and HTTP/2 multiplexing. **HTTP/1.1** uses TLS
  and one outstanding request per connection. Compare the same workload,
  payload, worker count, connections and per-connection depth.
- **Throughput** counts completed requests per measured second. **p99**
  is the 99th percentile of client latency in microseconds. In paced runs,
  latency starts at the scheduled issue time. Check achieved throughput
  before interpreting a target rate.
- **CPU us/op** is client CPU seconds divided by measured requests times
  one million. Average client cores are CPU seconds divided by elapsed
  measurement seconds. Neither includes server CPU. Peak RSS is a process
  high-water mark, not average memory usage.
- **Peak vs matched TCP:** [peak discovery](../usage.md#peak-discovery)
  ranks each flavor at its own best confirmed load. Use a matched sweep to
  compare against TCP at the same load. Historical two-stage reports used
  TCP at the winning flavor's load, whereas the December 22 regular scoreboard
  used each side's own best confirmed load.

Use [FD comparisons](../transports.md#polling-modes) to isolate
completion mode and [fixed rates](../usage.md#fixed-rates-and-loaded-latency)
to compare cost at a common achieved rate. For a regression check, compare
[two compatible net-bench archives](../usage.md#compare-a-collection-with-a-baseline).
Published Markdown tables are not raw archives and cannot be passed to
`just bench report` or `--resume`.

## Historical reports

### Azure MANA, single core per host

| Collection | Results | Interpretation |
|---|---|---|
| 2026-12-22 regular | [Scoreboard](archive/rdma-io/azure-mana-rocev2-small/2026-12-22-regular/scoreboard.md) · [Confirmed loads](archive/rdma-io/azure-mana-rocev2-small/2026-12-22-regular/details.md) · [Method](archive/rdma-io/azure-mana-rocev2-small/2026-12-22-regular/README.md) | 594 samples; SharedFd, busy-poll echo and TCP; rsocket excluded. |
| 2026-12-21 to 22 exhaustive | [Scoreboard](archive/rdma-io/azure-mana-rocev2-small/2026-12-22-full/scoreboard.md) · [Workloads and exclusions](archive/rdma-io/azure-mana-rocev2-small/2026-12-22-full/README.md) | 1,860 accepted samples; dedicated FD, SharedFd and TCP. |
| 2026-12-21 OS migration | [Ubuntu 24.04 vs 26.04](archive/rdma-io/azure-mana-rocev2-small/2026-12-21/ubuntu-26-04.md) | Matched loads, selected peaks and locked-memory requirements. |
| 2026-12-19 stream experiments | [Stream APIs and completion queues](archive/rdma-io/azure-mana-rocev2-small/2026-12-19/stream-apis.md) | Matched v1 and v3 measurements, including dedicated vs shared FD. |

### Local RXE and retired transports

- [Local RXE stream studies](archive/rdma-io/local-rxe-streams.md):
  CPU profiles, retries, completion modes and rsocket experiments.
- [Single-core MANA](archive/rdma-io/v1/azure-mana-rocev2-small/README.md)
  and [64-vCPU MANA](archive/rdma-io/v1/azure-mana-rocev2/README.md):
  v1 scoreboards, scenario tables and [collection protocol](archive/rdma-io/v1/collection.md).
- [July 2026 fixed-grid results](archive/rdma-io/v1/fixed-grid/README.md):
  throughput, loaded latency and matched CPU. **Bench v3 was the grid name**;
  these measurements used the v1 transport API. Its raw echo counted
  messages, not complete byte-stream replies. Do not pool the samples.

### Source and scope

The [archived benchmark guide](archive/rdma-io/README.md) and
[fixed-grid documentation](archive/rdma-io/fixed-grid/README.md) accompany
the tables. The snapshot comes from
[rust-rdma-io at a90e8df](https://github.com/youyuanwu/rust-rdma-io/tree/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/docs)
under the [same MIT license](../../LICENSE). The snapshot revision identifies
the documentation, **not** the binaries measured in each study. See each
report for its build revision. Links to code and design notes point to
upstream revisions. The former `current/` collection is dated
`2026-12-22-regular/` here. References to "current" within the archive
refer to the original publication.

## Publishing a standalone collection

1. Keep `plan.json`, `environment.json`, samples, logs and failures together
   in the ignored [collection archive](../usage.md#results). Regenerate
   the report from the raw data before preparing a table.
2. Publish curated Markdown under `docs/bench/<environment>/current/`.
   When replacing it, move the previous collection to a dated
   `<environment>/archive/YYYY-MM-DD/` directory using the last collection
   date. Keep the measured configuration, software revisions and hashes
   with the results. Update this index and any links to moved reports.
   Keep reusable host guidance in `<environment>/README.md` and protocol
   experiments or failure analyses in `<environment>/investigations/`.
   Keep the imported rust-rdma-io studies separate.
3. Record the UTC date, host sizes and CPU allocation, OS and kernel,
   RDMA device, provider versions and any private backport. Include the
   controller and both endpoint revisions, deployment hashes, command
   without private inventory details, timing, queue settings and repeats.
4. State the selection rule and TCP denominator. Include exclusions,
   failed attempts, warnings, missed rates and any recovery actions.
   A skipped load is not zero throughput. If the fastest point is at the
   grid boundary, describe it as the best tested load, not a hardware limit.
