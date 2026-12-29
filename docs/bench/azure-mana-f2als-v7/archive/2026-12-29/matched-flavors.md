# Matched 64-byte echo and TLS gRPC across 23 flavors

2026-12-28 to 2026-12-29 UTC | [Environment](README.md#test-environment) | [Echo](#echo-depth-4) | [TLS gRPC](#tls-grpc-depth-4) | [Validation](#validation) | [Reproduction](#reproduction)

**All 276 fresh trials completed.** At depth 32, reference `rsocket-busy`
had the highest median echo throughput, while `fabric-read-busy` led TLS
gRPC in all three rounds. `dpdk-adaptive` used the least client CPU per
operation at all four loads. These are matched loads, not peak searches
or comparisons at a fixed offered rate.

| Workload | Depth | Highest median rate | Ops/s | p99 us | Lowest client CPU us/op |
|---|---:|---|---:|---:|---:|
| Echo | 4 | `fabric-read` | 26,673 | 327 | 3.42 (`dpdk-adaptive`) |
| Echo | 32 | `rsocket-busy` | 210,159 | 319 | 0.64 (`dpdk-adaptive`) |
| TLS gRPC | 4 | `rdma-credit-busy` | 24,793 | 369 | 8.30 (`dpdk-adaptive`) |
| TLS gRPC | 32 | `fabric-read-busy` | 178,542 | 431 | 5.45 (`dpdk-adaptive`) |

The p99 column above belongs to the throughput leader. The full tables
below show the trade-offs:

- **Reference vs Rust rsocket.** At echo depth 32, `rsocket-busy` had the
  best median but did not win an individual round. Native Rust `rrsocket-fd`
  delivered 206,213 echoes/s at 3.03 client us/echo versus 210,159 at
  7.38 for the reference busy poller. Their ranges overlap. At gRPC depth
  32, `rrsocket-busy` delivered 9.7% more RPC/s than `rsocket-busy`, with
  higher p99 (618 vs 581 us).
- **Libfabric read-ring.** At gRPC depth 32, even its slowest busy-poll
  sample (167,135 RPC/s) exceeded the fastest sample of any other flavor
  (157,997 for `rrsocket-busy`). Its median was 14.7% above that runner-up.
  The result did not carry over to echo, where the depth-32 leader changed
  each round.
- **DPDK.** At depth 32, adaptive polling delivered 2.9% fewer echoes/s
  and 3.0% fewer RPC/s than continuous DPDK polling. Median client CPU per
  operation fell by 93.8% and 70.3%, respectively. These costs exclude
  server CPU and NIC handoff time.

## Reading the tables

Both endpoints used two workers and **two total connections**. Depth is
the configured limit per connection: outstanding 64-byte echoes or
concurrent unary TLS Greeter RPCs with a 64-byte request name. Runs were
unpaced, with one second of warmup and three seconds measured. Each rate,
p99 and CPU value is the median of three per-run values. Min-max is the
observed rate range, not a confidence interval. Ranks use unrounded rates
across **all 23 flavors** in that workload and depth, then split by polling
behavior. Small differences with overlapping ranges are not reliable wins.

`rsocket` uses the reference librdmacm implementation. `rrsocket` is the
independent Rust implementation of the rsocket wire protocol. Native
`rdma-*` and `rrsocket` use SharedFd by default and dedicated FDs with
`-fd`. Libfabric defaults to dedicated FDs. `-busy` and `dpdk` poll
continuously; `dpdk-adaptive` arms receive interrupts after eight idle
turns. Each trial uses the same flavor at both ends.

## Echo, depth 4

### Continuous polling

| Rank | Flavor | Echoes/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 5 | `fabric-send-busy` | 26,046 | 22,752-26,255 | 335 | 76.40 |
| 6 | `rdma-read-busy` | 25,844 | 23,641-29,873 | 351 | 73.90 |
| 8 | `fabric-credit-busy` | 25,373 | 21,725-25,968 | 391 | 78.30 |
| 10 | `rdma-credit-busy` | 25,315 | 24,864-26,481 | 335 | 74.92 |
| 11 | `dpdk` | 24,971 | 24,959-24,987 | 349 | 79.56 |
| 12 | `fabric-read-busy` | 24,609 | 23,976-26,072 | 355 | 80.86 |
| 13 | `rsocket-busy` | 24,575 | 23,205-27,998 | 369 | 64.02 |
| 14 | `rdma-send-busy` | 24,456 | 23,622-27,082 | 354 | 79.19 |
| 16 | `rrsocket-busy` | 24,188 | 21,789-25,040 | 353 | 79.65 |

### Event-driven, blocking and adaptive

| Rank | Flavor | Echoes/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 1 | `fabric-read` | 26,673 | 21,123-28,389 | 327 | 10.22 |
| 2 | `rdma-read` | 26,484 | 22,136-27,303 | 377 | 6.04 |
| 3 | `rdma-send-fd` | 26,472 | 23,305-28,922 | 414 | 8.56 |
| 4 | `rdma-send` | 26,069 | 24,534-28,531 | 339 | 8.65 |
| 7 | `fabric-credit` | 25,472 | 23,579-27,418 | 363 | 17.14 |
| 9 | `fabric-send` | 25,325 | 24,557-25,776 | 360 | 13.06 |
| 15 | `rrsocket` | 24,394 | 23,577-25,304 | 365 | 5.80 |
| 17 | `rdma-credit` | 24,174 | 20,378-25,056 | 362 | 9.18 |
| 18 | `rdma-credit-fd` | 23,805 | 22,036-24,445 | 382 | 9.27 |
| 19 | `dpdk-adaptive` | 23,257 | 23,241-23,383 | 375 | 3.42 |
| 20 | `tcp` | 22,585 | 22,144-22,781 | 401 | 5.90 |
| 21 | `rdma-read-fd` | 22,106 | 22,047-25,768 | 396 | 6.34 |
| 22 | `rrsocket-fd` | 21,394 | 20,489-25,361 | 415 | 6.08 |
| 23 | `rsocket` | 20,519 | 19,603-25,937 | 409 | 7.64 |

## Echo, depth 32

### Continuous polling

| Rank | Flavor | Echoes/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 1 | `rsocket-busy` | 210,159 | 198,856-222,333 | 319 | 7.38 |
| 3 | `rdma-read-busy` | 202,997 | 187,522-220,602 | 355 | 8.98 |
| 7 | `rrsocket-busy` | 196,561 | 186,873-225,052 | 358 | 9.21 |
| 8 | `fabric-send-busy` | 195,023 | 190,704-215,112 | 356 | 10.20 |
| 9 | `dpdk` | 193,237 | 193,193-193,461 | 362 | 10.29 |
| 10 | `fabric-read-busy` | 192,332 | 164,894-198,198 | 355 | 10.36 |
| 14 | `rdma-send-busy` | 182,817 | 178,912-214,943 | 360 | 10.10 |
| 20 | `rdma-credit-busy` | 94,327 | 89,294-111,193 | 384 | 20.25 |
| 22 | `fabric-credit-busy` | 25,699 | 25,384-29,232 | 982 | 77.43 |

### Event-driven, blocking and adaptive

| Rank | Flavor | Echoes/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 2 | `rrsocket-fd` | 206,213 | 178,223-225,858 | 388 | 3.03 |
| 4 | `rdma-send-fd` | 202,303 | 196,438-211,731 | 380 | 4.38 |
| 5 | `rdma-read-fd` | 201,745 | 189,494-215,633 | 354 | 3.05 |
| 6 | `rrsocket` | 198,310 | 197,238-207,783 | 350 | 3.01 |
| 11 | `dpdk-adaptive` | 187,605 | 187,392-187,723 | 375 | 0.64 |
| 12 | `rdma-send` | 185,638 | 180,733-202,115 | 398 | 4.30 |
| 13 | `fabric-send` | 185,105 | 180,238-195,781 | 368 | 7.56 |
| 15 | `rdma-read` | 178,793 | 178,666-191,182 | 384 | 3.24 |
| 16 | `rsocket` | 177,474 | 176,328-197,316 | 410 | 2.21 |
| 17 | `fabric-read` | 177,429 | 169,086-215,020 | 402 | 5.47 |
| 18 | `tcp` | 154,121 | 148,320-159,516 | 455 | 6.36 |
| 19 | `rdma-credit-fd` | 94,877 | 90,970-117,268 | 393 | 3.19 |
| 21 | `rdma-credit` | 91,071 | 88,080-95,220 | 409 | 3.11 |
| 23 | `fabric-credit` | 23,341 | 23,311-23,613 | 808 | 12.00 |

## TLS gRPC, depth 4

### Continuous polling

| Rank | Flavor | RPC/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 1 | `rdma-credit-busy` | 24,793 | 23,275-28,469 | 369 | 77.44 |
| 2 | `rrsocket-busy` | 24,690 | 22,343-25,423 | 371 | 77.23 |
| 3 | `fabric-read-busy` | 23,837 | 21,179-24,580 | 398 | 83.48 |
| 4 | `rdma-read-busy` | 23,446 | 21,920-25,829 | 382 | 81.89 |
| 6 | `rsocket-busy` | 22,385 | 21,969-24,498 | 398 | 70.44 |
| 7 | `dpdk` | 22,280 | 22,249-22,291 | 391 | 89.13 |
| 17 | `rdma-send-busy` | 18,297 | 17,617-18,402 | 652 | 104.93 |
| 19 | `fabric-send-busy` | 17,975 | 17,538-18,115 | 604 | 110.52 |
| 23 | `fabric-credit-busy` | 14,068 | 13,697-14,148 | 695 | 141.46 |

### Event-driven, blocking and adaptive

| Rank | Flavor | RPC/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 5 | `rdma-read` | 22,579 | 21,178-23,686 | 383 | 20.52 |
| 8 | `rrsocket-fd` | 22,109 | 20,001-22,828 | 433 | 21.83 |
| 9 | `rdma-read-fd` | 21,850 | 17,932-22,100 | 468 | 21.12 |
| 10 | `rdma-credit` | 21,311 | 20,853-21,578 | 431 | 27.65 |
| 11 | `fabric-read` | 21,067 | 20,469-22,489 | 427 | 28.50 |
| 12 | `dpdk-adaptive` | 20,875 | 20,864-20,935 | 412 | 8.30 |
| 13 | `rdma-credit-fd` | 20,751 | 19,842-22,704 | 415 | 27.63 |
| 14 | `rrsocket` | 20,483 | 20,046-22,533 | 430 | 21.60 |
| 15 | `rsocket` | 20,211 | 19,895-21,406 | 457 | 21.61 |
| 16 | `rdma-send` | 19,709 | 16,507-20,259 | 545 | 34.72 |
| 18 | `tcp` | 18,042 | 17,429-19,536 | 507 | 26.28 |
| 20 | `fabric-send` | 17,676 | 17,013-18,158 | 607 | 39.97 |
| 21 | `rdma-send-fd` | 16,383 | 16,364-17,696 | 647 | 37.84 |
| 22 | `fabric-credit` | 15,423 | 15,097-16,034 | 736 | 35.88 |

## TLS gRPC, depth 32

### Continuous polling

| Rank | Flavor | RPC/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 1 | `fabric-read-busy` | 178,542 | 167,135-188,354 | 431 | 11.16 |
| 2 | `rrsocket-busy` | 155,607 | 152,807-157,997 | 618 | 12.60 |
| 6 | `rsocket-busy` | 141,866 | 139,986-149,340 | 581 | 12.66 |
| 12 | `rdma-send-busy` | 133,339 | 130,304-135,860 | 720 | 14.52 |
| 13 | `rdma-credit-busy` | 130,266 | 127,162-138,650 | 749 | 14.89 |
| 15 | `rdma-read-busy` | 116,257 | 112,532-123,527 | 738 | 16.72 |
| 18 | `dpdk` | 107,499 | 106,987-108,139 | 784 | 18.37 |
| 21 | `fabric-send-busy` | 103,888 | 99,622-107,390 | 712 | 19.06 |
| 22 | `fabric-credit-busy` | 103,817 | 101,298-108,671 | 873 | 19.17 |

### Event-driven, blocking and adaptive

| Rank | Flavor | RPC/s | Min-max | p99 us | CPU us/op |
|---:|---|---:|---:|---:|---:|
| 3 | `rrsocket` | 152,927 | 141,058-153,685 | 625 | 11.60 |
| 4 | `rdma-read-fd` | 143,937 | 139,696-145,047 | 672 | 11.86 |
| 5 | `rdma-send` | 143,723 | 138,192-144,062 | 689 | 11.71 |
| 7 | `rrsocket-fd` | 140,951 | 136,458-150,909 | 668 | 12.18 |
| 8 | `fabric-read` | 138,655 | 134,176-142,559 | 681 | 12.62 |
| 9 | `rdma-read` | 136,459 | 133,985-144,822 | 695 | 12.27 |
| 10 | `rdma-send-fd` | 133,921 | 128,844-145,564 | 689 | 12.69 |
| 11 | `rdma-credit-fd` | 133,876 | 117,421-135,370 | 829 | 12.46 |
| 14 | `rdma-credit` | 129,465 | 129,287-135,384 | 793 | 12.28 |
| 16 | `fabric-send` | 114,317 | 111,665-122,426 | 813 | 13.38 |
| 17 | `rsocket` | 112,144 | 111,861-122,913 | 967 | 12.93 |
| 19 | `tcp` | 104,474 | 100,882-105,340 | 1,014 | 16.14 |
| 20 | `dpdk-adaptive` | 104,277 | 102,895-104,544 | 653 | 5.45 |
| 23 | `fabric-credit` | 89,459 | 84,430-95,175 | 1,215 | 13.62 |

## Validation

There were 138 echo and 138 TLS gRPC trials: **39,374,189 echoes and
30,819,865 RPCs**, zero client request errors. All 276 had successful
endpoint exits and server readiness and shutdown events. No measurements
from the [interrupted study or its follow-ups](../../investigations/matched-echo.md) were
included. Offline replay of all three archives reproduced all six CSV
and Markdown files byte for byte.

### Libfabric credit-ring counters

Only `fabric-credit` and `fabric-credit-busy` showed MANA receiver-not-ready
(RNR) or requester timeout increments. Each of their 24 trials recorded
two client requester RNRs. Thirteen trials also recorded timeouts.
Across the **other 216 RDMA trials**, neither host showed any of these
increments. Counts below combine both libfabric credit-ring polling modes.

| Load | Trials | Client requester RNR | Server responder RNR | Client requester timeouts |
|---|---:|---:|---:|---:|
| Echo, depth 4 | 6 | 12 | 14 | 2 |
| Echo, depth 32 | 6 | 12 | 14 | 2 |
| TLS gRPC, depth 4 | 6 | 12 | 16 | 4 |
| TLS gRPC, depth 32 | 6 | 12 | 18 | 6 |
| Total | 24 | 48 | 62 | 14 |

Do not add requester and responder counts: the two sides may observe
the same event. All 6,720 port counter readings matched independent
snapshots. In the client's separate 250 ms monitor, the second RNR
increment was first visible in the same sample as the second connection's
ready-to-use (RTU) message in all 24 trials. That suggests investigating
startup first. These are port-wide counters, not per-connection traces;
they do not establish a cause for the low depth-32 echo throughput.

### Lifecycle checks

- Trial 9 (`rrsocket` echo at depth 4) paused collection. Both peers sent
  and received two disconnect requests but only one reply each. The
  harness had assumed every crossed request required a separate reply.
  After verifying the matching peer counts, logs, exit statuses and
  unchanged hardware counters, the controller retained the original
  result once and continued at trial 10. No replacement trials ran.
- TCP servers logged 12 peer resets across all six TCP echo trials. The
  client stops reading at cutoff, without an additional drain. Successful
  gRPC results do not establish TLS `close_notify`.
- All 24 DPDK trials used both queues on both endpoints, one connection
  per queue. The compact-if-low policy was enabled but **all 48 checks
  skipped compaction**. The lowest candidate counts were 258 blocks on
  the server and 18 on the client, above the four-block threshold. This
  run does not show that compaction prevented failures.
- Both secondary NICs returned to Linux after every handoff. No new
  kernel warnings, retry exhaustion, fatal hardware errors or leaked
  RDMA resources were observed. Kernel taint stayed at 0 on the server
  and 512 on the client. Temporary binaries were removed and installed
  hashes were unchanged.

## Reproduction

The [UK South pair](README.md#test-environment) ran Ubuntu 26.04.1 LTS
on `Standard_F2als_v7`, kernel `7.0.0-1024-azure`, with 128 reserved
2 MiB hugepages per VM. Kernel TCP and DPDK used the secondary network;
RDMA used the primary MANA port. These are end-to-end path comparisons.
All verbs flavors used the private CQ rearm backport. Only reference
`rsocket` loaded the patched librdmacm. XDP was excluded because of the
[kernel issue](README.md#af_xdp-kernel-warning).

The following commands reproduce the grids on prepared hosts using
controller `4d1ac19` and its pinned submodules. Five credit-ring flavors
were subsequently retired; current controllers can still replay these archives. Use
`--dry-run` for an offline preview. Echo diagnostics were off across all
flavors to match the older installed DPDK pair; achieved per-connection
depth and reply gaps were not measured. `--dpdk-compact` can trigger
host-wide [memory compaction](../../../../dpdk.md#conditional-memory-compaction).

```sh
verbs=rsocket,rsocket-busy,rdma-read,rdma-read-fd,rdma-read-busy,rdma-send,rdma-send-fd,rdma-send-busy,rdma-credit,rdma-credit-fd,rdma-credit-busy,rrsocket,rrsocket-fd,rrsocket-busy,fabric-read,fabric-read-busy,fabric-send,fabric-send-busy,fabric-credit,fabric-credit-busy
just bench sweep --profile smoke --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4,32 --threads 2 --warmup 1 --duration 3 \
    --repeats 3 --flavor "$verbs" --mana-counters
just bench sweep --profile smoke --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4,32 --threads 2 --warmup 1 --duration 3 \
    --repeats 3 --flavor tcp
just bench sweep --profile smoke --workload echo,grpc --payload 64 \
    --connections 2 --in-flight 4,32 --threads 2 --warmup 1 --duration 3 \
    --repeats 3 --flavor dpdk,dpdk-adaptive --dpdk-compact
```

Rather than run the sweeps sequentially, the controller interleaved
their trials in three rounds. Blocks A/B/C/D were echo 4, gRPC 32,
echo 32 and gRPC 4, respectively. Round orders were ABCD, CDAB and DCBA.
For each block in A/B/C/D order, Python `Random(20261228)` shuffled a
fresh copy of the registered flavors from `bench/grid.py` at `4d1ac19` in
declaration order, excluding XDP, using the same generator across blocks.
Each block's order rotated left by 8 positions per subsequent round.

<details>
<summary>Measured versions and SHA-256 digests</summary>

Controller `4d1ac19`, native RDMA `6473a70`, libfabric-io `cedfc20`,
dpdk-net `6c8cfe0`. The temporary unprivileged TCP/verbs release binaries
matched the [five-flavor study](../../investigations/matched-echo.md#completed-five-flavor-study).
The installed DPDK 25.11.3 pair matched the [gRPC efficiency deployment](README.md#measured-software);
the root-owned supervisor and DPDK handoff helper matched `a37e52c`.

```text
38488e848180a6dcb7afc33a15b6a47cb8b1803521d8c7574bfe258fa99072de  rdma-bench-server
30b5f336a2952569e11cefe728de2f353b91850a4fc9e6db1d795481afa27d3a  rdma-bench-client
eb150006865c06af0d0fad4fc024e907f0e85ef0961edef8e8dd8d021329683d  libfabric-bench-server
175e6fbab79917f1b2342857fb4f71d910ee8fb145764bb68b25eb0c357681e4  libfabric-bench-client
9aa7983ca64c6eb6a67356cfcf654142b4ec1dfbe256c7be6c543561d8299584  dpdk-bench-server
85685515098961f40ab5b909daaa70a789e360a685f4c52f9a7341f5ad4a706a  dpdk-bench-client
```

</details>
