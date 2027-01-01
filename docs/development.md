# Development

The [Python CLI](../bench/cli.py) plans runs and builds reports. The
[core](../Cargo.toml) and [HTTP/3](../h3/Cargo.toml) Rust workspaces provide
five client/server pairs that share workloads and measurement code.
For running a benchmark rather than building
the individual crates, see the [quick start](running.md#tcp-quick-start).

## Build prerequisites

Use Linux, Git, Python 3.10+ and Rust via rustup. Install `just` for the
repository recipes, or replace `just bench` with `python3 bench/cli.py`.
Previews, local execution and offline reports need no Python packages.

For **TCP, native RDMA and rsocket**, the Ubuntu packages are:

```sh
sudo apt install build-essential pkg-config libclang-dev libibverbs-dev \
    librdmacm-dev rdma-core protobuf-compiler libssl-dev util-linux
```

All endpoint builds require `protoc` and OpenSSL development headers.
Local runs use `taskset` from `util-linux` and need two physical cores per
configured worker, one for each endpoint. TLS runs also use `openssl`.

- **HTTP/3:** Install `build-essential`, `cmake`, `libclang-dev` and `pkg-config`
  in addition to `protobuf-compiler` and `libssl-dev`. Kernel UDP HTTP/3 runs require
  [MsQuic](#http3-providers), but no RDMA libraries.
- **RXE:** Install `iproute2` for `rdma` and `ip`, and `ibverbs-utils` for
  `ibv_devinfo`. Configure an active software RDMA link before running.
  See [rdma-io](../rdma-io/README.md).
- **Libfabric:** Install `libfabric-dev` and `libfabric-bin` for `fi_info`.
  See [libfabric-io](../libfabric-io/README.md).
- **DPDK and AF_XDP:** See the [DPDK SDK](deployment.md#dpdk-tcp-echo)
  and [XDP build tools](deployment.md#xdp-tcp-echo).

## Build and test

Run these recipes from the repository root:

```sh
just init    # git submodule update --init --recursive
just test    # offline Python tests, including SSH supervisor process tests
just build   # RDMA, libfabric and HTTP/3 release binaries
```

`just build` builds the RDMA, libfabric and HTTP/3 pairs under `build/target/release`.
`just build-dpdk` and `just build-xdp` build the DPDK and AF_XDP pairs respectively.
Both workspaces use the [same target directory](../.cargo/config.toml) but
resolve dependencies independently with [Cargo.lock](../Cargo.lock) and
[h3/Cargo.lock](../h3/Cargo.lock).
Local collection builds only the required pairs, except `ab`, which uses
prebuilt binaries.

Local builds with rustup and CI use the Rust version pinned in
[rust-toolchain.toml](../rust-toolchain.toml).

[CI](../.github/workflows/ci.yml) builds and lints each workspace in its own
Ubuntu 26.04 job with a separate cache. The core job runs shared echo and TLS
gRPC, DPDK virtual-ring and XDP tests plus a TCP loopback smoke test. The
HTTP/3 job installs MsQuic and smoke-tests all four providers on loopback.
Neither job needs a physical NIC or hugepages.

The core workspace uses Quinn for DPDK but does not enable Quiche or MsQuic.
Keeping the all-provider binaries in a separate workspace prevents Cargo
from enabling Quiche's BoringSSL in DPDK endpoints that link system OpenSSL.
Run the following from the repository root for both workspaces:

```sh
cargo build --locked --release -j 2 --workspace
cargo build --locked --release -j 2 --workspace --manifest-path h3/Cargo.toml
cargo test --locked --release -j 2 --workspace
cargo test --locked --release -j 2 --workspace --manifest-path h3/Cargo.toml
```

For benchmark measurements, build one package at a time. Only the selected
backend needs its native development libraries.

```sh
cargo build --locked --release -j 2 -p rdma-io-bench
cargo build --locked --release -j 2 -p libfabric-io-bench
cargo build --locked --release -j 2 --manifest-path h3/Cargo.toml -p h3-io-bench
cargo build --locked --release -j 2 -p dpdk-net-bench
cargo build --locked --release -j 2 -p xdp-net-bench
```

### HTTP/3 providers

Every `h3-io-bench` build includes Quinn, MsQuic, s2n-quic and Quiche in the same
client/server pair. Use `--flavor` at runtime to select the providers to measure.
Quiche builds BoringSSL and needs CMake, a C++ compiler and libclang.
The separate `dpdk-net-bench` build includes `h3-quinn-dpdk` without requiring
MsQuic. Both pairs share [HTTP/3 setup and connection checks](../crates/h3-common).

Install Microsoft's `libmsquic` package on the build and execution hosts.
CI reuses the runner's Microsoft Ubuntu 26.04 production feed if enabled;
otherwise it verifies and installs the repository bootstrap package.
On Ubuntu 24.04 or 26.04 amd64, register the Microsoft apt repository once
if it isn't already configured, then install the version used in CI:

```sh
. /etc/os-release
curl -fsSL "https://packages.microsoft.com/config/ubuntu/$VERSION_ID/packages-microsoft-prod.deb" \
    -o packages-microsoft-prod.deb
sudo dpkg -i packages-microsoft-prod.deb
rm packages-microsoft-prod.deb
sudo apt-get update
sudo apt-get install libmsquic=2.5.8
```

On the build host only, if the package provides just the versioned library,
give the linker an unversioned name in a local directory:

```sh
mkdir -p build/msquic/lib
ln -sf /usr/lib/x86_64-linux-gnu/libmsquic.so.2 build/msquic/lib/libmsquic.so
export LIBRARY_PATH="$PWD/build/msquic/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
```

For an extracted SDK, include the directory containing `libmsquic.so.2`
in `LD_LIBRARY_PATH` too. Quiche clients require `SSL_CERT_FILE` to match `--cert`;
the local runner and SSH supervisor set it for the client process.
When invoking either MsQuic binary directly, supply `--app-cpus` and
`--quic-cpus` as comma-separated logical CPU IDs. The sets must be identical
or disjoint and their union must contain `--threads` CPUs. The controller
[selects and supplies these masks](usage.md#msquic-cpu-budgets) automatically.

```sh
just bench sweep --local --profile smoke --workload grpc \
    --flavor tcp,h3-quinn,h3-msquic,h3-s2n,h3-quiche --in-flight 1,32
```

## Rust endpoints

- [rdma-bench](../crates/rdma-bench) builds `rdma-bench-{client,server}` for
  native RDMA, TCP and rsocket.
- [libfabric-bench](../crates/libfabric-bench) builds `libfabric-bench-{client,server}`
  for verbs streams with shared Tokio scheduling.
- [h3-bench](../h3/h3-bench) builds `h3-bench-{client,server}` for
  unary gRPC over HTTP/3 using all four providers.
- [dpdk-bench](../crates/dpdk-bench) builds `dpdk-bench-{client,server}` for
  userspace TCP and Quinn over DPDK.
- [xdp-bench](../crates/xdp-bench) builds `xdp-bench-{client,server}` for
  userspace TCP over AF_XDP.
- [bench-common](../crates/bench-common) shares the stream echo and TLS gRPC loops, request
  schedule, [measurement aggregation](../crates/bench-common/src/measurement/aggregate.rs),
  [client CPU/RSS sampler](../crates/bench-common/src/measurement/resources.rs), pacing and report arguments,
  [result format](../crates/bench-common/src/report.rs) and
  [server lifecycle events](../crates/bench-common/src/lifecycle.rs).

Workloads decide which completions fall inside the measurement window.
Each client task records latency and errors locally. Aggregation groups
multiplexed RPC slots by connection and merges histograms before computing
percentiles. Queue-local workers contribute to one process-wide CPU/RSS
sample. The [client measurement](../crates/bench-common/src/measurement.rs)
reports run totals by default. [Echo diagnostics](usage.md#echo-diagnostics)
optionally retain per-connection statistics.

The endpoint sources were imported from the MIT-licensed
[RDMA](https://github.com/youyuanwu/rust-rdma-io/tree/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/rdma-io-bench)
and [libfabric](https://github.com/youyuanwu/rust-libfabric-io/tree/9fc09d8aca1aa96907c58a82be426f9d84941a89/libfabric-io-bench)
benchmarks. Updating a submodule now updates its library, not the workload.
Redeploy after changing endpoints, their workspace lockfile or library pins.

## Endpoint lifecycle and results

Both runners wait for a `ready` event without consuming a connection.
Local servers bind port zero and report the assigned port directly. The
runner requests graceful shutdown for native servers and waits for
libfabric to finish its connection cohort. A slow controller link can still
miss libfabric's five-second accept timeout. Remote supervisors cancel on
stdin EOF and enforce deadlines if the controller disconnects.

With `--report json`, every client writes one JSON object to stdout.
`result_version: 1` identifies the client result format, independently of the
plan schema. Results include `backend`, `mode`, `transport`, `connections`,
`threads`, `in_flight`, measurement fields and applicable transport metadata.

Server stdout is a JSON Lines stream saved as `server.events.log`. For example:

```jsonl
{"event":"ready","backend":"tcp","address":"127.0.0.1:50051"}
{"event":"shutdown","status":"ok"}
```

The [runner](../bench/lifecycle.py) checks the backend and bound address before
starting the client. A successful sample requires the shutdown event, clean
process exits and successful NIC restoration where applicable. Human-readable
diagnostics remain on stderr in `server.log` and `client.log`.

## Controller and archive layout

Internally, the [planner](../bench/grid.py) creates immutable [settings and
benchmark points](../bench/model.py). Discovery produces resolved copies with
per-endpoint bindings. The models' `archive()` methods preserve the flat JSON
fields used for reports and exact resume checks.

The [scheduler](../bench/experiment/schedule.py) assigns each trial a point
position, repeat number and optional stage prefix. The
[executor](../bench/experiment/execute.py) uses that identity to revalidate
existing results on resume, then runs missing trials in schedule order.
The [peak search policy](../bench/experiment/peak.py) selects each stage from
validated results, using the same ranking rules during collection and
offline replay. Peak filenames use the position within the selected
stage, not the index in the full grid.

The [archive writer](../bench/archive/writer.py) stages each attempt and
publishes it only after [validation](../bench/archive/validation.py).
Resume and offline replay use the same [archive reader](../bench/archive/reader.py).
The [aggregation](../bench/report/aggregate.py) and
[baseline comparison](../bench/report/comparison.py) modules compute rows
from validated samples. The [renderer](../bench/report/render.py) writes
CSV and Markdown for collections, comparisons and peak searches.

The [backend registry](../bench/backends/__init__.py) maps each backend to an
adapter. The [TCP and common endpoint code](../bench/backends/base.py),
[verbs adapters](../bench/backends/verbs.py) and [NIC adapters](../bench/backends/nic.py)
own workload support, device selection, capacity checks and endpoint arguments.
Local and SSH execution use the same endpoint specifications.
The remote supervisor still selects installed binaries and owns NIC recovery.
