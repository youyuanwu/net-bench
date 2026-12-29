# Peak gRPC throughput: 64-byte requests

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md) | [64 KiB bandwidth](grpc-peak-bandwidth.md)

**DPDK completed 383,847 unary RPCs/s over TLS**, 2.71 times the best
tested kernel TCP rate and 1.47 times the next fastest result, busy-poll
libfabric. DPDK also had the lowest client CPU cost per RPC. Its winning
load used 32 connections and 10 concurrent RPCs per connection.

## Best confirmed loads

The request name was 64 bytes; the reply string was 70 bytes before
protobuf encoding. Workers are per endpoint, connections are totals,
and depth is the maximum number of outstanding RPCs per connection.
Each row shows medians of three fresh runs at that flavor's winning load.
The reference is TCP at its own best load, not TCP at the other winners'
settings. These are the best tested loads, not hardware ceilings.

| Flavor | Workers | Connections | Depth | RPC/s | p50 (us) | p99 (us) | Client CPU (us/RPC) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `dpdk` | 2 | 32 | 10 | 383,846.6 | 824 | 1,025 | 5.192 |
| `fabric-read-busy` | 2 | 4 | 64 | 261,409.4 | 968 | 1,230 | 7.636 |
| `rsocket-busy` | 2 | 16 | 10 | 235,826.8 | 672 | 944 | 8.388 |
| `rdma-read-fd` | 2 | 4 | 64 | 220,626.8 | 1,072 | 1,730 | 8.773 |
| `fabric-read` | 2 | 4 | 64 | 216,868.6 | 1,154 | 1,938 | 9.005 |
| `rdma-read-busy` | 2 | 10 | 16 | 212,928.6 | 739 | 1,153 | 9.280 |
| `tcp` | 2 | 4 | 64 | 141,731.4 | 1,767 | 3,021 | 13.519 |

- DPDK's lead over TCP was smaller than in the [64-byte echo search](peak-throughput.md)
  (2.71x vs 23.85x). The workloads, binaries and search grids differed.
  This comparison does not isolate the cost of TLS, HTTP/2 or protobuf.
- The DPDK runner-up (24 connections, depth 16) reached 380,712 RPC/s,
  within 1% of the winner, but p99 rose from 1,025 to 1,546 us.
- Busy rsocket had the lowest p99 among the winners. For busy libfabric,
  two connections at depth 64 delivered 247,417 RPC/s with a p99 of
  671 us, compared with 1,230 us at four connections. The repeat ranges
  overlap. For CPU comparisons at equal rates, see [gRPC efficiency](grpc-efficiency.md).

## Confirmation runs

Completed RPCs/s for both finalists, in execution order. Repeats were
sequential, not paired across flavors.

| Flavor | Workers | Connections | Depth | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 2 | 4 | 64 | 140,828.2 | 142,687.0 | 141,731.4 |
| `tcp` | 2 | 4 | 48 | 134,187.4 | 136,440.8 | 133,398.6 |
| `rdma-read-busy` | 2 | 10 | 16 | 212,894.8 | 213,750.0 | 212,928.6 |
| `rdma-read-busy` | 2 | 16 | 16 | 210,155.0 | 208,229.4 | 211,290.0 |
| `rdma-read-fd` | 2 | 4 | 64 | 219,934.4 | 221,828.2 | 220,626.8 |
| `rdma-read-fd` | 2 | 16 | 16 | 201,604.2 | 204,017.6 | 204,480.4 |
| `fabric-read-busy` | 2 | 4 | 64 | 265,248.2 | 228,833.6 | 261,409.4 |
| `fabric-read-busy` | 2 | 2 | 64 | 250,937.8 | 242,577.4 | 247,417.0 |
| `fabric-read` | 2 | 8 | 64 | 187,396.8 | 200,755.2 | 203,686.6 |
| `fabric-read` | 2 | 4 | 64 | 216,868.6 | 216,989.4 | 215,751.0 |
| `rsocket-busy` | 2 | 16 | 10 | 233,242.4 | 236,507.2 | 235,826.8 |
| `rsocket-busy` | 2 | 10 | 16 | 232,867.2 | 233,563.4 | 234,463.4 |
| `dpdk` | 2 | 32 | 10 | 383,846.6 | 383,703.0 | 387,488.0 |
| `dpdk` | 2 | 24 | 16 | 380,712.2 | 383,917.4 | 379,462.0 |

