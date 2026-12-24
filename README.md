# net-bench

Compare network transports under the same load. Pick a **flavor** rather than
combining backend, provider, polling and threading flags. The collector owns
planning, execution and reports. The [Rust workspace](Cargo.toml) owns all
four endpoint pairs.

See [benchmark results and methodology](docs/bench/README.md) for the
historical Azure MANA and local RXE studies, how to read their tables,
and what to record when publishing a new collection.

## Quick start

Use Linux, Python 3.10+, Git and `just`. For local runs or deployment, install
Rust and the build dependencies listed in [rdma-io](rdma-io/README.md) and
[libfabric-io](libfabric-io/README.md). Local runs use `taskset`, `openssl`
for TLS, and `rdma` and `ip` from iproute2 plus `ibv_devinfo` (`ibverbs-utils`) for RXE.
Libfabric runs also need `fi_info` (`libfabric-bin`). The Python CLI needs only
the standard library for previews, local execution and reports.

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
Local collection builds only the required pairs.
`just test` runs the offline tests, including SSH supervisor process tests.

### Rust endpoints

Local builds with rustup and CI use the Rust version pinned in
[rust-toolchain.toml](rust-toolchain.toml).

[CI](.github/workflows/ci.yml) builds the entire workspace in release mode on
Ubuntu 26.04, runs Clippy with warnings denied, and runs shared echo, DPDK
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
  native RDMA, rsocket and TCP, including the TLS gRPC and HTTP/1.1 workloads.
- [libfabric-bench](crates/libfabric-bench) builds `libfabric-bench-{client,server}`
  for verbs echo. It owns the LocalSet and shared Tokio driver lifetimes.
- [dpdk-bench](crates/dpdk-bench) builds `dpdk-bench-{client,server}` for
  raw TCP echo. Use either the kernel or the DPDK client with the same server.
- [xdp-bench](crates/xdp-bench) builds `xdp-bench-{client,server}` for
  AF_XDP TCP echo with a kernel or XDP client.
- [bench-common](crates/bench-common) shares the stream echo loop, request
  schedule, histogram, client CPU/RSS sampler and measurement fields.

