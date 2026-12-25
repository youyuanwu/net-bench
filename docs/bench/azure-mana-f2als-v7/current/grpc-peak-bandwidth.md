# Peak gRPC payload bandwidth: 64 KiB requests

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md) | [64-byte throughput](grpc-peak-throughput.md)

**Busy-poll rsocket delivered 18.965 Gbit/s of request payload over
TLS**, 3.00 times kernel TCP's best confirmed rate and 1.57 times
busy-poll libfabric's. Both rsocket finalists sustained similar rates:
all six confirmation runs fell between 18.705 and 19.280 Gbit/s.
DPDK led the 64-byte RPC study but ranked sixth at 64 KiB.

## Best confirmed loads

Each unary RPC sent a 65,536-byte request name and returned a 65,542-byte
reply string before protobuf encoding. We count the name **once** per
completed RPC: `Gbit/s = RPC/s * 65,536 * 8 / 1,000,000,000`. This excludes
the reply and protocol overhead. It is neither wire bandwidth nor a
one-way transfer test. Client CPU s/GiB is client process CPU seconds
times 16,384 divided by completed RPCs.

Each metric is the median of three fresh runs at that flavor's winning
load. Workers are per endpoint, connections are totals, and depth is
concurrent RPCs per connection. The TCP reference uses its own best
load. These are the best tested rates, not hardware limits.

| Flavor | Workers | Connections | Depth | Payload Gbit/s | RPC/s | p50 (us) | p99 (us) | Client CPU s/GiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `rsocket-busy` | 2 | 24 | 4 | 18.965 | 36,172.4 | 2,463 | 5,551 | 0.856 |
| `fabric-read-busy` | 2 | 32 | 3 | 12.055 | 22,993.4 | 4,103 | 8,775 | 1.419 |
| `fabric-read` | 2 | 32 | 3 | 11.690 | 22,296.0 | 4,115 | 7,807 | 1.451 |
| `rdma-read-busy` | 2 | 16 | 4 | 11.125 | 21,219.8 | 2,877 | 5,507 | 1.484 |
| `rdma-read-fd` | 2 | 32 | 2 | 10.881 | 20,754.0 | 3,061 | 4,435 | 1.543 |
| `dpdk` | 2 | 32 | 4 | 9.927 | 18,934.0 | 6,723 | 8,295 | 1.725 |
| `tcp` | 2 | 12 | 8 | 6.322 | 12,059.2 | 7,763 | 14,415 | 2.554 |

- Both rsocket finalists allowed 96 outstanding RPCs. At 16 connections
  and depth 6, the median rate was only 0.2% below the winner and p99
  was lower (5,167 vs 5,551 us). The repeat ranges overlapped.
- Both libfabric modes selected 32 connections and depth 3. Busy polling
  delivered 3.1% more payload bandwidth at that load, with a higher p99.
  Native dedicated FD had the lowest p99 among the winning loads.
- Rsocket also led the [64 KiB echo study](peak-bandwidth.md), but the
  echo winner's repeats ranged from 19.862 to 37.928 Gbit/s. The narrower
  range here describes these six RPC runs only. The different loads,
  binaries and protocols prevent isolating TLS cost or explaining the
  earlier variability.

## Confirmation runs

Request payload Gbit/s for both finalists, in execution order. The
collector measured each load separately, not in paired trials.

| Flavor | Workers | Connections | Depth | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|---:|---:|---:|
| `tcp` | 2 | 12 | 8 | 6.374 | 6.264 | 6.322 |
| `tcp` | 2 | 16 | 8 | 6.365 | 6.312 | 6.321 |
| `rdma-read-busy` | 2 | 16 | 3 | 10.998 | 11.033 | 10.946 |
| `rdma-read-busy` | 2 | 16 | 4 | 10.917 | 11.163 | 11.125 |
| `rdma-read-fd` | 2 | 32 | 2 | 10.882 | 10.881 | 10.776 |
| `rdma-read-fd` | 2 | 32 | 3 | 10.823 | 10.936 | 10.861 |
| `fabric-read-busy` | 2 | 32 | 3 | 11.847 | 12.055 | 12.498 |
| `fabric-read-busy` | 2 | 32 | 4 | 10.130 | 12.936 | 11.688 |
| `fabric-read` | 2 | 32 | 3 | 11.319 | 11.772 | 11.690 |
| `fabric-read` | 2 | 32 | 2 | 10.975 | 10.871 | 10.930 |
| `rsocket-busy` | 2 | 24 | 4 | 19.155 | 18.965 | 18.862 |
| `rsocket-busy` | 2 | 16 | 6 | 19.280 | 18.705 | 18.922 |
| `dpdk` | 2 | 32 | 3 | 9.367 | 9.673 | 9.806 |
| `dpdk` | 2 | 32 | 4 | 10.020 | 9.927 | 9.677 |

