# Benchmark CLI

Run commands from the repository root. `just bench` is shorthand for
`python3 bench/cli.py`. Use `just bench <command> --help` for all options.
Start with the [TCP quick start](running.md#tcp-quick-start) or choose a
[transport and polling mode](transports.md).

Use `--dry-run` to preview loads offline. For `run`, `collect`, `sweep`
and `peak`, use `--local` for one machine or follow the
[two-host setup](deployment.md#two-host-ssh) for the default SSH runner.
Remote defaults can include DPDK and AF_XDP, which take over the data NIC
on each host. On MANA kernels affected by
[#15](https://github.com/youyuanwu/net-bench/issues/15), select flavors
explicitly to omit XDP.

## Commands

- `just bench collect` compares named echo cases across flavors.
- `just bench peak` searches for each flavor's [best tested echo or gRPC throughput](#peak-discovery).
- `just bench sweep` runs a custom grid, including fixed rates, gRPC and HTTP/1.1.
  For existing `collect` commands with `--workload`, `--payload`, `--connections`,
  `--in-flight` or custom rates, change the command to `sweep`.
- `just bench run` runs [one sample for debugging](#debug-one-load).
- `just bench ab` runs [balanced local A/B comparisons](#local-ab-comparisons).
- `just bench report` regenerates [results](#results) or
  [compares archives](#compare-a-collection-with-a-baseline) offline.

## Named echo cases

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

Select flavors explicitly to compare polling modes or protocols:

```sh
just bench collect --flavor rdma-read-fd,fabric-read
just bench collect --flavor rdma-read,rdma-send
just bench collect --local --profile smoke --device rxe0
```

## Custom sweeps

Use `sweep` to vary the load while keeping the same settings across flavors.

```sh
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

### TLS gRPC

`--workload grpc` runs the same unary [Greeter](../crates/bench-common/proto/greeter.proto)
over HTTP/2 with OpenSSL or HTTP/3 with the selected QUIC provider. `--payload` sets the number
of bytes in the request name; the reply prefixes it with `Hello `.
`--in-flight` sets concurrent RPCs per connection, not the number of sockets.
The client establishes TLS before warmup. TCP, native RDMA, rsocket and
libfabric use Tonic channels. DPDK TCP and XDP use the same generated Tonic
service and client with queue-local Hyper HTTP/2 connections so sockets
never move between workers. No kernel TCP relay is involved.

The `h3-*` flavors use [HTTP/3](transports.md#http3-over-quic) over UDP. The
client verifies a Greeter reply on each connection before timing, even
with zero warmup. This is a different workload from the original tonic-h3
byte-echo benchmark. Compare against `tcp` in the same sweep, not historical
byte-echo results.

`h3-quinn-dpdk` runs Quinn on [DPDK UDP](transports.md#http3-over-quic)
on both hosts. It requires SSH and exactly two physical cores per endpoint.
Selecting it defaults the entire comparison to `--threads 2`, including `peak`.
After [deploying both endpoint pairs](deployment.md#dpdk-tcp-echo), compare
kernel UDP with DPDK UDP at the same load:

```sh
just bench sweep --profile smoke --workload grpc --flavor h3-quinn,h3-quinn-dpdk \
    --threads 2 --connections 4 --in-flight 8 --preflight
```

Use `run` or `sweep` with an optional [fixed rate](#fixed-rates-and-loaded-latency);
use `peak --workload grpc` for unpaced peak discovery. `collect` remains echo-only.

### Workers and local devices

For `run`, `collect` and `sweep`, `--threads` is the worker count per endpoint,
default 1, except for `h3-quinn-dpdk` and [MsQuic CPU budgets](#msquic-cpu-budgets).
On a DPDK TCP server each worker owns one hardware queue and runs on
a separate physical core. Run each CPU budget separately. Locally the two processes get
disjoint sets of that many physical cores. TCP-only runs use loopback;
mixed runs use the selected RXE interface address. A local RDMA run needs
one active RXE link or an explicit `--device`; no devices are configured.
Local `collect` and `sweep` record `RUST_LOG` from the controller (`error` if unset)
and pass that exact filter to both endpoints. `run` uses `--rust-log`.

Regular exhaustive local RXE reports include worst latency across repeats
and link-wide RNR, retry and out-of-sequence totals (including setup,
warmup and unrelated traffic). For libfabric, the throughput change uses
the native median at the same load, transport and completion mode. Select
both flavors explicitly, e.g. `rdma-read-busy,fabric-read-busy`.
An absent or excluded native control yields `n/a`, not a different baseline.

### MsQuic CPU budgets

`h3-msquic` uses both Tokio application workers and a native QUIC worker
pool. For this flavor `--threads` is the **total physical CPU budget per
endpoint**, not the size of each pool. The controller resolves the split
before launch. Other providers keep their existing scheduling.

MsQuic-only `run` and `sweep` default to `--cpu-budget auto`. Local runs
divide the allowed physical cores evenly between server and client, excluding
SMT siblings. SSH uses the smaller host capacity with host-specific CPU IDs.
Discovery respects the process affinity mask and visible cgroup v2 CPU quotas
rounded down to whole cores. Mixed sweeps still default to one worker and
`peak` still searches one and two workers. For a comparison including MsQuic,
`--cpu-budget N` or `--cpu-budget auto` replaces `--threads` with a single
budget for all selected TCP and HTTP/3 flavors.

| `--cpu-policy` | MsQuic placement |
|---|---|
| `auto` (default) | Share one CPU. For larger budgets, dedicate up to half the CPUs (rounded down), at most one per connection, to QUIC. Give the remainder to Tokio. |
| `shared` | Both pools use the same set, with one worker per pool per CPU. |
| `dedicated` | Use disjoint CPU sets, half for QUIC rounded down and the rest for Tokio. Requires at least two CPUs. |

```sh
# Inspect the actual CPU IDs without running a benchmark.
just bench run --local --workload grpc --flavor h3-msquic --preflight
# Compare on two cores per endpoint, with one application and one native MsQuic worker.
just bench sweep --local --profile smoke --workload grpc \
    --flavor tcp,h3-quinn,h3-msquic --cpu-budget 2 --in-flight 32
# Override the dedicated split.
just bench run --local --workload grpc --flavor h3-msquic \
    --cpu-budget 4 --app-workers 1 --quic-workers 3 --connections 4
```

Set both worker counts together. They must sum to the budget. The split
stays fixed during each trial. `--dry-run` does not discover CPUs; use
`--preflight` for resolved masks. Plans, samples and Markdown reports retain
the placement. Client CPU measurements include native threads.

## Hardware preflight

Profile counts above are **before exclusions**. `--dry-run` remains fully
offline. Use `--preflight` to see which points fit the actual hosts without
building, running benchmarks or creating a collection. Remote previews
require prepared hosts with the requested binaries deployed.

Ansible runs standalone, read-only Python probes for [host facts and binary
hashes](../bench/host_probe.py), [RDMA limits](../bench/rdma_probe.py) and
[dedicated NIC identity and RSS](../bench/nic_probe.py). During measurement,
the installed supervisor uses the same NIC checks and exclusive lock for
[DPDK](../bench/dpdk_handoff.py) and [XDP](../bench/xdp_handoff.py). Redeploy with
`just deploy-dpdk` or `just deploy-xdp` after updating these helpers.

With a [generated Azure inventory](deployment.md#availability-zones-and-proximity-placement),
discovery rechecks placement and shared PPG alignment using the controller's
Azure CLI. Before launching endpoints or handing off NICs, the client sends
five ICMP echoes to each configured private server address (`data_ip` and/or
`rdma_ip`). All five replies are required. The median RTT is a Linux IP
baseline, not an RDMA operation or application latency. `--preflight` prints
the placement and RTT without creating an archive.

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
TCP, QUIC, DPDK and XDP plans do not probe RDMA limits unless an RDMA flavor is also
selected. For DPDK, discovery verifies both data routes and each DPDK endpoint's
VF, DPDK version and hugepage mount. Insufficient queues, physical cores or free
hugepages exclude DPDK points without dropping matching TCP controls.
Driver startup can still reject RSS or interrupt configuration. A successful
start does not prove that traffic reached every queue. See
[queue and memory limits](transports.md#queue-and-memory-limits) for
per-connection requirements.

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

## Peak discovery

Use `peak` to find each flavor's best tested **unpaced request rate**.
Choose one workload (`echo` by default or `grpc` over TLS) and one payload
size per search. Use `sweep` to compare all flavors at the same load, set
an offered rate or run HTTP/1.1.

Both finalists can use the same worker count. To measure worker scaling,
run separate sweeps with `--threads 1` and `--threads 2` at identical loads.
Workers are configured per endpoint, not a limit on all process threads.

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
endpoint. gRPC uses smaller grids to bound stream concurrency and memory.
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
once per completed RPC, not the reply, protobuf framing, HTTP or TLS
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

For gRPC, concurrent streams on a connection share one schedule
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
or rsocket, `libfabric-bench-{server,client}` for fabric flavors, or
`h3-bench-{server,client}` built with the selected HTTP/3 providers. Only RDMA, rsocket and libfabric
require local RXE. Use `--bin-a DIR` alone with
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

## Results

Each timestamped directory under `build/bench` (or `--output`) contains:

- `plan.json`: eligible points, CPU budget, controller checkout revisions and
  `exclusions` with the original point, endpoint role, category and reason.
- `environment.json`: host details, device information and actual binary
  hashes. On Ubuntu MANA hosts this includes verbs package versions and the
  selected provider filename and SHA-256. RDMA runs record the probed limits.
  Azure inventories also record the verified region, topology, endpoint zones
  and shared PPG alignment. Redeploy after updates.
- `network.json` (Azure): initial median ICMP RTT in microseconds per path.
  Resume rechecks placement and connectivity but keeps the original RTT.
  Regular, peak and baseline Markdown reports show these observations when
  available. Older archives do not infer placement from the current hosts.
- `results/` and `logs/`: validated per-repeat JSON and endpoint logs
  (successful `run` logs require `--save-logs`).
  Failed attempts go to `failures/` and never enter a median.
- `summary.csv` and `report.md`: one median per eligible flavor and load,
  or one confirmed winner per flavor for `peak`.
  Named collections retain the `case` label in plans, samples and reports.
  The Markdown report lists excluded points separately.
  CPU and RSS are client-side. Local RXE counters in JSON are link-wide.

To resume, repeat the same collection command with `--resume <directory>`.
The collector checks the plan, revisions, environment and hashes and
revalidates existing samples. `just bench report <directory>` regenerates
both reports offline from the archived plan and samples, without querying
the current machines.

New plans use `schema_version: 2`. Offline reporting still reads unversioned
plans, including FD comparisons, two-stage sampling and kernel-client DPDK/XDP
runs. Their original flavor names and completion modes are preserved. Do not
resume those archives with the new matrix.

### Compare a collection with a baseline

```sh
just bench report build/bench/CURRENT --baseline build/bench/PREVIOUS
```

This offline command writes `comparison.md` and `comparison.csv` in the
current archive only. It validates the raw samples and any shortlists in
both archives, without reading or replacing their ordinary reports.
Use two completed net-bench archives with the same runner, logging filter,
hardware, Azure placement (when recorded), runtime libraries and provider.
RTT observations may differ. Benchmark binary hashes and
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
