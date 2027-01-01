# Deployment and hardware setup

For a local TCP or RXE run, skip deployment and follow the
[quick start](running.md#tcp-quick-start). For remote runs, build on a
[compatible Linux controller](development.md#build-prerequisites).

- **Existing hosts:** Configure [SSH and inventory](#two-host-ssh), deploy
  the endpoints, then run [hardware preflight](usage.md#hardware-preflight).
- **New Azure pair:** Choose a [deployment profile](#azure-deployment-profiles)
  before provisioning. See [Guest RDMA](#azure-boost-guest-rdma) and
  [MANA smoke checks](#azure-mana-smoke-checks) for verbs workloads.
- **Userspace TCP:** Read the [DPDK](#dpdk-tcp-echo) or [AF_XDP](#xdp-tcp-echo)
  requirements first. Both temporarily remove the data NICs from Linux.
  Keep SSH on a separate management NIC.

## Two-host SSH

Without `--local`, `run`, `collect`, `sweep` and `peak` use prepared Linux hosts `vm1` (server) and
`vm2` (client). Provide an Ansible inventory, noninteractive OpenSSH,
Python 3.10+ and Linux `pidfd_open` on the hosts. The controller needs
`ansible-core` for inventory and hardware discovery, not sample execution.
Remove `--runner ansible` from older commands. Set `ansible_host` for SSH,
`data_ip` for TCP, QUIC, DPDK and XDP,
and `rdma_ip` for native RDMA, rsocket and libfabric. With just one private address
all flavors use it; with neither the runner uses `ansible_host`. Allow
port 50051 between the hosts, including UDP for all HTTP/3 flavors. Reports distinguish different server addresses,
which can belong to the same interface in a custom inventory.

```sh
export ANSIBLE_INVENTORY=/absolute/path/to/inventory
just deploy
just bench collect --profile smoke --flavor tcp,rdma-read,fabric-read,rsocket
just bench collect --flavor fabric-read --server-device rxe0 --client-device rxe0
```

The default inventory is `build/inventory.json`. `--inventory` overrides it
for `run`, `collect`, `sweep` and `peak`. `just deploy` builds locally, installs runtime packages on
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

**Redeploy both endpoints before collecting new samples.** The runners now
require structured server events and versioned client results. Run `just deploy`
for TCP, HTTP/3, RDMA, rsocket and libfabric, `just deploy-dpdk` for DPDK, or `just deploy-xdp`
for XDP. Existing archives remain readable without redeployment.

`just deploy` includes all four HTTP/3 providers. Install the
[HTTP/3 build dependencies](development.md#http3-providers) on the controller
and configure Microsoft's Ubuntu apt feed on both VMs first. Deployment
installs `libmsquic` and checks that both endpoints accept all four transports.
Use `--flavor` to choose providers at benchmark time.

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

## Azure deployment profiles

The [Azure template](../infra/azure/main.bicep) provisions two Ubuntu 26.04 VMs.
Choose the same profile for `azure-validate`, `azure-deploy` and
`inventory-refresh`. The profile defaults to `rdma` and supplies the default
`AZURE_NAME_PREFIX`. Use a new dedicated resource group for each pair; do not
change the profile of an existing deployment.

| Profile | NICs per VM | Benchmark network | Guest RDMA |
|---|---:|---|---|
| `rdma` | 1 | Primary private IP | Primary NIC |
| `dpdk` | 2 | Private secondary NIC | Disabled |
| `combined` | 2 | Primary private IP for RDMA; secondary for TCP/QUIC/DPDK/XDP | Primary NIC |

Both dual-NIC profiles require VM sizes supporting two accelerated NICs.
`combined` also requires Guest RDMA support. The primary NIC carries SSH on
`10.0.1.0/24` via its public IP; the secondary NIC has no public IP and uses
`10.0.2.0/24`. The separate subnets let the kernel route TCP over the data NIC.
On Linux 7.0 the MANA driver exposes RDMA-CM only on port 1, even when
port 2 reports an active RoCE link. Combined deployments use different NICs;
the report records the distinct address selection.

### Availability zones and proximity placement

The optional second argument to `azure-validate` and `azure-deploy` selects
placement independently of the NIC profile. Use the same arguments and
environment for both commands.

| Preset | Server / client zones | Shared PPG |
|---|---|---|
| `auto` (default) | Infer from `AZURE_SERVER_ZONE` and `AZURE_CLIENT_ZONE`; neither means regional, one sets both | Follows the resolved placement |
| `regional` | Both unset; no zone guarantee | Optional (`AZURE_PPG=true`) |
| `same-zone` | Both in zone 1 by default; either variable sets the common zone | Always |
| `cross-zone` | Server 1, client 2 by default; overrides must be distinct | Never |

A single zone can span multiple datacenters. Same-zone pairs always use one
[proximity placement group](https://learn.microsoft.com/azure/virtual-machines/co-location),
even with `AZURE_PPG=false`. The group requests both VM sizes in one
datacenter but does not reserve capacity. Cross-zone rejects `AZURE_PPG=true`.
Each VM's management public IP follows its zone.

For example, after setting the group, location, SSH source and VM size:

```sh
just azure-validate combined same-zone
AZURE_SERVER_ZONE=3 AZURE_CLIENT_ZONE=2 just azure-validate combined cross-zone
```

Choose logical zones `1`, `2` or `3` supported by the region and each VM
size. Use a new pair to change placement, not an in-place redeployment.
The template tags resources with `workload`, `profile`, `topology` and `ppg`.
Deployment outputs include the profile, topology, PPG ID (if any) and each
endpoint's role, name, region, zone and size. To inspect placement directly:

```sh
az vm list -g "$AZURE_RESOURCE_GROUP" \
    --query '[].{VM:name,Region:location,Zone:zones[0],PPG:proximityPlacementGroup.id}' -o table
```

### Azure Boost Guest RDMA

For a new pair, install the Azure CLI with Bicep, sign in with `az login`,
verify `az account show`, and check regional [Guest RDMA size support](https://learn.microsoft.com/azure/virtual-network/guest-rdma)
and quota. Use a dedicated resource group. The [template](../infra/azure/main.bicep)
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

For `rdma`, the [generator](../infra/azure/inventory.py) checks that `<prefix>-nic-0` and
`-nic-1` are attached to the matching VMs, both NIC flags are enabled, and
each has one IP configuration. It maps VM 0 to `vm1` (server) and VM 1 to
`vm2` (client), using the attached public IP for SSH and the private IP
for benchmarks. It replaces the ignored inventory only after both checks
succeed. Refresh after changing hosts or upgrading an old inventory.
`ANSIBLE_INVENTORY` still overrides
the generated file for deployment, preparation, testing and benchmarks.

Inventory refresh discovers actual VM placement rather than trusting tags.
For a shared PPG the controller must have permission to read its colocation
status. Both refresh and benchmark discovery require `Aligned`; unknown or
misaligned status, mismatched groups and same-zone VMs without a PPG fail
the check. Keep the controller signed in to the same Azure subscription.
Discovery also measures [private-path RTT](usage.md#hardware-preflight).
Custom inventories without Azure placement metadata skip these checks.

`prepare-rdma` requires privilege escalation and hardware RDMA, not RXE.
It raises the login's locked-memory limit to one eighth of RAM if lower,
reconnects and verifies the effective allowance and active route device.
This avoids exhausting Ubuntu's default 8 MiB during queue setup. Neither
preparation nor testing reboots the VMs.

### Azure MANA smoke checks

**Known issue:** repeated native RDMA runs can reach `ESTABLISHED` and
then fail during ring setup with WC 12 (`vendor_err=0x1c6`). Three traced
failures followed recent reuse of the client's RDMA-CM source port.
See [MANA port reuse: symptoms, counters and mitigation status](bench/azure-mana-f2als-v7/investigations/setup-retries.md).
The compatibility libraries below do not prevent this failure.

`just prepare-rdma` checks both hosts for MANA and the affected Ubuntu
26.04 `ibverbs-providers` version `61.0-2ubuntu3`. `just deploy` repeats
that check. Only affected pairs require the following private libraries,
built once on the controller and verified on both hosts during deployment:

- A private MANA provider with the [upstream CQ rearm fix](https://github.com/linux-rdma/rdma-core/commit/2e9811b6e7feaa33db8b65ca652a6cbccbe7ce11).
- A [patched librdmacm](../infra/mana_rsocket.patch) for rsocket only. It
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
    --flavor tcp,rdma-read,rdma-send,rdma-read-fd --payload 64,8192
just bench sweep --profile smoke --payload 64,8192 --flavor fabric-read,fabric-send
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

[DPDK preparation](../infra/ansible/prepare_dpdk.yml) requires both private IPs
to be configured in each guest. It verifies the data MAC and peer route on
both VMs, identifies each DPDK endpoint's MANA or mlx5 VF and queue count,
and leaves kernel drivers bound. `just prepare-dpdk` prepares both VMs. Each VM
gets DPDK 25.11. Preparation and preflight require at least 128 free
2 MiB hugepages by default (256 MiB **per VM**). Set `dpdk_hugepages` in
inventory to override the minimum. Preparation grows the pool if needed
but never shrinks an existing reservation. Rerun after reboot. Preparation
does not start a poll mode driver.

## DPDK TCP echo

Build on a Linux controller matching the server's architecture and DPDK packages.
On Ubuntu 26.04 with updates, install `libdpdk-dev`, `libjitterentropy3-dev`,
`pkgconf` and `libclang-dev` as described in [dpdk-net](../dpdk-net/README.md).
For MANA the controller SDK must include both `net/mana` and `net/netvsc`
with their PCI and VMBus drivers. The guest needs `uio_hv_generic`.
The controller also needs the [RDMA build dependencies](../rdma-io/README.md)
for the separate `tcp` control pair. The DPDK pair uses the production DPDK crates.

Use a dedicated VM pair. On MANA each DPDK endpoint's secondary NIC is unavailable
to Linux during its sample. See [driver limitations, NIC handoff and
manual debugging](dpdk.md) before running on hardware.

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

For `h3-quinn-dpdk`, redeploy both DPDK endpoints with `just deploy-dpdk`.
This flavor now uses adaptive RX polling on both hosts and requires DPDK
25.11.3 on MANA. Earlier busy-poll archives retain their original polling mode.
Allow private UDP traffic from client port 50052 to server port 50051 and
the return traffic. Each host needs two physical cores but only one NIC
queue. To compare with `h3-quinn` also deploy the kernel UDP endpoints
with `just deploy`. Check the placement before running:

```sh
just bench run --workload grpc --flavor h3-quinn-dpdk --threads 2 --preflight
```

On dedicated MANA hosts, `--dpdk-compact` opts into [conditional memory
compaction](dpdk.md#conditional-memory-compaction) before each NIC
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
this uses the [VF interrupt source](dpdk.md#azure-mana) with DPDK 25.11.3.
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

## XDP TCP echo

**Do not run XDP on MANA kernels affected by
[#15](https://github.com/youyuanwu/net-bench/issues/15).** The
[Azure MANA guide](bench/azure-mana-f2als-v7/README.md#af_xdp-kernel-warning)
describes the kernel warning and excluded configurations.

Use a dedicated Azure MANA pair with a `dpdk` or `combined` inventory.
No DPDK preparation, hugepages or driver rebinding is required. On the Linux
controller install `build-essential`, `pkg-config`, `clang`, `libclang-dev`,
`m4`, `libelf-dev`, `zlib1g-dev` and the [RDMA build dependencies](../rdma-io/README.md)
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
just bench sweep --profile smoke --flavor dpdk,xdp,rdma-read-busy,rdma-send-busy,rdma-read-fd,rdma-send-fd \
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

All three flavors use the [XDP stack](../xdp-net/README.md) with native driver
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
