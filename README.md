# net-bench

Compare network transports under the same load. Pick a **flavor** rather than
combining backend, provider, polling and threading flags. The collector owns
planning, execution and reports. The [Rust workspace](Cargo.toml) owns all
four endpoint pairs.

The [23-flavor Azure scoreboard](docs/bench/azure-mana-f2als-v7/current/matched-flavors.md)
compares 64-byte echo and TLS gRPC at depths 4 and 32, including reference
and Rust rsockets, kernel TCP, native RDMA, libfabric and DPDK.
See the [earlier scaling study](docs/bench/azure-mana-f2als-v7/current/matched.md)
for one vs two workers and larger payloads.
See [benchmark results and methodology](docs/bench/README.md) for the
historical Azure MANA and local RXE studies, how to read their tables,
and what to record when publishing a new collection.

## Quick start

Use Linux, Python 3.10+, Git and `just`. For local runs or deployment, install
Rust and the build dependencies listed in [rdma-io](rdma-io/README.md) and
[libfabric-io](libfabric-io/README.md). Local runs use `taskset`, `openssl`
for TLS, and `rdma` and `ip` from iproute2 plus `ibv_devinfo` (`ibverbs-utils`) for RXE.
Libfabric runs also need `fi_info` (`libfabric-bin`). The Python CLI needs only
the standard library for previews, local execution and reports. All endpoint
builds need `protoc` and the OpenSSL development headers (`protobuf-compiler`
and `libssl-dev` on Ubuntu).

```sh
just init                         # git submodule update --init --recursive
just bench collect --dry-run      # offline: no builds, inventory or device probes
just bench collect --local --profile smoke --device rxe0
just bench collect --local --profile smoke --flavor tcp
just bench report build/bench/<collection>
```

Without `just`, use `python3 bench/cli.py` in place of `just bench`.
`just build` builds the RDMA and libfabric pairs under `build/target/release`
from the root [Cargo.lock](Cargo.lock). `just build-dpdk` and `just build-xdp`
build the DPDK and AF_XDP pairs respectively.
Local collection builds only the required pairs, except `ab`, which uses
prebuilt binaries.
`just test` runs the offline tests, including SSH supervisor process tests.

### Rust endpoints

Local builds with rustup and CI use the Rust version pinned in
[rust-toolchain.toml](rust-toolchain.toml).

[CI](.github/workflows/ci.yml) builds the entire workspace in release mode on
Ubuntu 26.04, runs Clippy with warnings denied, and runs shared echo and TLS gRPC, DPDK
virtual-ring and XDP tests plus a one-second TCP loopback smoke test. These tests require no
physical NIC or hugepages.