The endpoint sources were imported from the MIT-licensed
[RDMA](https://github.com/youyuanwu/rust-rdma-io/tree/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/rdma-io-bench)
and [libfabric](https://github.com/youyuanwu/rust-libfabric-io/tree/9fc09d8aca1aa96907c58a82be426f9d84941a89/libfabric-io-bench)
benchmarks. Updating a submodule now updates its library, not the workload.
Redeploy after changing endpoints, the workspace lockfile or library pins.

## Comparisons, scaling and experiments

| Profile | Payload bytes | Connections | In-flight | Warmup + measured | Repeats | Echo points / samples |
|---|---|---|---|---|---:|---:|
| `smoke` | 64 | 1 | 1 | 1 + 3 s | 1 | 4 / 4 |
| `standard` (default) | 64, 8192 | 1, 4, 16 | 1, 4 | 2 + 5 s | 3 | 48 / 144 |
| `full` | 64, 8192 | 1, 4, 16, 64 | 1, 4, 16 | 2 + 5 s | 3 | 96 / 288 |

Echo is the default workload. These four primary flavors run by default:

| Flavor | Path | Workloads |
|---|---|---|
| `tcp` | Tokio TCP | echo, grpc, http1 |
| `rdma` | rdma-io v3 read-ring, dedicated FD | echo, grpc, http1 |
| `fabric` | libfabric verbs read-ring, shared Tokio scheduling, dedicated FD | echo |
| `rsocket` | librdmacm rsocket, blocking | echo |

Select other polling modes and transports explicitly:

| Transport | Dedicated FD | SharedFd | Busy-poll (echo only) |
|---|---|---|---|
| Native read-ring | `rdma` | `rdma-shared-fd` | `rdma-busy` |
| Native SEND/RECV | `rdma-send` | `rdma-send-shared-fd` | `rdma-send-busy` |
| Native credit-ring | `rdma-credit` | `rdma-credit-shared-fd` | `rdma-credit-busy` |

Native FD and SharedFd support all three workloads. `rsocket-busy` uses
the cooperative busy-poll driver instead of the blocking rsocket driver.
Both rsocket modes are echo-only and subject to the same MANA exclusions.

For remote TCP echo with a DPDK server, select `dpdk` (busy polling),
`dpdk-interrupt` or `dpdk-adaptive`. All three use the same kernel client as
`tcp`. Use `dpdk-both` for busy-polling DPDK on both endpoints. Multi-queue
clients require NetVSC/MANA on DPDK 25.11.3. All DPDK flavors require
[dedicated data NICs](#azure-dpdk-host-preparation) and are opt-in.
On Azure MANA use `dpdk` or `dpdk-both` with a power-of-two `--threads` count.
Only one and two queues have been verified on hardware.
See [DPDK driver limitations](docs/dpdk.md).

For [remote AF_XDP TCP echo](#xdp-tcp-echo), use `xdp` for a kernel TCP
client or `xdp-both` for XDP on both hosts. Each XDP worker needs one
active MANA VF channel and one available physical core.

Libfabric verbs supports echo only:

| Transport | Shared FD | Shared busy-poll | LocalSet FD | LocalSet busy-poll |
|---|---|---|---|---|
| Read-ring | `fabric` | `fabric-busy` | `fabric-local` | `fabric-local-busy` |
| SEND/RECV | `fabric-send` | `fabric-send-busy` | `fabric-send-local` | `fabric-send-local-busy` |
| Credit-ring | `fabric-credit` | `fabric-credit-busy` | `fabric-credit-local` | `fabric-credit-local-busy` |

Here **shared** means Tokio worker scheduling, not native SharedFd.
`-local` selects one `LocalSet` owner per endpoint and requires `--threads 1`.
Either scheduler works on remote hosts or with `--local` (both processes on
one host). By default both read-ring implementations use 4096-byte
WRITEs and depth 43. Credit-ring limits differ: 4096/7 for rdma-io versus
65536/8 for libfabric. These are end-to-end comparisons.

```sh
just bench collect --flavor rdma,fabric
just bench collect --flavor rdma,rdma-send,rdma-credit
just bench collect --local --device rxe0 --flavor rdma,fabric,fabric-local \
    --threads 1 --payload 64 --connections 1 --in-flight 4
just bench collect --workload grpc,http1 --payload 8192 --connections 1,4
just bench collect --threads 4 --profile full
```

`--flavor`, `--workload`, `--payload`, `--connections` and `--in-flight` take
comma-separated lists. Explicit lists replace defaults. Without `--flavor`,
each workload uses its supported primary flavors. HTTP/1.1 always runs at
depth one. Explicit unsupported combinations fail before running any point.
Override timing with `--warmup`, `--duration` and `--repeats`.

`--threads` is the worker count per endpoint for the entire collection,
default 1. On a DPDK server each worker owns one hardware queue and runs on
a separate physical core. Run each CPU budget separately. Locally the two processes get
disjoint sets of that many physical cores. TCP-only runs use loopback;
mixed runs use the selected RXE interface address. A local RDMA run needs
one active RXE link or an explicit `--device`; no devices are configured.
Local `collect` records `RUST_LOG` from the controller (`error` if unset)
and passes that exact filter to both endpoints. `run` uses `--rust-log`.

Regular exhaustive local RXE reports include worst latency across repeats
and link-wide RNR, retry and out-of-sequence totals (including setup,
warmup and unrelated traffic). For libfabric, the throughput change uses
the native median at the same load, transport and completion mode. Select
both flavors explicitly, e.g. `rdma-credit-busy,fabric-credit-local-busy`.
An absent or excluded native control yields `n/a`, not a different baseline.

### Adaptive native ring sizing

`run` and `collect` default to `--native-ring-sizing matched`. To reproduce
the [December regular collection](docs/bench/archive/rdma-io/azure-mana-rocev2-small/2026-12-22-regular/README.md)
ring settings, select `adaptive` explicitly:

```sh
just bench collect --comparison fd-compare --workload http1 --flavor rdma \
    --connections 64 --payload 64,8192 --native-ring-sizing adaptive --preflight
```

Adaptive native rings use `max(4096, payload + framing)` bytes, with 1024
bytes of framing allowance for gRPC and HTTP/1.1 and none for echo.
Limits above 16384 bytes are rejected. Read-ring depth is
`max(16, 2 * in_flight)`; credit-ring retains its seven-slot window.
The preview and plan show the resolved values. This choice changes neither
libfabric nor the workload grid, timing or polling mode. At HTTP/1.1 depth
one, 64 shared read-ring connections need 1152 receive CQ entries instead
of 2880.

## Dedicated FD vs SharedFd

```sh
just bench collect --comparison fd-compare --profile smoke --workload echo,grpc,http1
just bench collect --comparison fd-compare --flavor rdma-send,rdma-credit \
    --workload grpc --payload 8192 --connections 1,8 --in-flight 4
```

`--comparison fd-compare` selects all three native transports by default.
Here `--flavor` selects transports: naming either FD flavor includes both
modes once. TCP, libfabric, rsocket, busy-poll, `--rate` and two-stage
sampling are not accepted. Regular collections keep their existing defaults.

Each repeat runs dedicated FD then SharedFd at identical settings. If
preflight rules out either mode, both points are excluded with reasons.
The report compares the two medians at each load, not independent peaks.
On SharedFd rows, `throughput_vs_fd_pct` and `cpu_us_per_op_vs_fd_pct`
in the CSV are `100 * (SharedFd / FD - 1)`. Positive throughput and
negative CPU changes are improvements. Baseline rows and changes with
a zero denominator are blank in the CSV and `n/a` in Markdown.

## Peak discovery

`--sampling exhaustive` (default) repeats every eligible load. For a shorter
peak search, select `--sampling two-stage` and at least two repeats:

```sh
just bench collect --profile full --sampling two-stage --dry-run
just bench collect --profile full --sampling two-stage --flavor tcp,rdma,fabric
```

1. After preflight, measure each eligible point once. For each workload,
   payload, worker count and flavor, keep the two loads with the highest
   discovery throughput. Ties keep plan order.
2. If TCP is in the plan, also keep its controls at each selected load's
   exact connections and in-flight depth. Repeat each selected point once
   per remaining pass, including each distinct control only once per pass.
   `--repeats 3` means discovery plus two confirmation passes.

Reports rank each flavor by its best confirmed median throughput. CPU,
latency and RSS are independent medians at that same load. Ratios use
matched TCP, not the independent TCP peak. Explicit flavor filters never
implicitly add TCP. Discovery noise can miss a peak; use exhaustive sampling
when every load needs a median. Before exclusions, the default full echo
grid needs at most 152 samples instead of 288.

## Fixed rates and loaded latency

Use `--rate` for echo or HTTP/1.1. Each positive integer is the **total**
offered requests per second for one client, split evenly across its
connections. The client measures latency from the scheduled issue time,
so delays accumulate when it falls behind. Without `--rate`, the usual
closed-loop collection is unchanged. gRPC and two-stage peak discovery
cannot be combined with `--rate`.

```sh
# Compare client CPU cost at one target across TCP and native RDMA.
just bench collect --profile smoke --workload echo,http1 --connections 2 \
    --flavor tcp,rdma --rate 1000
# Sweep offered load at a fixed per-connection queue capacity.
just bench collect --profile smoke --flavor tcp,rdma,fabric-busy \
    --in-flight 4 --rate 1000,10000,100000
```

Each rate is measured at every eligible load in the selected profile.
Paced echo defaults to a single `--in-flight 64` capacity per connection
instead of the profile's depth sweep. Override it with `--in-flight` to
fit the expected per-connection rate times latency. HTTP/1.1 stays at
depth one. A low capacity can limit achieved throughput.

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

## Hardware preflight

Profile counts above are **before exclusions**. `--dry-run` remains fully
offline. Use `--preflight` to see which points fit the actual hosts without
building, running benchmarks or creating a collection. Remote previews
require prepared hosts with the requested binaries deployed.

```sh
just bench collect --profile smoke --preflight
just bench collect --preflight --flavor rdma,rdma-busy,rdma-shared-fd \
    --connections 1,22,23,45,46,64 --in-flight 1 --payload 64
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
capped at 1,024 entries per direction. For example, the read-ring receive
depth is 43 + 2, so 64 shared connections need 2,880 entries, exceeding a
device limit of 2,048. Memory checks use lower bounds for persistent buffers,
not a prediction of provider overhead or currently free resources.
With local registration, a libfabric read-ring connection needs at least
48 regions: two published regions, 44 notification receives, a READ sample
and one WRITE buffer. More concurrent WRITEs can allocate additional buffers.

The first blocking reason for each excluded point is printed and archived.
No polling mode, device or transport is substituted. If every point is
excluded, collection writes the exclusion report and exits unsuccessfully.
An unexpected runtime failure still stops collection and retains the logs;
it is not converted to a preflight exclusion.

## Debug one load

`just bench run` uses Ansible for a single remote measurement. It defaults
to `rdma` echo and smoke timing (1 s warmup, 3 s measured). Choose one
value per load option, including `--rate` if pacing. Use `collect` for
sweeps and repeats; its remote runner remains direct SSH.

```sh
just bench run --flavor rdma-shared-fd --workload grpc --connections 4 \
    --rust-log 'info,rdma_io=debug' --save-logs
just bench run --flavor fabric-busy --preflight
just bench run --runner ssh --flavor tcp --workload http1 --rate 1000
just bench run --local --flavor tcp --dry-run
```

The same preflight, explicit provider selection, result checks and offline
reports apply. `--rust-log` sets `RUST_LOG` on both endpoints (default
`info`); the plan records the filter and runner. `--save-logs` keeps both
logs on success. Failed runs preserve available diagnostics regardless of
that flag. Verbose tracing can distort measurements.

Ansible waits for the listening log message without consuming a connection.
It requests graceful shutdown for native servers and waits for libfabric
to finish its connection cohort. The playbook enables SSH pipelining to
fit libfabric's five-second accept timeout. A slow controller link can
still miss that window; `--runner ssh` runs the same load directly.
If the controller disconnects, Ansible jobs are bounded by remote timeouts;
direct SSH supervisors cancel on stdin EOF.

## Two-host SSH

Without `--local`, collection uses prepared Linux hosts `vm1` (server) and
`vm2` (client). Provide an Ansible inventory, noninteractive OpenSSH,
Python 3.10+ and Linux `pidfd_open` on the hosts. The controller needs
`ansible-core`. Set `ansible_host` for SSH, `data_ip` for TCP, DPDK and XDP,
and `rdma_ip` for RDMA, libfabric and rsocket. With just one private address
all flavors use it; with neither the runner uses `ansible_host`. Allow
port 50051 between the hosts. Reports distinguish different server addresses,
which can belong to the same interface in a custom inventory.

```sh
export ANSIBLE_INVENTORY=/absolute/path/to/inventory
just deploy
just bench collect --profile smoke
just bench collect --flavor fabric --server-device rxe0 --client-device rxe0
```

The default inventory is `build/inventory.json`. `--inventory` overrides it
for `run` and `collect`. `just deploy` builds locally, installs runtime packages on
the Ubuntu VMs with Ansible privilege escalation, copies role-specific
binaries to `~/bin`, and sets up a self-signed test certificate. The private
key stays on `vm1`. Use hosts compatible with the controller's binaries.
Deployment does not provision VMs or configure RDMA. For libfabric, the
per-role device flags override inventory `libfabric_device`. Otherwise the
planner matches the server address and client route to active RDMA links.
DPDK endpoints pin their own workers. XDP affinity is optional; neither
runner changes NIC interrupt affinity.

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
just bench collect --profile smoke --preflight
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
and leaves kernel drivers bound. `just prepare-dpdk` prepares only `vm1`;
`just prepare-dpdk-both` prepares both VMs for `dpdk-both`. Each prepared VM
gets DPDK 25.11 and a reservation of 1024 free 2 MiB hugepages by default
(2 GiB **per VM**; set `dpdk_hugepages` in inventory to adjust). Rerun after
reboot. Preparation does not start a poll mode driver.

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
just bench collect --profile smoke --flavor tcp,xdp,xdp-both --preflight
just bench run --flavor xdp
just bench collect --profile smoke --flavor tcp,xdp,xdp-both \
    --connections 16 --in-flight 4 --threads 1
just bench collect --profile smoke --flavor xdp,xdp-both \
    --connections 16,64,120 --in-flight 4 --threads 2 --xdp-cores 0,1 --preflight
# On a prepared combined pair with DPDK, RDMA and the MANA backport deployed:
just bench collect --profile smoke --flavor dpdk-both,xdp-both,rdma-busy,rdma-credit-busy,rdma,rdma-credit \
    --threads 2 --xdp-cores 0,1 --connections 16,64,120 --payload 64 --in-flight 4 \
    --warmup 1 --duration 4 --repeats 3 --mana-rearm-fix
```

Each XDP worker owns one RX/TX queue. By default Linux schedules the workers.
`--xdp-cores` pins them to distinct logical CPU IDs in queue order, using the
same list on every XDP endpoint. For example, `--xdp-cores 1,0` runs queue 0
on CPU 1 and queue 1 on CPU 0. This does not pin the kernel client of `xdp`
or change other flavors. Check the local IRQ mapping in `/proc/interrupts`
before choosing CPUs; a queue ID is not necessarily a CPU ID.

The [XDP stack](xdp-net/README.md) uses native driver attachment (no generic
fallback), AF_XDP **copy mode**, busy polling and 64 KiB TCP buffers.
Each XDP endpoint uses 256 descriptors per ring and 512 frames per direction.
The endpoint logs record the configured capacities and kernel RX drops, full
rings, fill starvation and invalid descriptors at shutdown. These are packet
counters for the entire run, not request errors during the measurement window.
`xdp-both` shares the DPDK client's measurement and pacing code. It divides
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
it after native attachment. `xdp-both` selects client ports using the reverse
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
for the existing kernel TCP client and control server. The DPDK pair uses
the production DPDK crates, not the upstream HTTP benchmarks.

Use a dedicated VM pair. On MANA each DPDK endpoint's secondary NIC is unavailable
to Linux during its sample. See [driver limitations, NIC handoff and
manual debugging](docs/dpdk.md) before running on hardware.

```sh
just test-dpdk       # optional virtual ring test; no PCI, hugepages or root required
just deploy-dpdk     # controller build and role-specific Ansible deployment
just bench collect --profile smoke --flavor tcp,dpdk --preflight
just bench run --flavor dpdk
just bench collect --profile standard --threads 1 --flavor tcp,dpdk

# Optional: use the DPDK client as well as the kernel client control.
just prepare-dpdk-both
just deploy-dpdk-both
just bench collect --profile smoke --threads 1 --flavor tcp,dpdk,dpdk-both \
    --connections 16 --in-flight 4 --duration 4 --repeats 3
# Two queues on the qualified NetVSC/MANA pair:
just bench collect --profile smoke --threads 2 --flavor tcp,dpdk,dpdk-both,rdma-busy \
    --connections 16 --in-flight 4 --duration 4 --repeats 3 --mana-rearm-fix
```

`just deploy-dpdk` installs the TCP control pair and places the DPDK server,
supervisor and NIC checks in the root-owned `/usr/local/libexec/net-bench` on `vm1`.
`just deploy-dpdk-both` also installs the DPDK client and helpers on `vm2`.
Both deployment builds use `build/target/release` even if `CARGO_TARGET_DIR` is set.
The login must already have noninteractive sudo access for the installed
supervisor on each DPDK host. Deployment does not change sudo policy.
Kernel TCP clients still run unprivileged. For libfabric comparisons on a
`combined` pair also run `just deploy`.

`run` and `collect` use the private data address for both server types.
Both echo servers disable Nagle's algorithm on accepted TCP connections so
small pipelined replies need not wait for earlier acknowledgments.
The DPDK server polls continuously unless you choose an interrupt or adaptive
flavor. Adaptive polling arms interrupts after 64 idle turns. The archive
records the poll mode, CPUs, VF and DPDK revision for the selected endpoints.
CPU and RSS metrics remain client-side. `dpdk-both` uses the shared stream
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

The pinned [libfabric-io](libfabric-io/README.md) supports preposted RC
ring notifications on libfabric 2.1. On Ubuntu 26.04 with
`ibverbs-providers 61.0-2ubuntu3`, a separate MANA CQ rearm bug can stall
libfabric FD polling. Start with these system-provider checks after
`just deploy`. Use the verbs domain reported by `fi_info -p verbs -t FI_EP_MSG`
on each VM if selecting domains explicitly. On this provider version,
preflight excludes libfabric FD without the backport and
[rsocket](https://github.com/youyuanwu/rust-rdma-io/issues/116) even with
the backport. These are compatibility exclusions, not queue limits.

```sh
just bench collect --profile smoke --workload grpc,http1 \
    --flavor tcp,rdma,rdma-send,rdma-credit,rdma-shared-fd --payload 64,8192
just bench collect --profile smoke --payload 64,8192 \
    --flavor tcp,rdma,rdma-send,rdma-credit,rdma-shared-fd,rdma-busy,fabric-busy,fabric-send-busy \
    --server-device roceP30832p0s0 --client-device roceP30832p0s0
```

For FD comparisons on these guests, optionally build and stage the
[upstream rearm fix](https://github.com/linux-rdma/rdma-core/commit/2e9811b6e7feaa33db8b65ca652a6cbccbe7ce11).
The controller needs a compatible Ubuntu build environment (`build-essential`,
`cmake`, `dpkg-dev`, `patch`, `pkg-config`, `libnl-3-dev`, `libnl-route-3-dev`,
`libudev-dev` and `python3-dev`). The build verifies the Ubuntu source and
patch checksums and builds only the MANA target. Both VMs must have
`libibverbs1` and `ibverbs-providers` version `61.0-2ubuntu3` and `ibv_devices`.

```sh
just deploy-mana-fix
just bench collect --profile smoke --payload 64,8192 --mana-rearm-fix \
    --flavor fabric,fabric-send,fabric-credit,fabric-local \
    --server-device roceP30832p0s0 --client-device roceP30832p0s0
```

Staging copies a private provider to `~/bin` without replacing system
packages. Only `--mana-rearm-fix` selects it, for every non-TCP SSH endpoint
in that collection. Repeat the flag on resume. The report labels these
results separately from stock runs. There is no polling or transport fallback.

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
- `shortlist.json` (two-stage only): zero-based eligible point indices
  selected after discovery. Resume and reporting verify the selection
  against the archived first pass.
- `summary.csv` and `report.md`: one median per confirmed flavor and load.
  In two-stage mode the CSV also includes discovery-only rows, with
  `stage` and `samples` distinguishing them from confirmed medians.
  The Markdown report lists excluded points separately.
  CPU and RSS are client-side. Local RXE counters in JSON are link-wide.

To resume, repeat the same collection command with `--resume <directory>`.
The collector checks the plan, revisions, environment and hashes and
revalidates existing samples. `just bench report <directory>` regenerates
both reports offline from the archived plan and samples, without querying
the current machines.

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
