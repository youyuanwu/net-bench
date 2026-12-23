# net-bench

Compare network transports under the same load. Pick a **flavor** rather than
combining backend, provider, polling and threading flags. The collector owns
planning, execution and reports. The two Git submodules supply independent
Rust benchmark binaries; TCP and rsocket use the `rdma-io` benchmark binary.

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
`just build` builds both release pairs with their own locked Cargo workspaces.
Local collection builds only the required pairs under `build/target/release`.
`just test` runs the offline tests, including SSH supervisor process tests.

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

The opt-in experiments are `rdma-send`, `rdma-credit`, `rdma-shared-fd`,
`rdma-busy`, `fabric-send`, `fabric-send-busy`, `fabric-credit`, `fabric-local`
and `fabric-busy`.
`fabric-local` runs on one `LocalSet` owner. Busy polling is echo-only.
The other RDMA experiments support all three workloads. The pinned libfabric
benchmark measures echo only. Both read-ring implementations use 4096-byte
WRITEs and depth 43. Credit-ring limits differ: 4096/7 for rdma-io versus
65536/8 for libfabric. These are end-to-end comparisons.

```sh
just bench collect --flavor rdma,fabric
just bench collect --flavor rdma,rdma-send,rdma-credit
just bench collect --local --flavor fabric,fabric-local --threads 1
just bench collect --workload grpc,http1 --payload 8192 --connections 1,4
just bench collect --threads 4 --profile full
```

`--flavor`, `--workload`, `--payload`, `--connections` and `--in-flight` take
comma-separated lists. Explicit lists replace defaults. Without `--flavor`,
each workload uses its supported primary flavors. HTTP/1.1 always runs at
depth one. Explicit unsupported combinations fail before running any point.
Override timing with `--warmup`, `--duration` and `--repeats`.

`--threads` is one Tokio worker count per endpoint for the entire collection,
default 1. Run each CPU budget separately. Locally the two processes get
disjoint sets of that many physical cores. TCP-only runs use loopback;
mixed runs use the selected RXE interface address. A local RDMA run needs
one active RXE link or an explicit `--device`; no devices are configured.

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
TCP-only plans do not probe RDMA limits.

Native dedicated FD uses one CQ pair per connection. Shared FD and busy
polling reserve the aggregate depth in one pair; busy polling is also
capped at 1,024 entries per direction. For example, the read-ring receive
depth is 43 + 2, so 64 shared connections need 2,880 entries, exceeding a
device limit of 2,048. Memory checks use lower bounds for persistent buffers,
not a prediction of provider overhead or currently free resources.

The first blocking reason for each excluded point is printed and archived.
No polling mode, device or transport is substituted. If every point is
excluded, collection writes the exclusion report and exits unsuccessfully.
An unexpected runtime failure still stops collection and retains the logs;
it is not converted to a preflight exclusion.

## Two-host SSH

Without `--local`, collection uses prepared Linux hosts `vm1` (server) and
`vm2` (client). Provide an Ansible inventory, noninteractive OpenSSH,
Python 3.10+ and Linux `pidfd_open` on the hosts. The controller needs
`ansible-core`. Set `ansible_host` for each VM, and optionally `rdma_ip`
for the private server address. Allow port 50051 between them.

```sh
export ANSIBLE_INVENTORY=/absolute/path/to/inventory
just deploy
just bench collect --profile smoke
just bench collect --flavor fabric --server-device rxe0 --client-device rxe0
```

The default inventory is `build/inventory.json`. `--inventory` overrides it
for collection. `just deploy` builds locally, installs runtime packages on
the Ubuntu VMs with Ansible privilege escalation, copies role-specific
binaries to `~/bin`, and sets up a self-signed test certificate. The private
key stays on `vm1`. Use hosts compatible with the controller's binaries.
Deployment does not provision VMs or configure RDMA. For libfabric, the
per-role device flags override inventory `libfabric_device`. Otherwise the
planner matches the server address and client route to active RDMA links.
SSH does not change host CPU affinity.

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
- `results/` and `logs/`: validated per-repeat JSON and endpoint logs.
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
