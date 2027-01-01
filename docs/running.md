# Running benchmarks

Run commands from the repository root. If you have `just`, you can use
`just bench` in place of `python3 bench/cli.py` in any example.

## TCP quick start

Preview a TCP loopback test with Python 3.10+. This uses only the standard
library. It does not build binaries, probe devices or contact remote hosts.

```sh
python3 bench/cli.py collect --local --profile smoke --flavor tcp --dry-run
```

To run it, use Linux with two available physical cores, Git, Rust via rustup
and the [build prerequisites](development.md#build-prerequisites).
TCP shares a binary with RDMA, so you need the RDMA development libraries
but **no RDMA hardware**.

```sh
git submodule update --init --recursive
python3 bench/cli.py collect --local --profile smoke --flavor tcp
```

The first run builds the client and server. After a one-second warmup,
it measures 64-byte echoes for three seconds, one request at a time.
Open `report.md` in the printed collection directory under `build/bench/`.
Use `summary.csv` for analysis or `results/` for individual samples.

## Compare transports at the same load

Compare the same unary Greeter RPC over HTTP/2 (TCP) and HTTP/3 (Quinn)
without RDMA hardware:

```sh
python3 bench/cli.py sweep --local --profile smoke --workload grpc \
    --flavor tcp,h3-quinn --connections 1 --in-flight 1,32
```

Preview TCP and native RDMA side by side. This tests echo and TLS gRPC with
two connections, each allowing 4 or 32 outstanding requests: eight samples
in total. To run it, replace `rxe0` with your active software RDMA (RXE)
device and remove `--dry-run`. See [transport and polling modes](transports.md)
for other flavors.

```sh
python3 bench/cli.py sweep --local --profile smoke --device rxe0 \
    --flavor tcp,rdma-read --workload echo,grpc \
    --payload 64 --connections 2 --in-flight 4,32 --dry-run
```

## Run on two hosts

Follow the [deployment guide](deployment.md). Without `--local`, benchmark
runs default to SSH. Use `--preflight` to check prepared hosts without
starting traffic. **DPDK and AF_XDP temporarily take over both hosts' data
NICs.** Never use the management NIC for these tests.

## Choose a command

| Goal | Command |
|---|---|
| Debug a single load | [`run`](usage.md#debug-one-load) |
| Compare standard echo cases | [`collect`](usage.md#named-echo-cases) |
| Compare the same payload, connections and depth | [`sweep`](usage.md#custom-sweeps) |
| Compare CPU cost at a fixed request rate | [`sweep --rate`](usage.md#fixed-rates-and-loaded-latency) |
| Find each flavor's best tested load | [`peak`](usage.md#peak-discovery) |
| Compare two local builds | [`ab`](usage.md#local-ab-comparisons) |
| Regenerate a report or compare archives offline | [`report`](usage.md#results) |
