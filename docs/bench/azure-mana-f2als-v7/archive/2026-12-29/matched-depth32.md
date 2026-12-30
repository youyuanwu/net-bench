# Depth 32: rsocket versus read-ring after credit-ring removal

2026-12-29 UTC | [Environment](README.md#test-environment) | [Earlier comparison](matched-flavors.md)

**Reference `rsocket-busy` still beat native `rdma-read-busy` on median
throughput.** The difference was small for echo and more consistent for
TLS gRPC. Native read-ring with shared FD polling (`rdma-read`) reached
150,154 RPC/s, above the reference busy poller's 144,162. The gRPC gap
therefore depends on which polling modes are compared.

| Workload | Reference busy, ops/s | Native read-ring busy, ops/s | Reference lead | Rounds won by reference |
|---|---:|---:|---:|---:|
| Echo | 195,313 | 187,255 | 4.30% | 2/3 |
| TLS gRPC | 144,162 | 118,599 | 21.55% | 3/3 |

- Echo ranges overlapped (192,146-209,826 vs 182,791-197,266). Reference
  used 18.4% less client CPU per echo but had higher p99 (373 vs 358 us).
  Three different flavors led the three rounds.
- For TLS gRPC the slowest reference busy run (139,671 RPC/s) beat the
  fastest native busy run (124,544). Reference used 22.7% less client CPU
  per RPC and had 15.7% lower p99. Changing native read-ring from busy to
  shared FD increased median throughput by 26.6% and reduced CPU/op by 28.4%.
- `fabric-read-busy` had the highest median for both workloads and led
  every TLS gRPC round. Its echo median was only 0.2% above `rdma-send-busy`.
  Three short repeats do not establish a reliable echo winner.
- `dpdk-adaptive` used the least client CPU per operation for both loads.
  Compared with continuous DPDK polling, it used 93.8% less CPU per echo
  and 70.3% less per RPC at 3.0% and 3.8% lower rates, respectively.

## Results

Each cell is the median of three unpaced runs. Both endpoints used two
workers, two total connections and depth 32 per connection. A request was
a 64-byte echo or a unary TLS Greeter RPC with a 64-byte name. Warmup was
one second and measurement three seconds. Latency is per-run p99 in us;
CPU is client us/op at the achieved rate. Rows are ordered by echo rate.
`rsocket` is the librdmacm reference; `rrsocket` is the independent Rust
implementation. These are matched loads, not peak searches. The two DPDK
rows come from a [separate post-reboot run](#dpdk-follow-up), not the
interleaved rounds used for the other 16 flavors.

| Flavor | Echoes/s | Echo p99 | Echo CPU | RPC/s | RPC p99 | RPC CPU |
|---|---:|---:|---:|---:|---:|---:|
| `fabric-read-busy` | 205,288 | 351 | 9.69 | 177,451 | 421 | 11.21 |
| `rdma-send-busy` | 204,873 | 355 | 8.69 | 136,648 | 722 | 14.10 |
| `rrsocket-busy` | 198,579 | 357 | 9.05 | 151,442 | 598 | 12.92 |
| `rsocket-busy` | 195,313 | 373 | 7.82 | 144,162 | 589 | 12.49 |
| `dpdk` | 193,429 | 354 | 10.29 | 108,149 | 636 | 18.40 |
| `rdma-send-fd` | 192,839 | 395 | 4.51 | 139,286 | 655 | 12.21 |
| `rdma-read-fd` | 189,719 | 404 | 3.30 | 138,546 | 685 | 12.04 |
| `dpdk-adaptive` | 187,648 | 375 | 0.64 | 104,043 | 659 | 5.47 |
| `rdma-read-busy` | 187,255 | 358 | 9.58 | 118,599 | 699 | 16.16 |
| `rsocket` | 186,615 | 408 | 2.22 | 115,632 | 979 | 12.83 |
| `rrsocket-fd` | 186,261 | 371 | 3.17 | 141,795 | 679 | 12.29 |
| `fabric-send` | 185,828 | 387 | 7.42 | 113,884 | 817 | 13.29 |
| `rrsocket` | 183,060 | 387 | 3.16 | 154,146 | 608 | 11.48 |
| `fabric-send-busy` | 182,844 | 372 | 10.88 | 107,526 | 689 | 18.20 |
| `rdma-read` | 182,265 | 387 | 3.23 | 150,154 | 618 | 11.57 |
| `rdma-send` | 180,464 | 394 | 4.41 | 136,819 | 691 | 12.06 |
| `fabric-read` | 170,427 | 403 | 5.68 | 133,641 | 721 | 12.85 |
| `tcp` | 164,184 | 456 | 6.50 | 103,417 | 1,005 | 16.34 |

## Validation and exclusions

Across both collections, 108 of 109 attempts completed, covering
52,195,371 measured operations. The initial collection had 96 successful
trials in 97 attempts: 27,338,561 echoes and 19,523,670 RPCs with
zero client request errors. All 2,520 MANA counter readings in 90 verbs
trials matched independent snapshots with no increments. Five TCP server
resets occurred across three echo runs at client cutoff. Echo diagnostics
were off, so depth is configured, not observed. Successful RPCs do not
establish TLS `close_notify`. Offline replay reproduced both completed
archives' CSV and Markdown reports byte for byte.

Attempt 7 (`dpdk-adaptive` echo) failed before traffic. The client kernel
could not allocate a contiguous 4 MiB VMBus ring for the second queue.
The [conditional compaction check](../../../../dpdk.md#conditional-memory-compaction)
had skipped compaction: it counted nine DMA32 blocks and zero Normal.
At failure all six remaining DMA32 blocks were CMA-only. The server saw
no VF traffic. Both NICs and aggregate resource counts returned to baseline.

One manual client compaction raised the DMA32 count from 8 to 20, but
`/proc/pagetypeinfo` showed 18 CMA blocks and only two ordinary candidates.
Normal still had none. After the remaining non-DPDK trials the count was
still below the four-candidate safety threshold, so the initial collection
stopped without a second handoff. No historical samples
were substituted. XDP remained excluded for the [kernel issue](README.md#af_xdp-kernel-warning).
Both hosts finished idle, with installed hashes unchanged and temporary
binaries removed.

### DPDK follow-up

Only the client rebooted. It returned on the same kernel. After startup
disk activity subsided, the first runtime reservation request obtained
25 of 128 requested 2 MiB hugepages. A second request reached 128, with
17 eligible 4 MiB blocks on the client. The only failed systemd unit
was `fwupd-refresh.service`. The reboot alone did not establish that
enough contiguous blocks were available.

Before each trial the controller counted only Unmovable, Movable and
Reclaimable blocks in Normal and DMA32 using `/proc/pagetypeinfo`. The
minimum was six candidates on the client and 146 on the server. All 24
installed supervisor checks skipped compaction. This additional check
was specific to the follow-up; the installed policy still counts all
free blocks in those zones.

All 12 trials completed: 3,429,056 echoes and 1,904,084 RPCs, zero client
request errors. Both endpoints handled one connection per queue and
reported bidirectional VF traffic in every trial. Both NICs returned to
Linux after each handoff. Aggregate RDMA resources, hardware counters,
hugepage pools and installed hashes were unchanged across the trials.
Offline replay reproduced the CSV and Markdown reports byte for byte.
All four throughput medians were within 0.7% of the
[previous depth-32 DPDK results](matched-flavors.md#echo-depth-32).

## Reproduction

Two Azure `Standard_F2als_v7` VMs ran Ubuntu 26.04.1 LTS, kernel
`7.0.0-1024-azure`, each with two physical cores. TCP used the secondary
network. Verbs used `roceP30832p0s0/1` with the private MANA CQ rearm
backport; only reference rsocket used the patched librdmacm. Libfabric
was 2.1.0. Native and libfabric read-ring used 4 KiB WRITEs, pipeline
43 and notification windows 128 and 256 respectively. Native capacity
was 128 KiB. Rust rsocket used 128 KiB and send/receive depths of 384.

The initial controller was `da3f44e` with **local native revision `4213865`**
(on-demand receive metadata, not the parent pin), libfabric-io `088603f`
and dpdk-net `6c8cfe0`. These commands reproduce the completed grids
on prepared hosts:

```sh
verbs=rsocket,rsocket-busy,rdma-read,rdma-read-fd,rdma-read-busy,rdma-send,rdma-send-fd,rdma-send-busy,rrsocket,rrsocket-fd,rrsocket-busy,fabric-read,fabric-read-busy,fabric-send,fabric-send-busy
just bench sweep --profile smoke --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 32 --threads 2 --warmup 1 --duration 3 \
    --repeats 3 --flavor "$verbs" --mana-counters
just bench sweep --profile smoke --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 32 --threads 2 --warmup 1 --duration 3 \
    --repeats 3 --flavor tcp
```

The actual run interleaved flavors. Python `Random(20261229)` shuffled
the 18 non-XDP flavors in declaration order separately for echo and gRPC,
using one generator. Orders rotated left by six positions per round.
Workload order was echo/gRPC, gRPC/echo, echo/gRPC. After the interruption,
the first six samples were retained and DPDK was deferred, preserving
the relative order of the remaining flavors.

The follow-up used controller `4f6f9af` and the same protected DPDK
25.11.3 binaries on the secondary network. It kept the original relative
order of the 12 DPDK trials. Each worker owned one hardware queue; adaptive
polling armed RX interrupts after eight idle turns. On dedicated hosts
with sufficient eligible blocks, the equivalent grid is:

```sh
just bench sweep --profile smoke --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 32 --threads 2 --warmup 1 --duration 3 \
    --repeats 3 --flavor dpdk,dpdk-adaptive --dpdk-compact
```

<details>
<summary>Temporary release endpoint SHA-256 digests</summary>

```text
12388f45aedfc89346492a7e2c06aad99d307a543cf4312a769c071c005ce310  rdma-bench-server
921eb2245c13c96dadd653a546451daff37f8b3d17d1b82825f4bf9bc0bf43e8  rdma-bench-client
23124d5e82ddb5bc9ddfa3d26f182e6c008e0ebc0497351756909fce99332330  libfabric-bench-server
a4621aa444fbad9fe2842ee1f80c94ec05ff1d49d0f0a3fc7de1383894e1b4dc  libfabric-bench-client
```

The protected DPDK binaries matched the [earlier deployment](matched-flavors.md#reproduction).

</details>
