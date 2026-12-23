# net-bench

Compare network transports under the same load. Pick a **flavor** rather than
combining backend, provider, polling and threading flags. The collector owns
planning, execution and reports. The two Git submodules supply independent
Rust benchmark binaries; TCP and rsocket use the `rdma-io` benchmark binary.

## Quick start

Use Linux, Python 3.10+, Git and `just`. For local runs or deployment, install
Rust and the build dependencies listed in [rdma-io](rdma-io/README.md) and
[libfabric-io](libfabric-io/README.md). Local runs use `taskset`, `openssl`
for TLS, and `rdma` and `ip` from iproute2 for RXE. The Python CLI needs only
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
`rdma-busy`, `fabric-send`, `fabric-credit`, `fabric-local` and `fabric-busy`.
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
per-role device flags override inventory `libfabric_device`, otherwise a
single detected device is required. SSH does not change host CPU affinity.

## Results

Each timestamped directory under `build/bench` (or `--output`) contains:

- `plan.json`: resolved points, CPU budget and controller checkout revisions.
- `environment.json`: host details, device information and actual binary
  hashes. On SSH these identify the deployed binaries; redeploy after updates.
- `results/` and `logs/`: validated per-repeat JSON and endpoint logs.
  Failed attempts go to `failures/` and never enter a median.
- `summary.csv` and `report.md`: one median per flavor and matched load.
  CPU and RSS are client-side. Local RXE counters in JSON are link-wide.

To resume, repeat the same collection command with `--resume <directory>`.
The collector checks the plan, revisions, environment and hashes and
revalidates existing samples. `just bench report <directory>` regenerates
both reports offline from the archived plan and samples, without querying
the current machines.