## Reproduction

See the [search method and controller fingerprint](README.md#grpc-peak-searches)
and [deployment hashes](README.md#measured-software). Both libfabric
modes needed fresh, narrower searches after the default grid stalled.
The other five flavors completed the default grid.

```sh
for flavor in tcp rdma-read-busy rdma-read-fd rsocket-busy dpdk; do
    just bench peak --workload grpc --payload 64 --flavor "$flavor" \
        --threads 1,2 --connections 1,4,16,32,64 --in-flight 1,4,16,32,64 \
        --output build/bench/grpc-peak-64
done
for flavor in fabric-read-busy fabric-read; do
    just bench peak --workload grpc --payload 64 --flavor "$flavor" \
        --threads 2 --connections 1,2,4,8,16 --in-flight 16,32,64 \
        --output build/bench/grpc-peak-64
done
```

Archive IDs omit `20261225T`. Midpoints are `workers/connections/depth`.
Counts include discovery, refinement and confirmation in completed searches.

| Archive (UTC) | Flavor | Midpoints | Accepted | Completed RPCs |
|---|---|---|---:|---:|
| `184040.984247Z` | `tcp` | 2/2/64, 2/10/64, 2/4/48 | 59 | 7,787,792 |
| `184724.122474Z` | `rdma-read-busy` | 2/10/16, 2/16/10, 2/16/24 | 39 | 9,485,430 |
| `185155.074514Z` | `rdma-read-fd` | 2/2/64, 2/10/64, 2/4/48 | 59 | 11,497,237 |
| `190556.760173Z` | `fabric-read-busy` | 2/3/64, 2/6/64, 2/4/48 | 24 | 10,494,570 |
| `191400.179790Z` | `fabric-read` | 2/6/64, 2/12/64, 2/8/48 | 24 | 9,066,316 |
| `191747.484020Z` | `rsocket-busy` | 2/10/16, 2/24/16, 2/16/10, 2/16/24 | 60 | 14,086,296 |
| `192447.045826Z` | `dpdk` | 2/24/16, 2/48/16, 2/32/10, 2/32/24 | 60 | 20,733,900 |

Native busy polling reserves 45 receive completions per connection against
a shared budget of 1,024. Preflight excluded 20 discovery points at
32 or 64 connections and 36 possible midpoints. TCP, native FD and both
libfabric winners reached the largest depth tested. AF_XDP was omitted
because of the [MANA kernel warning](README.md#af_xdp-kernel-warning).

## Validation and interruptions

**325 accepted samples in seven completed searches:** 260 discovery,
23 refinement and 42 confirmation. They completed **83,151,541 RPCs with
zero reported client errors**. Every accepted sample had server readiness
and successful shutdown events. Offline replay reproduced each report
and both CSVs byte for byte. These checks do not imply clean hardware
counters or a verified TLS `close_notify` exchange.

- Five libfabric discovery attempts reported zero measured RPCs despite
  reporting zero errors. The controller rejected them. In the original
  busy search (`185850.120584Z`), 2/32/64 passed on strict resume but
  2/64/64 failed twice. The original FD search (`190916.099362Z`) stopped
  at 1/32/64. These archives' 87 accepted probes (8,032,837 RPCs) are
  outside the totals and rankings above.
- The focused grids included the fastest successful probes from each
  interrupted search. The focused FD search also stopped once at 2/8/64,
  then passed on strict resume. The cause of the zero counts is unresolved.
- Across all attempts, MANA requester timeouts rose by 169 on the server
  and 545 on the client. Receiver-not-ready notifications also increased.
  These port-wide counters do not identify individual RPCs or flavors.
  Retry exhaustion and fatal counters did not increase.
- Both DPDK endpoints verified bidirectional VF traffic in all 60 samples.
  The hosts used 2 MiB hugepages, not the 1 GiB pages reported unavailable
  by EAL. Neither host logged new kernel warnings or allocation failures.
  Both data NICs returned to `hv_netvsc` with their original routes, two
  VF channels and RSS tables. All 128 hugepages per VM were free and RDMA
  resource counts returned to baseline.