Run `just init` to initialize all submodules. Full workspace builds and tests
require the [DPDK SDK](#dpdk-tcp-echo) and [XDP build tools](#xdp-tcp-echo).
For benchmark measurements, build one package at a time to avoid enabling the
other backend's dependency features. Only the selected backend needs its native
development libraries.

```sh
cargo build --locked --release -j 2 -p rdma-io-bench
cargo build --locked --release -j 2 -p libfabric-io-bench
cargo build --locked --release -j 2 -p dpdk-net-bench
cargo build --locked --release -j 2 -p xdp-net-bench
cargo test --locked --release -j 2 --workspace
```

- [rdma-bench](crates/rdma-bench) builds `rdma-bench-{client,server}` for
  native RDMA, TCP and rsocket.
- [libfabric-bench](crates/libfabric-bench) builds `libfabric-bench-{client,server}`
  for verbs streams with shared Tokio scheduling.
- [dpdk-bench](crates/dpdk-bench) builds `dpdk-bench-{client,server}` for
  userspace TCP over DPDK.
- [xdp-bench](crates/xdp-bench) builds `xdp-bench-{client,server}` for
  userspace TCP over AF_XDP.
- [bench-common](crates/bench-common) shares the stream echo and TLS gRPC loops, request
  schedule, [measurement aggregation](crates/bench-common/src/measurement/aggregate.rs),
  [client CPU/RSS sampler](crates/bench-common/src/measurement/resources.rs), pacing and report arguments,
  [result format](crates/bench-common/src/report.rs) and
  [server lifecycle events](crates/bench-common/src/lifecycle.rs).

Workloads decide which completions fall inside the measurement window.
Each client task records latency and errors locally. Aggregation groups
multiplexed RPC slots by connection and merges histograms before computing
percentiles. Queue-local workers contribute to one process-wide CPU/RSS
sample. The [client measurement](crates/bench-common/src/measurement.rs)
reports run totals by default. [Echo diagnostics](#echo-diagnostics)
optionally retain per-connection statistics.

**Redeploy both endpoints before collecting new samples.** The runners now
require structured server events and versioned client results. Run `just deploy`
for TCP, RDMA, rsocket and libfabric, `just deploy-dpdk` for DPDK, or `just deploy-xdp`
for XDP. Existing archives remain readable without redeployment.

The endpoint sources were imported from the MIT-licensed
[RDMA](https://github.com/youyuanwu/rust-rdma-io/tree/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/rdma-io-bench)
and [libfabric](https://github.com/youyuanwu/rust-libfabric-io/tree/9fc09d8aca1aa96907c58a82be426f9d84941a89/libfabric-io-bench)
benchmarks. Updating a submodule now updates its library, not the workload.
Redeploy after changing endpoints, the workspace lockfile or library pins.

## Comparisons, scaling and experiments

- `just bench collect` compares named echo cases across flavors.
- `just bench peak` searches for each flavor's [best tested echo or gRPC throughput](#peak-discovery).
- `just bench sweep` runs a custom grid, including fixed rates, gRPC and HTTP/1.1.
  For existing `collect` commands with `--workload`, `--payload`, `--connections`,
  `--in-flight` or custom rates, change the command to `sweep`.
- `just bench run` runs one sample for debugging.
- `just bench ab` runs [balanced local A/B comparisons](#local-ab-comparisons).

Each `collect` case fixes the payload, total connections and in-flight requests
per connection. Select a subset with `--case`, in the order you want to run them.

| Case | Payload bytes | Connections | In-flight | What to compare |
|---|---:|---:|---:|---|
| `latency` | 64 | 1 | 1 | Event-driven, blocking and interrupt-assisted round-trip latency |
| `latency-busy` | 64 | 1 | 1 | Busy-poll round-trip latency |
| `efficiency` (opt-in) | 64 | 16 | 4 | Client CPU cost and latency at a fixed request rate |

| Profile | Default `collect` cases | Warmup + measured | Repeats | Remote points / samples |
|---|---|---|---:|---:|
| `smoke` | `latency`, `latency-busy` | 1 + 3 s | 1 | 11 / 11 |
| `standard` (default) | `latency`, `latency-busy` | 2 + 5 s | 3 | 11 / 33 |

`--case` replaces the profile's case list without changing timing or repeats.
Both profiles split the same single-request load by polling mode:

| Case | Default remote flavors |
|---|---|
| `latency` | `tcp`, `rdma-read`, `fabric-read`, `rsocket`, `dpdk-adaptive`, `xdp-adaptive` |
| `latency-busy` | `rdma-read-busy`, `fabric-read-busy`, `rsocket-busy`, `dpdk`, `xdp` |

When both cases are selected, each explicit `--flavor` runs only in the
matching latency case. Empty groups are omitted. Selecting just one latency
case rejects mismatched flavors before discovery.

```sh
just bench collect --local --flavor tcp --profile smoke --case latency
just bench collect --case latency-busy --dry-run
just bench collect --case latency,latency-busy --flavor rdma-read,rdma-read-busy
```

Both endpoints always use the same backend. Echo is the default workload.
`efficiency` and remote echo and gRPC `sweep` use these six default flavors:

| Flavor | Path | Workloads |
|---|---|---|
| `tcp` | Tokio TCP | echo, grpc, http1 |
| `rdma-read` | rdma-io v3 read-ring, SharedFd | echo, grpc, http1 |
| `fabric-read` | libfabric verbs read-ring, shared Tokio scheduling, dedicated FD | echo, grpc |
| `rsocket` | librdmacm rsockets, blocking polling driver | echo, grpc |
| `dpdk` | DPDK TCP, busy polling | echo, grpc |
| `xdp` | AF_XDP TCP, busy polling | echo, grpc |

**DPDK and XDP require dedicated data NICs on both hosts.** For a single-NIC
RDMA pair, use `--flavor tcp,rdma-read,fabric-read,rsocket`. Local defaults
omit DPDK and XDP, leaving `rdma-read-busy`, `fabric-read-busy` and `rsocket-busy`
for `latency-busy` (7 local points, 7 smoke samples or 21 standard samples).

Both rsocket flavors use the experimental [rdma-io-rsocket](rdma-io/rdma-io-rsocket)
adapter, not the native v3 streams. `rsocket` waits on a blocking poll thread;
`rsocket-busy` polls with zero timeout on the shared Tokio runtime while
I/O is pending. Use a recent librdmacm for multiple
connections. On affected MANA hosts, `just deploy` automatically installs
the [paired compatibility libraries](#azure-mana-smoke-checks) needed for
rsocket. The CQ rearm backport alone does not resolve [inline and control
write failures](https://github.com/youyuanwu/rust-rdma-io/issues/116).

Select other polling modes and transports explicitly:

| Transport | SharedFd | Dedicated FD | Busy-poll |
|---|---|---|---|
| Native read-ring | `rdma-read` | `rdma-read-fd` | `rdma-read-busy` |
| Native SEND/RECV | `rdma-send` | `rdma-send-fd` | `rdma-send-busy` |
| Native credit-ring | `rdma-credit` | `rdma-credit-fd` | `rdma-credit-busy` |
| Native Rust rsocket | `rrsocket` | `rrsocket-fd` | `rrsocket-busy` |
| Libfabric read-ring | — | `fabric-read` | `fabric-read-busy` |
| Libfabric SEND/RECV | — | `fabric-send` | `fabric-send-busy` |
| Libfabric credit-ring | — | `fabric-credit` | `fabric-credit-busy` |

All flavors support echo and TLS gRPC. HTTP/1.1 is limited to kernel TCP
and native RDMA FD and SharedFd. Libfabric's shared Tokio scheduling is
distinct from native SharedFd.
Both read-ring implementations use a 4096-byte WRITE limit and a local
send pipeline of 43. **Rebuild both endpoints together:** native tag 8
and libfabric `LFR2` reject tag 6 and `LFR1`, respectively.
`fabric-read` and `fabric-read-busy` [prepost the setup receive](libfabric-io/README.md#pipelined-read-ring-streams)
on both peers before connection establishment, for echo and TLS gRPC.
`fabric-send` and `fabric-send-busy` likewise [prepost the SEND/RECV window](libfabric-io/README.md#sendrecv-byte-streams)
on both peers. This covers startup, not receive exhaustion during traffic.
Like native SEND/RECV, they derive sizing from `--in-flight` (`n`):
`n + 1` sends and `max(8, 2*n)` receives plus three client or two server
slots. Echo slots are payload-sized up to 64 KiB; TLS gRPC uses 64 KiB.
Rebuild both libfabric binaries before running: the controller now records
these counts and checks each provider queue, combined CQ and registered
memory budget instead of assuming eight slots per direction.
The [read-ring protocol](docs/read-ring.md) returns notification slots on
successful repost, independently of payload consumption. Native advertises
128 slots and refreshes at 32 remaining; libfabric uses 256 and 64.
The controller checks `--ring-recv-window` on both binaries and records
the symmetric window, refresh threshold, wire version and queue requirements
separately from workload depth.
Native read-ring and credit-ring each use 128 KiB of receive space and
128 KiB of send storage per connection, matching rsocket's default payload
buffers. Native credit-ring uses 32 credits of up to 4096 bytes each;
libfabric retains its 65536-byte limit and eight credits.
The custom rings are not wire-compatible with rsocket.

The opt-in [rrsocket](rdma-io/docs/design/rdma-io-v3/rrsocket.md) flavors
implement the rsocket v1 stream protocol in Rust over native v3 RC QPs.
They use 128 KiB per direction, adaptive WRITEs up to 64 KiB, and the system
librdmacm for connection management, not its rsocket API. On MANA only the
reference `rsocket` flavors load the private librdmacm. Rebuild both endpoints
before comparing the implementations. After draining replies and shutting
down writes, both `rrsocket` and `rsocket` echo clients wait for server EOF within the drain
deadline. This avoids racing the server's DISCONNECT with a second close
WRITE. The [observed MANA error](rdma-io/docs/design/rdma-io-v3/rrsocket.md#mana-close-race-versus-cm-failure)
was a failed WRITE completion, not a reported CM disconnect failure.
Extra bytes or a missing EOF fail the sample. Each sample uses the same
flavor on both ends:

```sh
just bench sweep --profile smoke --workload echo,grpc \
    --flavor rrsocket,rsocket,rrsocket-busy,rsocket-busy --connections 1,2
```

See the [matched Azure MANA comparison](docs/bench/azure-mana-f2als-v7/current/rrsocket.md)
for latency, throughput, client CPU and shutdown results.

**Upgrade both native endpoints together.** The larger rings require new
setup tags and doorbells. Rebuild and redeploy before running remote
native ring benchmarks. The controller passes `--ring-capacity 131072`
to both endpoints and records `ring_capacity` in the archive.

The remote-only TCP flavors have additional requirements:

- [DPDK](#dpdk-tcp-echo): `dpdk` and `dpdk-adaptive` require a power-of-two
  worker count. Multiple queues require NetVSC/MANA client steering on DPDK
  25.11.3. Adaptive polling also needs an independent RX interrupt per queue.
  See [DPDK driver limitations](docs/dpdk.md).
- [AF_XDP](#xdp-tcp-echo): `xdp`, `xdp-adaptive` and `xdp-interrupt` need one active MANA VF
  channel and one physical core per worker on each host.

**Migration:** `dpdk` and `xdp` replace `dpdk-both` and `xdp-both` and now
take over **both** data NICs during each sample. Redeploy both endpoints.
The old kernel-client variants and libfabric LocalSet are retired.
Native read-ring flavors now start with `rdma-read` instead of `rdma`.
Libfabric `fabric` and `fabric-busy` are now `fabric-read` and `fabric-read-busy`.
Use `rdma-read` for SharedFd, `rdma-read-fd` for dedicated FD and
`rdma-read-busy` for busy polling. Compare flavors in a regular sweep;
preflight excludes each point independently, without substituting another mode.

```sh
just bench collect --flavor rdma-read-fd,fabric-read
just bench collect --flavor rdma-read,rdma-send,rdma-credit
just bench sweep --local --device rxe0 --flavor rdma-read,rdma-read-fd,fabric-read \
    --threads 1 --payload 64 --connections 1 --in-flight 4
just bench sweep --workload grpc,http1 --flavor tcp,rdma-read --payload 8192 --connections 1,4
just bench sweep --profile smoke --workload grpc \
    --flavor tcp,rdma-read-busy,fabric-read-busy,rsocket-busy,dpdk --connections 4 --in-flight 4
just bench sweep --threads 4 --connections 1,4,16,64 --in-flight 1,4,16
```

`sweep` takes the Cartesian product of the selected loads. The `standard`
grid defaults to 64 and 8192 bytes, 1, 4 and 16 connections, and depths 1
and 4. The `smoke` grid defaults to 64 bytes, one connection and depth one.
Both use the profile timing and repeats above. `--flavor`, `--workload`,
`--payload`, `--connections` and `--in-flight` take comma-separated lists.
Explicit lists replace defaults. Without `--flavor`,
each workload uses its supported primary flavors. HTTP/1.1 always runs at
depth one. Explicit unsupported combinations fail before running any point.
Override timing with `--warmup`, `--duration` and `--repeats`.

`--workload grpc` runs the same unary [Greeter](crates/bench-common/proto/greeter.proto)
over OpenSSL TLS and HTTP/2 on both endpoints. `--payload` sets the number
of bytes in the request name; the reply prefixes it with `Hello `.
`--in-flight` sets concurrent RPCs per connection, not the number of sockets.
The client establishes TLS before warmup. TCP, native RDMA, rsocket and
libfabric use Tonic channels. DPDK and XDP use the same generated Tonic
service and client with queue-local Hyper HTTP/2 connections so sockets
never move between workers. No kernel TCP relay is involved.
For native `rrsocket` gRPC, both connection drivers
[drain after Tonic releases the stream](rdma-io/docs/design/rdma-io-v3/rrsocket.md#grpc-connection-release)
to avoid a competing DISCONNECT after write shutdown. Each connection has
four seconds from release to retire, even while the server is still accepting
connections. A timeout aborts the connection and fails the run. This does not
extend the benchmark shutdown deadline. Per-connection TLS shutdown remains
unobserved.

Use `run` or `sweep` with an optional [fixed rate](#fixed-rates-and-loaded-latency);
use `peak --workload grpc` for unpaced peak discovery. `collect` remains echo-only.
On MANA kernels affected by [#15](https://github.com/youyuanwu/net-bench/issues/15),
select flavors explicitly to omit XDP.

For `run`, `collect` and `sweep`, `--threads` is the worker count per endpoint,
default 1. On a DPDK server each worker owns one hardware queue and runs on
a separate physical core. Run each CPU budget separately. Locally the two processes get
disjoint sets of that many physical cores. TCP-only runs use loopback;
mixed runs use the selected RXE interface address. A local RDMA run needs
one active RXE link or an explicit `--device`; no devices are configured.
Local `collect` and `sweep` record `RUST_LOG` from the controller (`error` if unset)
and passes that exact filter to both endpoints. `run` uses `--rust-log`.

Regular exhaustive local RXE reports include worst latency across repeats
and link-wide RNR, retry and out-of-sequence totals (including setup,
warmup and unrelated traffic). For libfabric, the throughput change uses
the native median at the same load, transport and completion mode. Select
both flavors explicitly, e.g. `rdma-credit-busy,fabric-credit-busy`.
An absent or excluded native control yields `n/a`, not a different baseline.

## Peak discovery

Use `peak` to find each flavor's best tested **unpaced request rate**.
Choose one workload (`echo` by default or `grpc` over TLS) and one payload
size per search. Use `sweep` to compare all flavors at the same load, set
an offered rate or run HTTP/1.1.

```sh
just bench peak --dry-run
just bench peak --preflight
just bench peak --payload 64
# Preview small-message RPC throughput and large-message payload bandwidth:
just bench peak --workload grpc --payload 64 --dry-run
just bench peak --workload grpc --payload 65536 --dry-run
# Smaller search with no NIC handoff:
just bench peak --local --workload grpc --flavor tcp --threads 1 --connections 1 --in-flight 1,4
```

The remote defaults favor busy polling: `rdma-read-busy`, `fabric-read-busy`,
`rsocket-busy`, `dpdk` and `xdp`. They also include `tcp` as a reference
and `rdma-read-fd` and `fabric-read` so a shared completion queue limit
does not determine the best RDMA result. `--flavor` replaces this list.
Local searches omit DPDK and XDP. An explicit `--xdp-cores` list requires
one `--threads` value. On MANA hosts affected by [#15](https://github.com/youyuanwu/net-bench/issues/15),
omit XDP explicitly, for example with
`--flavor tcp,rdma-read-busy,rdma-read-fd,fabric-read-busy,fabric-read,rsocket-busy,dpdk`.

`--payload` defaults to 64 bytes and `--threads` to 1 and 2 workers per
endpoint. gRPC uses smaller grids to bound HTTP/2 concurrency and memory.
Override either axis independently with a comma-separated list.

| Workload | `--connections` (total) | `--in-flight` (per connection) | Remote discovery samples |
|---|---|---|---:|
| Echo | 1, 4, 16, 32, 64, 128, 256, 512, 1024 | 1, 4, 16, 64, 256 | 720 |
| gRPC below 64 KiB | 1, 4, 16, 32, 64 | 1, 4, 16, 32, 64 | 400 |
| gRPC at or above 64 KiB | 1, 4, 8, 16, 32 | 1, 2, 4, 8 | 320 |

1. **Discover.** Run every eligible grid point once (1 s warmup, 1 s
   measurement). Preflight checks the grid and possible midpoints against
   the same hardware snapshot.
2. **Refine.** At each flavor's fastest worker count and load, try the integer
   midpoints to the neighboring grid values, rounded down. Change connections
   or depth one at a time, never both. Skip duplicates and excluded points.
3. **Confirm.** Take the two fastest distinct loads per flavor across both
   stages, or the only load if just one is eligible. Run each three more times
   with 2 s warmup and 5 s measurement. Only these fresh runs count toward
   the median. Ties favor fewer workers, then fewer connections, then less depth.

With eight default remote flavors, add at most 32 refinement and 48
confirmation samples to the discovery counts above, before exclusions. Every DPDK
or XDP sample takes over and restores both data NICs. Preview first and
narrow the axes for a short run. Unexpected failures stop collection and
are archived for `--resume`; they are not hardware exclusions.

`summary.csv` and `report.md` rank one confirmed winner per flavor;
`candidates.csv` includes the probes and both finalists' medians.
For gRPC, both CSVs retain `throughput_rps` (completed RPC/s) and add
`payload_gbps` (`RPC/s * payload bytes * 8 / 1e9`) and `cpu_s_per_gib`
(client CPU seconds per GiB of request payload). Count the request name
once per completed RPC, not the reply, protobuf framing, HTTP/2 or TLS
overhead. This is application payload bandwidth, not wire bandwidth.
With a fixed payload, the RPC/s and bandwidth rankings are identical.

`plan.json` contains the eligible probe pool, including possible midpoints.
`discovery.json`, `refinement.json` and `confirmation.json` record indices
into that pool in execution order. Each stage has its own sample filenames.
`just bench report <directory>` rechecks selections and rebuilds the ranking
offline. A winner at the search boundary is not proof of a hardware ceiling.
Peak searches do not support matched-load `--baseline` comparisons.

## Fixed rates and loaded latency

Run `efficiency` separately from the latency cases. It uses 64-byte echoes
on 16 connections at depth 4 and requires one explicit `--rate` shared by all flavors.
Choose a target the hardware can sustain across all flavors being compared.
For multiple rates, custom loads, gRPC or HTTP/1.1, use `sweep --rate`.
Each positive integer is the **total**
offered requests per second for one client, split evenly across its
connections. The client measures latency from the scheduled issue time,
so delays accumulate when it falls behind. Without `--rate`, the usual
closed-loop collection is unchanged.

```sh
# Compare the named efficiency case at one common target.
just bench collect --case efficiency --rate 100000 --flavor tcp,dpdk,xdp,rdma-read
# Compare client CPU cost at one target across TCP and native RDMA.
just bench sweep --profile smoke --workload echo,http1 --connections 2 \
    --flavor tcp,rdma-read --rate 1000
# Compare matched gRPC CPU cost at each target (one report per rate).
for rate in 5000 10000 20000 30000; do
    just bench sweep --workload grpc --payload 64 --connections 16 \
        --in-flight 4 --threads 1 --rate "$rate" \
        --flavor tcp,rdma-read,rdma-read-fd,fabric-read,rsocket,dpdk-adaptive
done
# Sweep offered load at a fixed per-connection queue capacity.
just bench sweep --profile smoke --flavor tcp,rdma-read,fabric-read-busy \
    --in-flight 4 --rate 1000,10000,100000
```

Each rate is measured at every eligible load in the selected profile.
Paced echo and gRPC in `sweep` and `run` default to a single `--in-flight 64` capacity per connection
instead of the profile's depth sweep. Override it with `--in-flight` to
fit the expected per-connection rate times latency. HTTP/1.1 stays at
depth one. A low capacity can limit achieved throughput.

For gRPC, concurrent HTTP/2 streams on a connection share one schedule
across warmup and measurement. Neither depth nor worker count multiplies
the target. Only replies completed during measurement count, including
late warmup replies. RPCs still outstanding at the cutoff drain without
contributing to throughput or latency. Redeploy the updated clients
before using gRPC pacing on remote hosts.

Each connection schedules its first request at startup and then one
every `connections / rate` seconds. Planning rejects a rate/connection
combination with no scheduled request from the start of measurement up
to (but not including) its end. Increase the rate or duration, reduce
connections, or adjust the warmup before retrying.

- **One rate: matched throughput.** The report compares client CPU us/op and
  average cores (`cpu_seconds / duration_secs`) only when median throughput
  is within 95% to 105% of target, inclusive. Only repeats within that
  range contribute to matched CPU medians. With no qualifying repeats,
  both costs are `n/a`, even if opposite misses average to the target.
- **Multiple rates: loaded latency.** Compare achieved rates and p50, p99
  and p99.9 latency at each target. CPU and latency here include all
  repeats, not just the ones that sustained the rate.

Both reports flag `unsustained` and `above target` throughput and count
qualifying repeats. A missed rate is a measured outcome, not a failed
request. The CSV retains unfiltered CPU medians and includes separate
`matched_cpu_us_per_op` and `matched_cores` columns for one-rate runs.

## Echo diagnostics

Add `--echo-diagnostics` to an echo-only `run`, `collect`, `sweep`, `ab` or
`peak` command. It works with or without `--rate`. Only clients need the
flag. Rebuild or redeploy the clients before using it.

```sh
just bench run --local --flavor tcp --connections 2 --in-flight 32 --echo-diagnostics
just bench sweep --profile smoke --flavor fabric-send-busy,rdma-send-busy \
    --connections 2 --in-flight 4,32,128 --echo-diagnostics
```

The plan records `diagnostics: "echo"` on each point. The client selects
the echo loop once per connection. With the flag off, the compiler omits
per-request diagnostic updates and the JSON, CSV and Markdown formats are
unchanged. Diagnostic and ordinary points are distinct for resume and
baseline comparison.

In each result, `echo_diagnostics.connections` is ordered by connection
index (queue order, then local index for DPDK and XDP). Each entry contains:

- `completed`: measured replies, using the ordinary throughput window.
  Divide by `duration_secs` for that connection's requests per second.
- `peak_outstanding`: largest number of application requests awaiting
  replies, not the configured depth or a hardware queue count.
- `max_reply_gap_us` and `gaps_100ms`: longest interval between full
  replies in microseconds and count of intervals **at least** 100 ms.
  The first interval starts when the connection's echo loop starts.
  Gaps include warmup and, for streams that drain, replies after cutoff.
  Kernel TCP keeps its existing deadline and stops at the last observed
  reply. No synthetic trailing gap is added. **Paced gaps include deliberate
  idle time**, so they need not indicate a stall.

`echo_diagnostics.jain_fairness` is `(sum x)^2 / (N * sum(x^2))` for the
`N` measured completion counts `x`. Equal nonzero counts give 1. Reports
show median fairness across repeats, worst gap, total long gaps and the
lowest connection peak (`min_peak_outstanding`) across all repeats. Peak
reports use fresh confirmations for winners and include diagnostics for
each stage in `candidates.csv`.

## Local A/B comparisons

`ab` compares two prebuilt endpoint pairs, the cost of echo diagnostics,
or both. It runs locally without building, deploying or using SSH. The
default load is TCP echo, 64 B, one worker, one connection, depth one,
one second of warmup and three seconds measured. Use the same load axes
as `sweep`, including `--rate`, and `--dry-run` to preview offline.

```sh
# Same binaries, A off and B on (defaults to build/target/release).
just bench ab --compare-echo-diagnostics --connections 2 --in-flight 4,32

# Two builds, identical settings; paths contain the client and server executables.
just bench ab --bin-a build/before --bin-b build/after --workload grpc --repeats 6
```

Each directory needs `rdma-bench-{server,client}` for TCP, native RDMA
or rsocket, and `libfabric-bench-{server,client}` for fabric flavors.
Non-TCP flavors require local RXE. Use `--bin-a DIR` alone with
`--compare-echo-diagnostics` to use one custom build for both arms.
With two builds, `--echo-diagnostics` enables it on both, while
`--compare-echo-diagnostics` enables it on B only. Changing both binaries
and diagnostics measures their combined effect, not isolated overhead.

`--repeats` counts **pairs per load** (default four, must be even).
Pairs run in AB, BA order, alternating until that load is complete. A
failure stops execution. Use the original options with `--resume <directory>`
to continue from the first missing arm, including mid-pair.
Results after a missing arm are rejected to preserve ordering. The plan
records the controller revision and resolved binary directories, not a
guessed source revision for prebuilt binaries. Each sample records its arm,
point index, pair, order and executable SHA-256 hashes. The runner checks
hashes before and after each trial and on resume.

`just bench report <directory>` rebuilds `summary.csv`, `pairs.csv` and
`report.md` offline. The percentage change of arm medians is distinct from
the median of paired changes (`100 * (B / A - 1)`). The report also gives
the paired range and number of strictly faster B trials. At offered rates,
summary CPU/op follows the matched-rate rule; `pairs.csv` keeps the raw
values. A/B archives do not participate in `report --baseline`.

## Hardware preflight

Profile counts above are **before exclusions**. `--dry-run` remains fully
offline. Use `--preflight` to see which points fit the actual hosts without
building, running benchmarks or creating a collection. Remote previews
require prepared hosts with the requested binaries deployed.

Ansible runs standalone, read-only Python probes for [host facts and binary
hashes](bench/host_probe.py), [RDMA limits](bench/rdma_probe.py) and
[dedicated NIC identity and RSS](bench/nic_probe.py). During measurement,
the installed supervisor uses the same NIC checks and exclusive lock for
[DPDK](bench/dpdk_handoff.py) and [XDP](bench/xdp_handoff.py). Redeploy with
`just deploy-dpdk` or `just deploy-xdp` after updating these helpers.

```sh
just bench collect --profile smoke --preflight
just bench sweep --preflight --flavor rdma-read,rdma-read-busy,rdma-read-fd \
    --connections 1,7,8,15,16,64 --in-flight 1 --payload 64
just bench collect --local --device rxe0 --preflight
```

Collections apply the same checks automatically. The planner checks both
endpoints for active devices, QP and CQ capacity, READ support, registered
memory and memlock limits, and requested libfabric capabilities. Local
endpoints share NIC resources but have separate process memlock limits.
TCP, DPDK and XDP plans do not probe RDMA limits unless an RDMA flavor is also
selected. For DPDK, discovery verifies both data routes and each DPDK endpoint's
VF, DPDK version and hugepage mount. Insufficient queues, physical cores or free
hugepages exclude DPDK points without dropping matching TCP controls.
Driver startup can still reject RSS or interrupt configuration. A successful
start does not prove that traffic reached every queue.

Native dedicated FD uses one CQ pair per connection. Shared FD and busy
polling reserve the aggregate depth in one pair; busy polling is also
capped at 1,024 entries per direction. Native read-ring reserves 44 send
and 130 receive entries per connection (128 plus token and FIN). This fits
seven busy-poll connections or 15 SharedFd connections on a device with a
2,048-entry CQ. Use dedicated FD for larger cohorts. The native read ring
retains six registrations: both payload rings, control, feedback sample,
notification pool and the token buffer reused during shutdown.
Native credit-ring reserves 33 send and 67 receive
entries per connection, so a 1,024-entry busy-poll CQ fits 15 connections.
Rrsocket requires two send SGEs for wrapped WRITEs. Each connection reserves
384 send entries and 388 receives (384 advertised DATA credits plus four
control slots). This fits two busy-poll connections or five SharedFd
connections on a device with a 2,048-entry CQ. Use `rrsocket-fd` for larger
cohorts. The controller records and checks `ring_capacity`, `rrsocket_send_depth`
and `rrsocket_recv_window` independently of application `--in-flight`.
Memory checks use lower bounds for persistent buffers,
not a prediction of page rounding, provider overhead or currently free resources.
The dedicated libfabric read ring requires depth 258 in each direction
and 516 combined CQ entries. With local registration it needs at least
five regions per connection: two published regions, one 257-byte pool for
257 notification receives, an eight-byte READ sample and one WRITE buffer. More
concurrent WRITEs can allocate additional buffers. Rebuild both endpoints
before using this lower bound; older binaries register each receive separately.

The first blocking reason for each excluded point is printed and archived.
No polling mode, device or transport is substituted. If every point is
excluded, collection writes the exclusion report and exits unsuccessfully.
An unexpected runtime failure still stops collection and retains the logs;
it is not converted to a preflight exclusion.

## Debug one load

`just bench run` uses the same direct SSH runner as `collect` and `sweep`. It defaults
to `rdma-read` echo and smoke timing (1 s warmup, 3 s measured). Choose one
value per load option, including `--rate` if pacing. Use `sweep` for
multiple values or repeats. Use `--local` for a single-machine run.

```sh
just bench run --flavor rdma-read --workload grpc --connections 4 \
    --rust-log 'info,rdma_io=debug' --save-logs
just bench run --flavor fabric-read-busy --preflight
just bench run --flavor tcp --workload http1 --rate 1000
just bench run --local --flavor tcp --dry-run
```

The same preflight, explicit provider selection, result checks and offline
reports apply. `--rust-log` sets `RUST_LOG` on both endpoints (default
`info`); the plan records the filter and runner. `--save-logs` keeps both
logs on success. Failed runs preserve available diagnostics regardless of
that flag. Verbose tracing can distort measurements.

Both runners wait for a `ready` event without consuming a connection.
Local servers bind port zero and report the assigned port directly. The
runner requests graceful shutdown for native servers and waits for
libfabric to finish its connection cohort. A slow controller link can still
miss libfabric's five-second accept timeout. Remote supervisors cancel on
stdin EOF and enforce deadlines if the controller disconnects.

## Two-host SSH

Without `--local`, `run`, `collect` and `sweep` use prepared Linux hosts `vm1` (server) and
`vm2` (client). Provide an Ansible inventory, noninteractive OpenSSH,
Python 3.10+ and Linux `pidfd_open` on the hosts. The controller needs
`ansible-core` for inventory and hardware discovery, not sample execution.
Remove `--runner ansible` from older commands. Set `ansible_host` for SSH,
`data_ip` for TCP, DPDK and XDP,
and `rdma_ip` for native RDMA, rsocket and libfabric. With just one private address
all flavors use it; with neither the runner uses `ansible_host`. Allow
port 50051 between the hosts. Reports distinguish different server addresses,
which can belong to the same interface in a custom inventory.

```sh
export ANSIBLE_INVENTORY=/absolute/path/to/inventory
just deploy
just bench collect --profile smoke --flavor tcp,rdma-read,fabric-read,rsocket
just bench collect --flavor fabric-read --server-device rxe0 --client-device rxe0
```

The default inventory is `build/inventory.json`. `--inventory` overrides it
for `run`, `collect` and `sweep`. `just deploy` builds locally, installs runtime packages on
the Ubuntu VMs with Ansible privilege escalation, copies role-specific
binaries to `~/bin`, and sets up a self-signed test certificate. The private
key stays on `vm1`. `just deploy-dpdk` and `just deploy-xdp` also provision
a separate root-owned certificate pair under `/usr/local/libexec/net-bench`
for the privileged NIC endpoints. Only the public certificate goes to `vm2`.
Use hosts compatible with the controller's binaries.
Deployment does not provision VMs or configure RDMA. For libfabric, the
per-role device flags override inventory `libfabric_device`. Otherwise the
planner matches the server address and client route to active RDMA links.
DPDK endpoints pin their own workers. XDP affinity is optional; the runner
does not change NIC interrupt affinity.

### Whole-trial MANA counters

Add `--mana-counters` to an SSH `run`, `collect`, `sweep` or `peak` with
only native RDMA, rsocket or libfabric flavors. For example:

```sh
just bench sweep --profile smoke --flavor rdma-send-busy,fabric-send-busy \
    --connections 2 --in-flight 4,32 --echo-diagnostics --mana-counters --dry-run
```

Preflight requires the selected devices on both hosts to use the MANA
driver. Each trial uses separate, unprivileged SSH probes to read port 1
on both devices before starting the server and again after both endpoints
exit. The probes add time between trials, not work in the request loop.
They require readable sysfs counters and an active port. No new endpoint
binary is required for counter collection alone.

These are **port-wide totals**, including setup, warmup, measurement,
shutdown and any unrelated traffic. They cannot locate a stall within a
trial. `mana_snapshots` preserves both readings per host, boot IDs and
host-local monotonic timestamps. CSV and Markdown reports sum deltas for
`requester_rnr_nak`, `responder_rnr_nak` and `requester_timeout` across
repeats, separately for each role and peak stage. Do not add requester
and responder RNRs: they can describe the same event.

Missing or decreasing counters, a reboot, or increases in
`requester_retries_exceeded`, `requester_rnr_nak_retries_exceeded`,
`total_fatal_error` or `general_hw_error` stop collection. Available
snapshots and logs stay under `failures/`; inspect them before resuming.
The selected devices and counter mode are part of the archived load
identity. Local RXE collection is unchanged.

### Azure deployment profiles

The [Azure template](infra/azure/main.bicep) provisions two Ubuntu 26.04 VMs.
Choose the same profile for `azure-validate`, `azure-deploy` and
`inventory-refresh`. The profile defaults to `rdma` and supplies the default
`AZURE_NAME_PREFIX`. Use a new dedicated resource group for each pair; do not
change the profile of an existing deployment.

| Profile | NICs per VM | Benchmark network | Guest RDMA |
|---|---:|---|---|
| `rdma` | 1 | Primary private IP | Primary NIC |
| `dpdk` | 2 | Private secondary NIC | Disabled |
| `combined` | 2 | Primary private IP for RDMA; secondary for TCP/DPDK/XDP | Primary NIC |

Both dual-NIC profiles require VM sizes supporting two accelerated NICs.
`combined` also requires Guest RDMA support. The primary NIC carries SSH on
`10.0.1.0/24` via its public IP; the secondary NIC has no public IP and uses
`10.0.2.0/24`. The separate subnets let the kernel route TCP over the data NIC.
On Linux 7.0 the MANA driver exposes RDMA-CM only on port 1, even when
port 2 reports an active RoCE link. Combined deployments use different NICs;
the report records the distinct address selection.

### Azure Boost Guest RDMA

For a new pair, install the Azure CLI with Bicep, sign in with `az login`,
verify `az account show`, and check regional [Guest RDMA size support](https://learn.microsoft.com/azure/virtual-network/guest-rdma)
and quota. Use a dedicated resource group. The [template](infra/azure/main.bicep)
creates two Ubuntu 26.04 LTS VMs on one subnet, with accelerated networking
and Guest RDMA on each Ethernet NIC. Static public IPs are for SSH only.
The inbound SSH rule requires your controller's public IP or CIDR.

```sh
export AZURE_RESOURCE_GROUP=net-bench-rg
export AZURE_LOCATION=uksouth
export AZURE_SSH_SOURCE='<controller-public-IP>/32'
just azure-group       # skip if the dedicated group exists
just azure-validate    # provider validation only
just azure-deploy      # creates billable resources and refreshes inventory
```

The default `AZURE_VM_SIZE` is `Standard_F1als_v7` for both endpoints.
Set `AZURE_CLIENT_SIZE` for a different client size. `AZURE_NAME_PREFIX`
defaults to `rdma`, `AZURE_ADMIN_USER` to `azureuser`, and `AZURE_SSH_KEY`
to `~/.ssh/id_ed25519` (private key path; only its `.pub` is sent to Azure).
Older Bicep catalogs warn `BCP081` for the `2026-07-01` NIC API; check the
provider validation result. Redeployment is not an OS upgrade. VMs,
disks and IPs may continue to incur charges; manage teardown separately.

For **existing** pairs using the same naming scheme, skip deployment.
Set `AZURE_RESOURCE_GROUP` and any prefix or login overrides, then run:

```sh
unset ANSIBLE_INVENTORY           # use this checkout's build/inventory.json
just inventory-refresh            # read-only Azure queries
just prepare-rdma                 # install verbs/RDMA-CM tools and check memlock
just rping-test                   # ten validated exchanges on the private addresses
just deploy                       # install the benchmark endpoints
just bench collect --profile smoke --flavor tcp,rdma-read,fabric-read,rsocket --preflight
```

For `rdma`, the [generator](infra/azure/inventory.py) checks that `<prefix>-nic-0` and
`-nic-1` are attached to the matching VMs, both NIC flags are enabled, and
each has one IP configuration. It maps VM 0 to `vm1` (server) and VM 1 to
`vm2` (client), using the attached public IP for SSH and the private IP
for benchmarks. It replaces the ignored inventory only after both checks
succeed. Refresh after changing hosts. `ANSIBLE_INVENTORY` still overrides
the generated file for deployment, preparation, testing and benchmarks.

`prepare-rdma` requires privilege escalation and hardware RDMA, not RXE.
It raises the login's locked-memory limit to one eighth of RAM if lower,
reconnects and verifies the effective allowance and active route device.
This avoids exhausting Ubuntu's default 8 MiB during queue setup. Neither
preparation nor testing reboots the VMs.

### Azure DPDK host preparation

Use the Azure CLI, SSH key and environment setup above, with a fresh resource
group. Set `AZURE_VM_SIZE` explicitly for dual-NIC deployments; use
`AZURE_CLIENT_SIZE` to override the client size.

```sh
export AZURE_VM_SIZE=Standard_D4s_v6  # example; validate regional support and quota
just azure-validate dpdk
just azure-deploy dpdk               # billable; writes build/inventory.json
just inventory-refresh dpdk          # only needed for existing or changed hosts
just prepare-dpdk
```

Use `combined` instead of `dpdk` in the Azure commands to also run
`just prepare-rdma` and `just rping-test` on the primary private network. Both profiles
record `management_ip`, `data_ip` and `data_mac` in the inventory. `combined`
sets `rdma_ip` to the primary private address even if both NICs have Guest
RDMA enabled. For an upgraded pair, set `AZURE_NAME_PREFIX` to the
original prefix and run `just inventory-refresh combined` rather than
reapplying the template.

[DPDK preparation](infra/ansible/prepare_dpdk.yml) requires both private IPs
to be configured in each guest. It verifies the data MAC and peer route on
both VMs, identifies each DPDK endpoint's MANA or mlx5 VF and queue count,
and leaves kernel drivers bound. `just prepare-dpdk` prepares both VMs. Each VM
gets DPDK 25.11. Preparation and preflight require at least 128 free
2 MiB hugepages by default (256 MiB **per VM**). Set `dpdk_hugepages` in
inventory to override the minimum. Preparation grows the pool if needed
but never shrinks an existing reservation. Rerun after reboot. Preparation
does not start a poll mode driver.

### XDP TCP echo

Use a dedicated Azure MANA pair with a `dpdk` or `combined` inventory.
No DPDK preparation, hugepages or driver rebinding is required. On the Linux
controller install `build-essential`, `pkg-config`, `clang`, `libclang-dev`,
`m4`, `libelf-dev`, `zlib1g-dev` and the [RDMA build dependencies](rdma-io/README.md)
for the kernel TCP controls. Deployment installs the controller-built
XDP binaries and supervisor in `/usr/local/libexec/net-bench`. Both hosts
need noninteractive sudo for the installed supervisor.

```sh
just deploy-xdp
just bench collect --profile smoke --flavor tcp,xdp --preflight
just bench collect --profile smoke --flavor xdp-adaptive,xdp-interrupt,xdp
just bench run --flavor xdp
just bench sweep --profile smoke --flavor tcp,xdp --connections 16 --in-flight 4 --threads 1
just bench sweep --profile smoke --flavor xdp \
    --connections 16,64,120 --in-flight 4 --threads 2 --xdp-cores 0,1 --preflight
# On a prepared combined pair with DPDK, XDP and RDMA deployed:
just bench sweep --profile smoke --flavor dpdk,xdp,rdma-read-busy,rdma-credit-busy,rdma-read-fd,rdma-credit-fd \
    --threads 2 --xdp-cores 0,1 --connections 16,64,120 --payload 64 --in-flight 4 \
    --warmup 1 --duration 4 --repeats 3
```

Each XDP worker owns one RX/TX queue. By default Linux schedules the workers.
`--xdp-cores` pins them to distinct logical CPU IDs in queue order, using the
same list on every XDP endpoint. For example, `--xdp-cores 1,0` runs queue 0
on CPU 1 and queue 1 on CPU 0. This does not change other flavors.
Check the local IRQ mapping in `/proc/interrupts`
before choosing CPUs; a queue ID is not necessarily a CPU ID.

`latency` selects `xdp-adaptive`: both endpoints wait for AF_XDP socket
readiness after eight consecutive idle rounds, matching `dpdk-adaptive` by
count, not elapsed time. Select `xdp-interrupt` explicitly to wait after the
first idle round. Both modes have a 10 ms safety recheck. Linux manages NIC
interrupts; the benchmark does not arm hardware vectors directly.
`latency-busy` and the other default XDP loads keep `xdp` busy polling.
Redeploy both XDP binaries before using `xdp-adaptive`.

All three flavors use the [XDP stack](xdp-net/README.md) with native driver
attachment (no generic fallback), AF_XDP **copy mode** and 64 KiB TCP buffers.
Each XDP endpoint uses 256 descriptors per ring and 512 frames per direction.
The endpoint logs record the configured capacities and kernel RX drops, full
rings, fill starvation and invalid descriptors at shutdown. These are packet
counters for the entire run, not request errors during the measurement window.
The XDP client shares the DPDK client's measurement and pacing code. It divides
the total connections across workers, synchronizes measurement and combines
raw histograms. Each server worker reserves eight of its 128 sockets for
listeners. Preflight excludes more than 120 connections per queue in aggregate;
uneven RSS placement can exhaust an individual listener sooner and fail the run.

Preflight checks `--threads` against each XDP endpoint's active VF channels
and physical cores. Multi-queue Linux MANA uses queue 0 for wire ARP, a
40-byte Toeplitz key, no input transformations and a power-of-two RSS table
covering all queues. Entry `i` must map to `i % queue_count`. Discovery
records each VF's original settings. The supervisor checks them before
handoff and passes the effective RSS readback to the workers, which recheck
it after native attachment. All three flavors select client ports using the reverse
TCP tuple and that VF's effective key and table.
Linux MANA does not report TCP hash fields. On the tested F2als_v7 pair
(Linux 7.0.0-1024-azure), all 12,064 traced TCP packets matched independent
four-tuple predictions and all observed ARP replies arrived on queue 0.
Only one and two queues have been verified on hardware. Verify placement
separately on larger configurations; readback cannot prove it.
Keep steering stable and do not install overriding flow rules during runs.

**The secondary NIC is unavailable to Linux during each XDP sample.** Use a
dedicated, up, MTU 1500 NetVSC/MANA pair with a single permanent IPv4 `/24`
on the synthetic interface, default round-robin VF RSS and no XDP program.
The supervisor checks the management and data routes, MAC, PCI and VF identity
under the same lock as DPDK. If fewer workers than active channels are requested,
it temporarily reduces the VF to the requested channel count because MANA can
reset RSS on attachment. Matching counts leave the channels untouched. The
supervisor removes the data address from
Linux for the run, restores it and any changed channel settings, then verifies
RSS, the peer route and XDP detachment. Failed restoration invalidates the run.

### DPDK TCP echo

Build on a Linux controller matching the server's architecture and DPDK packages.
On Ubuntu 26.04 with updates, install `libdpdk-dev`, `libjitterentropy3-dev`,
`pkgconf` and `libclang-dev` as described in [dpdk-net](dpdk-net/README.md).
For MANA the controller SDK must include both `net/mana` and `net/netvsc`
with their PCI and VMBus drivers. The guest needs `uio_hv_generic`.
The controller also needs the [RDMA build dependencies](rdma-io/README.md)
for the separate `tcp` control pair. The DPDK pair uses
the production DPDK crates, not the upstream HTTP benchmarks.

Use a dedicated VM pair. On MANA each DPDK endpoint's secondary NIC is unavailable
to Linux during its sample. See [driver limitations, NIC handoff and
manual debugging](docs/dpdk.md) before running on hardware.

```sh
just test-dpdk       # optional virtual ring test; no PCI, hugepages or root required
just deploy-dpdk     # controller build and role-specific Ansible deployment
just bench collect --profile smoke --flavor tcp,dpdk --preflight
just bench run --flavor dpdk
just bench collect --profile smoke --flavor dpdk-adaptive,dpdk
just bench collect --profile standard --threads 1 --flavor tcp,dpdk

just bench sweep --profile smoke --threads 1 --flavor tcp,dpdk \
    --connections 16 --in-flight 4 --duration 4 --repeats 3
# Two queues on the qualified NetVSC/MANA pair:
just bench sweep --profile smoke --threads 2 --flavor tcp,dpdk,rdma-read-busy \
    --connections 16 --in-flight 4 --duration 4 --repeats 3
```

`just deploy-dpdk` installs the TCP control pair and places the DPDK endpoint,
supervisor and NIC checks in the root-owned `/usr/local/libexec/net-bench` on both hosts.
Both deployment builds use `build/target/release` even if `CARGO_TARGET_DIR` is set.
The login must already have noninteractive sudo access for the installed
supervisor on each DPDK host. Deployment does not change sudo policy.
Kernel TCP clients still run unprivileged. For libfabric comparisons on a
`combined` pair also run `just deploy`.

On dedicated MANA hosts, `--dpdk-compact` opts into [conditional memory
compaction](docs/dpdk.md#conditional-memory-compaction) before each NIC
handoff. **This affects the whole host.** Update both installed supervisors
before using it. It is off by default; previews and preflight never compact.

```sh
just bench run --flavor dpdk --threads 2 --connections 2 --in-flight 4 \
    --dpdk-compact --save-logs --dry-run
```

`run`, `collect` and `sweep` use the private data address for both server types.
Both echo servers disable Nagle's algorithm on accepted TCP connections so
small pipelined replies need not wait for earlier acknowledgments.
`dpdk` polls continuously. `dpdk-adaptive` arms RX interrupts on both endpoints
after eight consecutive idle reactor turns, not eight microseconds. On MANA
this uses the [VF interrupt source](docs/dpdk.md#azure-mana) with DPDK 25.11.3.
Redeploy both binaries before using this flavor. The archive records the poll
mode, adaptive threshold when applicable, CPUs, VF and DPDK revision.
CPU and RSS metrics remain client-side. Both flavors use the shared stream
echo client with TCP_NODELAY, including its timing, request pacing and
histograms. It can batch writes differently from the kernel TCP load generator;
compare completed requests, not just NIC packet counts.
With multiple client workers, `--connections` and `--rate` remain totals, not
per-worker settings. Workers share a measurement window, merge their latency
histograms and sample process CPU and RSS once. `client.log` records the
number of established connections on each client queue.

At shutdown, `server.log` records `DPDK worker drained` with the queue ID,
lcore ID and accepted TCP connection count for each worker, including idle
workers. These counts show connection distribution, not per-queue packet rates.
For individual accepts and closes, use `just bench run --flavor dpdk
--rust-log info,dpdk_bench_server=debug --save-logs`. Connection IDs are
local to each queue.

### Azure MANA smoke checks

**Known issue:** repeated native RDMA runs can reach `ESTABLISHED` and
then fail during ring setup with WC 12 (`vendor_err=0x1c6`). Three traced
failures followed recent reuse of the client's RDMA-CM source port.
See [MANA port reuse: symptoms, counters and mitigation status](docs/bench/azure-mana-f2als-v7/current/setup-retries.md).
The compatibility libraries below do not prevent this failure.

`just prepare-rdma` checks both hosts for MANA and the affected Ubuntu
26.04 `ibverbs-providers` version `61.0-2ubuntu3`. `just deploy` repeats
that check. Only affected pairs require the following private libraries,
built once on the controller and verified on both hosts during deployment:

- A private MANA provider with the [upstream CQ rearm fix](https://github.com/linux-rdma/rdma-core/commit/2e9811b6e7feaa33db8b65ca652a6cbccbe7ce11).
- A [patched librdmacm](infra/mana_rsocket.patch) for rsocket only. It
  defaults inline data to zero and initializes the remote address and key
  on zero-length control WRITEs.

The controller needs a compatible Ubuntu build environment (`build-essential`,
`cmake`, `dpkg-dev`, `patch`, `pkg-config`, `libnl-3-dev`, `libnl-route-3-dev`,
`libudev-dev` and `python3-dev`). The build verifies the Ubuntu source and
upstream patch checksums. Both affected VMs must have `libibverbs1`,
`ibverbs-providers` and `librdmacm1t64` version `61.0-2ubuntu3` and `ibv_devices`.
Other RDMA deployments use system libraries. `just deploy-dpdk` and
`just deploy-xdp` do not stage RDMA libraries.

If upgrading from the previous separate backport deployment, run `just deploy`
once to activate the verified pair. There is no benchmark flag to pass.
For a single-NIC RDMA pair:

```sh
just prepare-rdma
just deploy
just bench collect --profile smoke --flavor rdma-read,fabric-read,rsocket --preflight
just bench collect --profile smoke --flavor rdma-read,fabric-read,rsocket
just bench sweep --profile smoke --workload grpc,http1 \
    --flavor tcp,rdma-read,rdma-send,rdma-credit,rdma-read-fd --payload 64,8192
just bench sweep --profile smoke --payload 64,8192 --flavor fabric-read,fabric-send,fabric-credit
```

The private libraries do not replace system packages. Deployment records
the verified hashes in `~/bin/mana-libraries.json`. The benchmark selects
the private provider for native RDMA, libfabric and rsocket on MANA. Only
rsocket endpoints also use `~/bin/mana-rsocket/librdmacm.so.1`. Keep this
directory free of other libraries and leave `/usr/local/etc/rdma/rsocket/inline_default`
unset or zero.

Discovery is read-only and does not need the controller's build directory.
Without a deployment manifest on either affected host, preflight excludes
libfabric FD and rsocket. An inconsistent deployment or a changed library
fails verification. The supervisor rechecks the selected hashes before launch.
The plan records the resolved provider per point, the environment archive
records library hashes, and reports distinguish private from stock runs.

## Results

Each timestamped directory under `build/bench` (or `--output`) contains:

- `plan.json`: eligible points, CPU budget, controller checkout revisions and
  `exclusions` with the original point, endpoint role, category and reason.
- `environment.json`: host details, device information and actual binary
  hashes. On Ubuntu MANA hosts this includes verbs package versions and the
  selected provider filename and SHA-256. RDMA runs record the probed limits.
  Redeploy after updates.
- `results/` and `logs/`: validated per-repeat JSON and endpoint logs
  (successful `run` logs require `--save-logs`).
  Failed attempts go to `failures/` and never enter a median.
- `summary.csv` and `report.md`: one median per eligible flavor and load,
  or one confirmed winner per flavor for `peak`.
  Named collections retain the `case` label in plans, samples and reports.
  The Markdown report lists excluded points separately.
  CPU and RSS are client-side. Local RXE counters in JSON are link-wide.

With `--report json`, every client writes one JSON object to stdout.
`result_version: 1` identifies the client result format, independently of the
plan schema. Results include `backend`, `mode`, `transport`, `connections`,
`threads`, `in_flight`, measurement fields and applicable transport metadata.

Server stdout is a JSON Lines stream saved as `server.events.log`. For example:

```jsonl
{"event":"ready","backend":"tcp","address":"127.0.0.1:50051"}
{"event":"shutdown","status":"ok"}
```

The [runner](bench/lifecycle.py) checks the backend and bound address before
starting the client. A successful sample requires the shutdown event, clean
process exits and successful NIC restoration where applicable. Human-readable
diagnostics remain on stderr in `server.log` and `client.log`.

To resume, repeat the same collection command with `--resume <directory>`.
The collector checks the plan, revisions, environment and hashes and
revalidates existing samples. `just bench report <directory>` regenerates
both reports offline from the archived plan and samples, without querying
the current machines.

New plans use `schema_version: 2`. Offline reporting still reads unversioned
plans, including FD comparisons, two-stage sampling and kernel-client DPDK/XDP
runs. Their original flavor names and completion modes are preserved. Do not
resume those archives with the new matrix.

Internally, the [planner](bench/grid.py) creates immutable [settings and
benchmark points](bench/model.py). Discovery produces resolved copies with
per-endpoint bindings. The models' `archive()` methods preserve the flat JSON
fields used for reports and exact resume checks.

The [scheduler](bench/experiment/schedule.py) assigns each trial a point
position, repeat number and optional stage prefix. The
[executor](bench/experiment/execute.py) uses that identity to revalidate
existing results on resume, then runs missing trials in schedule order.
The [peak search policy](bench/experiment/peak.py) selects each stage from
validated results, using the same ranking rules during collection and
offline replay. Peak filenames use the position within the selected
stage, not the index in the full grid.

The [archive writer](bench/archive/writer.py) stages each attempt and
publishes it only after [validation](bench/archive/validation.py).
Resume and offline replay use the same [archive reader](bench/archive/reader.py).
The [aggregation](bench/report/aggregate.py) and
[baseline comparison](bench/report/comparison.py) modules compute rows
from validated samples. The [renderer](bench/report/render.py) writes
CSV and Markdown for collections, comparisons and peak searches.

The [backend registry](bench/backends/__init__.py) maps each backend to an
adapter. The [TCP and common endpoint code](bench/backends/base.py),
[verbs adapters](bench/backends/verbs.py) and [NIC adapters](bench/backends/nic.py)
own workload support, device selection, capacity checks and endpoint arguments.
Local and SSH execution use the same endpoint specifications.
The remote supervisor still selects installed binaries and owns NIC recovery.

### Compare a collection with a baseline

```sh
just bench report build/bench/CURRENT --baseline build/bench/PREVIOUS
```

This offline command writes `comparison.md` and `comparison.csv` in the
current archive only. It validates the raw samples and any shortlists in
both archives, without reading or replacing their ordinary reports.
Use two completed net-bench archives with the same runner, logging filter,
hardware, runtime libraries and provider. Benchmark binary hashes and
repository revisions may differ. Both archives must include the endpoint
hashes for measured families; changes to excluded benchmark executables
do not affect comparison. Older local collections without a recorded
logging filter can still be reported individually, but not compared.

Eligible loads must match exactly, including flavor, worker count, pacing,
queue settings and timing. Order and repeat counts may differ. Two-stage
comparisons include only loads confirmed in both archives; no overlap is
an error. The table shows baseline and current medians for throughput,
client CPU/op and p99 latency. Changes are `100 * (current / baseline - 1)`.
Zero baselines have no percentage change. For paced loads, CPU/op uses
the matched-rate rules even in a rate sweep. Missed targets still show
achieved throughput and latency, but not a CPU comparison.
