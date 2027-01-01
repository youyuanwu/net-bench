# net-bench

Compare Linux network transports with the same echo or TLS gRPC workload.
Measure round-trip latency, throughput, payload bandwidth and client CPU cost
on one machine or between two hosts over SSH.

[Browse the Azure MANA results](docs/bench/azure-mana-f2als-v7/current/README.md)
or [run your first benchmark](docs/running.md).

## What you can compare

A **flavor** selects a transport and how it waits for I/O. For example,
`rdma-read` and `rdma-read-busy` use the same RDMA read-ring protocol but
compare event-driven I/O with busy polling.

| Transport | Project | Example flavors | Where to run |
|---|---|---|---|
| Kernel TCP | [Tokio](https://github.com/tokio-rs/tokio) | `tcp` | Local loopback or two hosts |
| HTTP/3 over QUIC (gRPC only) | [tonic-h3](https://github.com/youyuanwu/tonic-h3) | `h3-quinn`, `h3-msquic`, `h3-s2n`, `h3-quiche` | Local loopback or two hosts |
| HTTP/3 over DPDK UDP (gRPC only) | [dpdk-net-quinn](dpdk-net/dpdk-net-quinn) | `h3-quinn-dpdk` | Two hosts with dedicated data NICs and two cores each |
| Native Rust RDMA | [rdma-io](https://github.com/youyuanwu/rust-rdma-io) | `rdma-read`, `rdma-send` | Local software RDMA (RXE) or two RDMA hosts |
| Libfabric verbs | [libfabric-io](https://github.com/youyuanwu/rust-libfabric-io) | `fabric-read`, `fabric-send` | RXE or two RDMA hosts |
| Linux rsocket | [rdma-core](https://github.com/linux-rdma/rdma-core) via [rdma-io-rsocket](https://github.com/youyuanwu/rust-rdma-io/tree/main/rdma-io-rsocket) | `rsocket`, `rsocket-busy` | RXE or two RDMA hosts |
| Rust rsocket | [rdma-io](https://github.com/youyuanwu/rust-rdma-io) | `rrsocket`, `rrsocket-fd` | RXE or two RDMA hosts |
| Userspace TCP over DPDK | [dpdk-net](https://github.com/youyuanwu/rust-dpdk-net) | `dpdk`, `dpdk-adaptive` | Two hosts with dedicated data NICs |
| Userspace TCP over AF_XDP | [xdp-net](https://github.com/youyuanwu/rust-xdp-net) | `xdp`, `xdp-adaptive`, `xdp-interrupt` | Two hosts with dedicated data NICs |

All flavors support TLS gRPC. All except HTTP/3 also support echo. HTTP/1.1 over TLS is available on
kernel TCP and selected native RDMA flavors. See the
[full transport and polling matrix](docs/transports.md).

## Benchmark results

The [January HTTP/3 comparison](docs/bench/azure-mana-f2als-v7/current/http3.md)
used two physical cores per host on a same-zone Azure MANA pair.
Adaptive DPDK Quinn reached **153,294 RPC/s** at 64 B, kernel Quinn
150,591 and HTTP/2 TCP 138,851 at their independently tuned loads.
TCP led 64 KiB request bandwidth at **6.383 Gbit/s**, versus 4.677 for
adaptive DPDK Quinn. Quiche completed latency tests but not the loaded runs.

The separate [December Azure MANA campaign](docs/bench/azure-mana-f2als-v7/current/README.md)
tested 18 flavors on two `Standard_F2als_v7` VMs. Each flavor was tuned
independently for peak throughput. Each peak is the median of three
confirmation runs at that flavor's best tested load.

| Workload | Kernel TCP peak | Highest confirmed peak | Scale factor vs. TCP | Fastest flavor |
|---|---:|---:|---:|---|
| [64 B echo](docs/bench/azure-mana-f2als-v7/current/peak-throughput.md) | 365,745 echoes/s | 8,762,291 echoes/s | 23.96x | `dpdk-adaptive` |
| [64 B TLS gRPC](docs/bench/azure-mana-f2als-v7/current/grpc-peak-throughput.md) | 139,398 RPC/s | 382,010 RPC/s | 2.74x | `dpdk-adaptive` |
| [64 KiB echo](docs/bench/azure-mana-f2als-v7/current/peak-bandwidth.md) | 17.128 Gbit/s | 37.050 Gbit/s | 2.16x | `rsocket` |
| [64 KiB TLS gRPC](docs/bench/azure-mana-f2als-v7/current/grpc-peak-bandwidth.md) | 6.314 Gbit/s | 19.008 Gbit/s | 3.01x | `rsocket-busy` |

Bandwidth counts request payload only, excluding replies and protocol overhead.
For comparisons at the same load, see the
[matched throughput](docs/bench/azure-mana-f2als-v7/current/matched-throughput.md),
[matched bandwidth](docs/bench/azure-mana-f2als-v7/current/matched-bandwidth.md),
[latency](docs/bench/azure-mana-f2als-v7/current/latency.md) and
[CPU efficiency](docs/bench/azure-mana-f2als-v7/current/efficiency.md) reports.

## Documentation

- [Running benchmarks](docs/running.md) - TCP quick start and matched comparisons
- [Benchmark CLI](docs/usage.md) - profiles, examples, diagnostics and reports
- [Transports](docs/transports.md) - polling modes, protocols and queue limits
- [Deployment](docs/deployment.md) - SSH, Azure, MANA, DPDK and AF_XDP
- [Development](docs/development.md) - dependencies, builds, tests and code layout
- [Results and methodology](docs/bench/README.md) - interpreting metrics, investigations and historical reports