## Reproduction

See the [search method and controller fingerprint](README.md#grpc-peak-searches)
and [deployment hashes](README.md#measured-software). The common grid
allowed up to 16 MiB of outstanding request payload (32 connections
times depth 8 times 64 KiB). DPDK used a separate two-worker search
after the common grid stopped.

```sh
for flavor in tcp rdma-read-busy rdma-read-fd fabric-read-busy fabric-read rsocket-busy; do
    just bench peak --workload grpc --payload 65536 --flavor "$flavor" \
        --threads 1,2 --connections 1,4,8,16,32 --in-flight 1,2,4,8 \
        --output build/bench/grpc-peak-65536
done
just bench peak --workload grpc --payload 65536 --flavor dpdk \
    --threads 2 --connections 8,16,24,32 --in-flight 1,2,4,8 \
    --output build/bench/grpc-peak-65536
```

Archive IDs omit `20261225T`. Midpoints are `workers/connections/depth`.
Counts include discovery, refinement and confirmation in completed searches.

| Archive (UTC) | Flavor | Midpoints | Accepted | Completed RPCs |
|---|---|---|---:|---:|
| `194207.170140Z` | `tcp` | 2/12/8, 2/24/8, 2/16/6 | 49 | 687,074 |
| `194729.121920Z` | `rdma-read-busy` | 2/12/4, 2/16/3, 2/16/6 | 41 | 938,522 |
| `195212.502262Z` | `rdma-read-fd` | 2/24/2, 2/32/3 | 48 | 1,002,256 |
| `195828.910305Z` | `fabric-read-busy` | 2/24/4, 2/32/3, 2/32/6 | 49 | 1,106,500 |
| `200444.867827Z` | `fabric-read` | 2/24/2, 2/32/3 | 48 | 1,026,851 |
| `201052.476311Z` | `rsocket-busy` | 2/12/4, 2/24/4, 2/16/3, 2/16/6 | 50 | 1,940,217 |
| `202723.883015Z` | `dpdk` | 2/28/4, 2/32/3, 2/32/6 | 25 | 849,632 |

Native busy polling reserves 45 receive completions per connection out
of 1,024. Preflight excluded eight discovery points at 32 connections
and 12 possible midpoints. Its winner reached 16 connections, the highest
admitted count on this grid, not the 22-connection CQ limit. Native FD,
both libfabric modes and DPDK reached the 32-connection boundary. TCP
reached the maximum depth. AF_XDP was omitted because of the
[MANA kernel warning](README.md#af_xdp-kernel-warning).

## Validation and interruptions

**310 accepted samples in seven completed searches:** 248 discovery,
20 refinement and 42 confirmation. They completed **7,551,052 RPCs with
zero reported client errors**. All accepted samples had server readiness
and successful shutdown events. Offline replay reproduced each report
and both CSVs byte for byte. These checks do not establish a clean TLS
`close_notify` exchange or clean hardware counters.

- Native dedicated FD failed once during setup at 1/32/8. Both endpoints
  reported work completion status 12, vendor `0x1c6`. The client also
  logged status 21, vendor `0x3ff`, during cleanup. The same point passed
  on strict resume. By the check after the failure, retry exhaustion and
  fatal counters had each increased by one on **both** hosts. Neither
  increased further. The cause is unresolved.
- Across the 64 KiB campaign, requester timeouts rose by nine on the
  server and 13 on the client. Server responder and client requester
  receiver-not-ready notifications rose by 382 and 378 respectively.
  Port-wide deltas include setup and teardown, not just measured RPCs.
- The initial DPDK search (`201641.737644Z`) stopped at 1/32/2. The
  client reported zero measured RPCs on both attempts despite establishing
  32 connections and recording bidirectional VF traffic. Neither attempt
  showed a VMBus allocation failure. The controller rejected both results.
  The archive's 34 accepted probes (235,776 RPCs) are outside the totals
  and ranking. Its fastest probes used two workers, so the follow-up
  retained that worker count and tested 8-32 connections.
- Both DPDK endpoints verified bidirectional VF traffic in all 25 accepted
  follow-up samples. EAL reported no free 1 GiB hugepages; the hosts use
  2 MiB pages. No new kernel warnings or page allocation failures were
  found. Both data NICs returned to `hv_netvsc` with their original
  routes, two VF channels and RSS tables. All 128 hugepages per VM were
  free and RDMA resources returned to baseline.
