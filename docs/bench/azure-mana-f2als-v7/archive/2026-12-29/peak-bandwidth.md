# Peak bandwidth: 64 KiB echo

2026-12-25 UTC | [Azure MANA, Standard_F2als_v7](README.md)

**Busy-poll rsocket had the highest median payload rate, 30.509 Gbit/s
per direction, but it was not a consistent winner.** Its three runs
spanned 19.862 to 37.928 Gbit/s. Native RDMA with dedicated FDs delivered
23.018 to 23.179 Gbit/s at 64 connections and depth one. Libfabric FD
was within 1% of native RDMA at that same load.

These are the best **tested** loads, not hardware ceilings. DPDK led the
[64-byte request-rate study](peak-throughput.md); at 64 KiB its median
was 22.849 Gbit/s, close to both dedicated-FD paths. AF_XDP remained
excluded because of the [MANA kernel warning](README.md#af_xdp-kernel-warning).

## Best confirmed loads

All winners used two workers per endpoint. Connections are totals across
workers and depth is the maximum number of outstanding echoes per connection.
Every metric is a separate median of three fresh measurements. Latency is
client round-trip time, not one-way network latency.

| Flavor | Connections | Depth | Gbit/s per direction | Echoes/s | p50 (us) | p99 (us) | Client CPU s/GiB |
|---|---:|---:|---:|---:|---:|---:|---:|
| `rsocket-busy` | 16 | 3 | 30.509 | 58,191.4 | 443 | 1,354 | 0.420 |
| `rdma-read-fd` | 64 | 1 | 23.083 | 44,027.2 | 1,480 | 1,831 | 0.731 |
| `fabric-read` | 64 | 1 | 22.912 | 43,700.8 | 1,479 | 1,876 | 0.740 |
| `dpdk` | 24 | 8 | 22.849 | 43,581.6 | 1,297 | 1,785 | 0.750 |
| `fabric-read-busy` | 32 | 6 | 22.625 | 43,154.2 | 1,249 | 1,835 | 0.757 |
| `rdma-read-busy` | 22 | 6 | 18.834 | 35,922.4 | 1,005 | 1,627 | 0.826 |
| `tcp` | 16 | 6 | 16.828 | 32,097.2 | 2,737 | 5,783 | 0.916 |

Each completed echo carries **65,536 request bytes and 65,536 reply
bytes**. We count the payload once: `echoes/s * 65,536 * 8 / 1,000,000,000`.
This excludes headers, retransmissions and transport control traffic.
It is neither the sum of both directions nor a unidirectional bulk transfer.
Client CPU s/GiB is process CPU seconds divided by completed echoes times
16,384 (the number of 64 KiB echoes in one GiB). It excludes server CPU.

The TCP reference is its own best confirmed rate, not TCP at another
flavor's load. TCP and DPDK used the secondary NIC; RDMA used the primary.
All RDMA paths used a private MANA provider and rsocket also used patched
librdmacm. See [hardware, library versions and hashes](README.md).

## Repeat variability

Each row is one finalist, in execution order. Rates are payload Gbit/s
per direction. All finalists used two workers per endpoint.

| Flavor | Connections | Depth | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|---:|---:|
| `tcp` | 16 | 8 | 13.143 | 17.066 | 16.236 |
| `tcp` | 16 | 6 | 16.828 | 17.025 | 16.700 |
| `rdma-read-busy` | 16 | 8 | 14.109 | 14.358 | 13.567 |
| `rdma-read-busy` | 16 | 4 | 14.028 | 13.430 | 14.452 |
| `fabric-read-busy` | 32 | 8 | 22.427 | 19.771 | 20.871 |
| `fabric-read-busy` | 32 | 6 | 22.755 | 22.625 | 22.340 |
| `fabric-read` | 64 | 1 | 22.970 | 22.912 | 22.821 |
| `fabric-read` | 32 | 8 | 20.271 | 20.910 | 20.697 |
| `rdma-read-fd` | 64 | 1 | 23.018 | 23.179 | 23.083 |
| `rdma-read-fd` | 32 | 8 | 21.778 | 21.469 | 22.087 |
| `rsocket-busy` | 16 | 3 | 37.928 | 30.509 | 19.862 |
| `rsocket-busy` | 16 | 4 | 15.919 | 14.438 | 39.144 |
| `dpdk` | 24 | 8 | 21.319 | 22.849 | 23.409 |
| `dpdk` | 22 | 8 | 22.942 | 21.464 | 21.696 |
| `rdma-read-busy` | 22 | 6 | 19.179 | 18.569 | 18.834 |
| `rdma-read-busy` | 22 | 8 | 18.755 | 18.614 | 18.636 |

**Separate rsocket check:** Repeating the winning 16/3 load after the
DPDK search gave 38.947, 14.432 and 38.821 Gbit/s. No monitored MANA
error counters increased during this check. The wide spread persisted;
its cause is unresolved. These three runs are not included in the ranking.

## Reproduction

The [peak search](../../../../../README.md#peak-discovery) used unpaced echo
without TLS. Each flavor ran separately with symmetric endpoints. The
common grid capped outstanding request payload at 32 MiB (64 connections
times depth 8 times 64 KiB), not counting transport or process overhead.

```sh
# Run separately for each flavor in the archive table.
just bench peak --flavor tcp --payload 65536 --threads 1,2 \
    --connections 1,4,16,32,64 --in-flight 1,2,4,8

# Follow-up searches
just bench peak --flavor dpdk --payload 65536 --threads 2 \
    --connections 8,12,16,20,24 --in-flight 1,2,4,8
just bench peak --flavor rdma-read-busy --payload 65536 --threads 2 \
    --connections 16,19,22 --in-flight 1,2,4,8

# Independent repeatability check, outside the search
just bench sweep --flavor rsocket-busy --payload 65536 --threads 2 \
    --connections 16 --in-flight 3 --warmup 2 --duration 5 --repeats 3
```

Discovery measured each admitted point once (1 s warmup, 1 s measured).
Refinement tested single-axis midpoints near the fastest probe at its
worker count. The two fastest distinct loads advanced to three fresh
runs each (2 s warmup, 5 s measured). Only those fresh runs determined
the winning median. For native busy, the higher of the two completed
searches' medians is shown. No aborted search contributed to the table.

Archive IDs below omit the `20261225T` prefix. Midpoints are
`connections/depth`, all with two workers.

| Archive (UTC) | Flavor | Grid | Midpoints | Accepted |
|---|---|---|---|---:|
| `060755.250341Z` | `tcp` | Common | 10/8, 24/8, 16/6 | 49 |
| `063415.101233Z` | `rdma-read-busy` | Common | 10/8, 16/6 | 32 |
| `063804.553757Z` | `fabric-read-busy` | Common | 24/8, 48/8, 32/6 | 49 |
| `064520.813044Z` | `fabric-read` | Common | 48/1 | 47 |
| `065217.464046Z` | `rdma-read-fd` | Common | 48/1 | 47 |
| `065756.331388Z` | `rsocket-busy` | Common | 10/4, 24/4, 16/3, 16/6 | 50 |
| `071726.647473Z` | `dpdk` | Follow-up | 22/8, 24/6 | 28 |
| `072719.020151Z` | `rdma-read-busy` | Follow-up | 20/8, 22/6 | 20 |

Native busy polling reserves 45 receive entries per connection out of
1,024. Preflight excluded 16 discovery points at 32 or 64 connections and
24 possible midpoints. Testing the 22-connection limit raised its confirmed
rate from 14.109 to 18.834 Gbit/s. The FD winners reached the common
connection limit, and DPDK reached both upper bounds of its follow-up grid.

The controller was `410d31b` with uncommitted removal of four fixed
`collect` cases, not a change to `peak`. Python source fingerprint:
`d7b01777bf656aa56f2c8442f97858f83f0a06be1afa082402d16b38497f6ba2`
(`sha256sum` of the `sha256sum` listing of `LC_ALL=C` sorted Python paths
under `bench/` excluding tests, from the repository root). The standalone
rsocket check is archive `072612.740208Z`.

## Validation and interruptions

**Eight completed searches:** 256 discovery, 18 refinement and 48
confirmation samples. These 322 accepted samples completed **15,200,805
echoes with zero reported client errors**. All had server readiness and
shutdown events. Offline replay reproduced each report and both CSVs
byte for byte. This does not mean every attempt or hardware counter was clean.

- TCP servers logged 597 peer resets and 12 broken pipes. After TCP, an
  RDMA discovery playbook timed out before taking a sample. The client
  showed heavy disk I/O pressure and slow SSH. Collection resumed after
  the host recovered without a reboot.
- Both libfabric modes timed out once at one worker, 64 connections and
  depth 8. Each passed on strict resume. Across the campaign, requester
  timeouts increased by 46 on the server and 16 on the client. Server
  retry exhaustion and fatal error counters each rose by four between
  the libfabric FD interruption and the first DPDK health check. Both
  endpoints recorded receiver-not-ready notifications. The port-wide
  deltas cannot be assigned to specific confirmation runs.
- The initial DPDK grid (`070407.514451Z`) stopped after 34 accepted
  probes and six failed attempts. A client VMBus subchannel allocation
  failed at startup (two workers, 1/1) despite the 256 MiB hugepage
  reservation. Strict resume succeeded. A stream then made no measured
  progress at one worker, 32/2 and 32/8, and at two workers, 64/1. Each
  passed on retry. One worker at 64/2 stalled twice; the last server
  shutdown also timed out. The strongest probes used two workers near
  16 connections, so the follow-up searched 8-24 connections and
  completed without a failed attempt.
- Accepted DPDK samples showed bidirectional VF traffic. DPDK reported
  no free 1 GiB pages; the hosts used 2 MiB pages. The client kernel
  logged the order-10 allocation failure above. Both NICs, addresses,
  routes, RSS tables, two VF channels, RDMA resources and all 128 free
  hugepages per VM returned to baseline.
