# Azure MANA on Standard_F2als_v7: December 24-29, 2026

This archive records the settings and binaries used for these measurements.
Some flavors have since been retired. See the [environment guide](../../README.md)
for new runs and the [investigation index](../../investigations/README.md)
for the experiments linked below.

| Date (UTC) | Report | Samples |
|---|---|---:|
| 2026-12-29 | [Depth 32: rsocket versus read-ring](matched-depth32.md) | 108 completed trials across 18 flavors, including a [12-trial DPDK follow-up](matched-depth32.md#dpdk-follow-up) after a client reboot |
| 2026-12-29 | [Matched echo and TLS gRPC across 23 flavors](matched-flavors.md) | 276 fresh trials; [RNRs and requester timeouts](matched-flavors.md#libfabric-credit-ring-counters) confined to libfabric credit-ring runs |
| 2026-12-28 | [Conditional compaction before DPDK handoff](../../investigations/matched-echo.md#automated-compaction-follow-up) | Two separate two-queue startup checks; one compaction and three skips across both hosts |
| 2026-12-28 | [Interrupted 23-flavor rerun](../../investigations/matched-echo.md#partial-rerun) | 11 depth-4 echo samples including `rsocket` and `rrsocket`; [DPDK subchannel allocation failed](../../investigations/matched-echo.md#dpdk-startup-failure) on attempt 12 |
| 2026-12-28 | [Matched 64-byte echo at depths 4 and 32](../../investigations/matched-echo.md#completed-five-flavor-study) | 30 trials across TCP and native/libfabric SEND/RECV and read-ring; no RDMA RNRs or timeouts observed |
| 2026-12-28 | [SEND/RECV readiness and pipeline sizing](../../investigations/send-recv.md) | 12 echo and four TLS gRPC pairs; no RNRs observed with depth-sized pools |
| 2026-12-28 | [Native depth-32 balanced repeat](../../investigations/read-ring-scaling.md#native-depth-32-balanced-repeat) | Eight timing and eight diagnostic pairs; earlier loss did not reproduce |
| 2026-12-28 | [Integrated tag 8 and LFR2](../../investigations/read-ring-scaling.md#integrated-read-ring-comparison) | 36 pairs; no new-protocol RNRs or long stalls, 11/12 throughput targets met |
| 2026-12-28 | [Libfabric token preposting](../../investigations/read-ring-scaling.md#libfabric-token-preposting) | Eight prototype runs, one failed baseline attempt; [128 LFR1 connections](../../investigations/read-ring-scaling.md#lfr1-verification) without RNRs or retries |
| 2026-12-27 | [Native setup retry exhaustion](../../investigations/setup-retries.md) | Three traced failures after recent CM port reuse; 576 reuses at about 52 s and 576 paired fresh controls passed |
| 2026-12-27 | [Read-ring connection scaling and TLS gRPC](../../investigations/read-ring-scaling.md) | 92 accepted runs, two native setup failures; [teardown diagnosis](../../investigations/read-ring-scaling.md#libfabric-grpc-release-experiment) and [12-run wrapper comparison](../../investigations/read-ring-scaling.md#libfabric-wrapper-fix) |
| 2026-12-27 | [Early read-ring feedback](../../investigations/reposts.md#early-feedback-experiment) | 36 threshold probes and 60 fresh confirmations |
| 2026-12-27 | [Independent read-ring repost counters](../../investigations/reposts.md) | 96 discovery runs and 32 fresh confirmations |
| 2026-12-27 | [Read-ring sender notification guard](matched.md#sender-guard-experiment) | 64 runs comparing on-pressure and half-window head refresh against unguarded controls |
| 2026-12-27 | [Read-ring stall investigation](matched.md#read-ring-stall-investigation) | 32 paired-test runs with 44 vs 258 posted notification receives |
| 2026-12-27 | [Matched echo and TLS gRPC across six transport families](matched.md) | 78 latency and 144 worker-scaling samples |
| 2026-12-27 | [Native rrsocket vs librdmacm rsocket](../../investigations/rrsocket.md) | 72 accepted echo and gRPC timings, two failed attempts, 40 FIFO measurements and separate shutdown checks |
| 2026-12-27 | [rrsocket busy polling](../../investigations/ring-posting.md#rrsocket-busy-polling) | 64 timed echo runs and four separate profiling runs |
| 2026-12-27 | [Two-region credit ring experiment](../../investigations/ring-posting.md#two-region-credit-ring) | 87 echo measurements and nine patterned smokes |
| 2026-12-27 | [Send depth and receive coverage](../../investigations/ring-posting.md#send-depth-and-receive-coverage) | 107 instrumented echo measurements, 26 confirmations and 12 response-checked smokes |
| 2026-12-26 | [Rsocket and native RDMA read rings](../../investigations/ring-posting.md) | Matched study: 135 echo and 30 TLS gRPC measurements, 18 sustained echo confirmations and ten response-checked smokes. [Supporting experiments](../../investigations/ring-posting.md#what-the-controlled-experiments-established) reported separately. |
| 2026-12-25 | [Peak gRPC payload bandwidth: 64 KiB](grpc-peak-bandwidth.md) | 310 accepted in seven completed searches |
| 2026-12-25 | [Peak gRPC throughput: 64 B](grpc-peak-throughput.md) | 325 accepted in seven completed searches |
| 2026-12-25 | [Client CPU efficiency: fixed-rate unary gRPC over TLS](grpc-efficiency.md) | 72/72 matched |
| 2026-12-25 | [Latency: unary gRPC over TLS](grpc-latency.md) | 27/27 |
| 2026-12-25 | [Peak bandwidth: 64 KiB echo](peak-bandwidth.md) | 322 accepted in eight completed searches |
| 2026-12-25 | [Client CPU efficiency: 64-byte echo](efficiency.md) | 54/54 matched |
| 2026-12-25 | [Peak throughput: 64-byte echo](peak-throughput.md) | 304 accepted in eight completed searches |
| 2026-12-25 | [Latency: 64-byte echo](latency.md) | 18/18 |
| 2026-12-24 | [Busy-poll latency: 64-byte echo](latency-busy.md) | 15/15 |

All latency studies used **one connection at in-flight depth 1**: one
outstanding echo request or unary RPC across the entire client. The
read-ring depth of 43 below is a transport setting, not the request depth.

## AF_XDP kernel warning

**Treat the XDP latency rows as provisional.** Both hosts logged
`page_pool/helpers.h:297` warnings in `__xdp_return` during every XDP
sample in these studies: three busy latency runs, three adaptive latency
runs and 15 peak probes. The server logged 1,024 warnings at the start of
each adaptive run, matching the VF's 1,024-entry RX ring. This is distinct
from the 256-entry AF_XDP socket ring. Zero socket drops do not rule it out.

The trace (`mana_run_xdp` through `__xsk_map_redirect` to `xdp_return_buff`)
matches [the upstream MANA fix](https://git.kernel.org/stable/c/67869597fab06abaa5b977cb7004532269fc960b)
for [CVE-2026-143214](https://www.cve.org/CVERecord?id=CVE-2026-143214).
Pre-allocated RX buffers were returned as page-pool buffers even though
they were allocated outside the pool. The fix distinguishes the two memory
models. Neither the installed `linux-azure` 7.0.0-1024.25 headers nor the
7.0.0-1027.28 candidate headers showed the additional RX queue information
used by that fix. Verify the fix on both hosts and repeat the measurements
with clean kernel logs before using XDP for comparisons. Tracked in
[net-bench #15](https://github.com/youyuanwu/net-bench/issues/15).

## Test environment

Two Azure `Standard_F2als_v7` VMs in UK South ran a separate client and
server. Each had two physical AMD EPYC 9V45 cores, no SMT, one NUMA node
and 3905 MiB of guest-visible RAM. Both ran Ubuntu 26.04.1 LTS with kernel
`7.0.0-1024-azure`. Latency and efficiency used one worker per endpoint.
Peak discovery tested one and two workers per endpoint.

The three RDMA paths used the primary NIC's MANA RoCEv2 port
`roceP30832p0s0/1`. Kernel TCP, DPDK and AF_XDP used the dedicated secondary NIC on
each VM. The two NICs share a MANA PCI function. These are end-to-end
comparisons across different network paths, not just different APIs.

| Path | Configuration on both hosts |
|---|---|
| Kernel TCP | Tokio, TCP_NODELAY |
| Native RDMA | rdma-io v3 read-ring, 4096-byte maximum message, depth 43 |
| Libfabric | libfabric 2.1.0, verbs provider, read-ring, 4096-byte maximum message, depth 43 |
| Rsocket | librdmacm, blocking `rpoll` in `latency` and `efficiency` or zero-timeout `rpoll` on the shared Tokio runtime in `latency-busy` and `peak` |
| DPDK | 25.11.3, NetVSC with MANA VF, one queue per worker starting at lcore 0, 1024 RX and 1024 TX descriptors requested per queue |
| AF_XDP | Native XDP attachment, copy mode, one queue per worker, 256 descriptors and 512 frames per direction, no worker pinning |

Both echo latency studies and the original 64-byte peak searches reserved
1,024 2 MiB hugepages per VM (2 GiB). The DPDK-only follow-up, echo efficiency,
64 KiB echo bandwidth and all gRPC studies used 128 pages (256 MiB), leaving more ordinary
memory available for [VMBus channel rings](peak-throughput.md#nic-failures-and-recovery).

**These are not stock rdma-core results.** Both VMs had Ubuntu rdma-core,
ibverbs-providers, libibverbs and librdmacm `61.0-2ubuntu3`. All three RDMA
paths used the [private MANA CQ rearm backport](../../../../../README.md#azure-mana-smoke-checks)
(`2e9811b6`). Only rsocket also used the [patched librdmacm](../../../../../infra/mana_rsocket.patch)
with inline data disabled and the address and key initialized for empty
control writes.

## Measured software

All studies used the same hosts and RDMA runtime libraries. The
[native ring experiments](../../investigations/ring-posting.md), [rrsocket comparison](../../investigations/rrsocket.md),
[matched scoreboard](matched.md) and [repost counter prototype](../../investigations/reposts.md)
used newer endpoints and record their revisions and hashes separately.
The tables below describe
the December 24-25 studies. The gRPC
latency study used release builds of all three endpoint pairs from the
sources committed in `65504e8`. The gRPC efficiency study kept those
servers and updated only the three clients for pacing. Both gRPC peak
studies reused the efficiency deployment without pacing or redeployment.
For echo, the native pair (TCP, native RDMA and rsocket)
was built from net-bench `867d893712a525a79991938e20bd538a2cd49991`.
The libfabric echo binaries matched those from the
`9bcff6230d53ce12475374f296f39937d1d46b96` collection by SHA-256.

| Case | net-bench controller | DPDK and XDP endpoints |
|---|---|---|
| Both gRPC peaks | `069154c7365b093658614bccf59ac3be485c127b-dirty` ([controller fingerprint](#grpc-peak-searches)) | DPDK hashes matched gRPC efficiency; XDP not run |
| gRPC efficiency | `ce2475b3b2c942aac66ab24748b51b44ace51051-dirty` ([source fingerprint](grpc-efficiency.md#reproduction)) | Paced DPDK client, gRPC latency server; XDP not run |
| gRPC latency | `65504e81bcfe549652d167dca639c9548a440b51` | DPDK built from the sources in this revision; XDP not run |
| 64 KiB `peak` | `410d31be1371e7a48fb352efdebed18aa824d216-dirty` ([controller fingerprint](peak-bandwidth.md#reproduction)) | DPDK hashes matched `latency`; XDP not run |
| DPDK-only `peak` and `efficiency` | `6b1459e770a393ad56f73fed2c46e05fd338dfa6` | DPDK hashes matched `latency`; XDP not run |
| Original `peak` searches | `0502c6fe0bd0a7a8fa32290f1980d6fbb784dbe5-dirty` ([controller fingerprint](peak-throughput.md#reproduction)) | Same hashes as `latency` in the interrupted search only; neither ranked in those searches |
| `latency` | `5e5293f3806b8a1afd2613ef254153fbd7641350` | Built from the sources in this revision with adaptive polling support |
| `latency-busy` | `867d893712a525a79991938e20bd538a2cd49991` | Binaries matched the `9bcff62` collection; benchmark crates and measurement code were unchanged |

| Submodule | Commit |
|---|---|
| rdma-io | `e9a58a585d09c07c72b9582544aaf3261bf81ac2` |
| libfabric-io | `7f0f79ca928c1b59e8e4e5008e2c2eab56b1324d` |
| dpdk-net (64 KiB echo `peak`, all gRPC studies) | `6c8cfe0ce3e35c9c71d985f532a7725921336fa6` (same source tree as `30b6750`) |
| dpdk-net (`latency`, 64-byte `peak`, `efficiency`) | `30b67508534287e11dd008ea1e8c0f14b0946528` |
| dpdk-net (`latency-busy`) | `57b0511ea2ddefdb220987947d4e85e93fe4e582` |
| xdp-net | `70c1f772ec0eac7464ae350b58e7b15897004aac` |

<details>
<summary>Deployed SHA-256 digests (libraries identical on both hosts)</summary>

gRPC efficiency and peak clients:

```text
110fef2c2bab38a0ee49e914f12fcfefcb2c2812c9810d486f9f20055be55661  rdma-bench-client
c1ec382e9f3286b2ebfaf6f0bb27e02bed58c72b108b7032217198f3f6ccb434  libfabric-bench-client
85685515098961f40ab5b909daaa70a789e360a685f4c52f9a7341f5ad4a706a  dpdk-bench-client
```

gRPC latency endpoints (servers used for all gRPC studies):

```text
d5efd4cee107283d4867a2a3ee0835d4aaea35cf0bd0824fd32b9bd65800c402  rdma-bench-server
a4d1d00810dd9ba7efda52d933e9ef9572c15570138e9aee99be4f310d0eb293  rdma-bench-client
fbb7fe0b151b3a89225877138bb57f505f30937c6c4bd358941c9d8ac0a7e76b  libfabric-bench-server
65a9770a93b030183f31859ad0b8380816084d82e2453a6e67ce9547ef1a381f  libfabric-bench-client
9aa7983ca64c6eb6a67356cfcf654142b4ec1dfbe256c7be6c543561d8299584  dpdk-bench-server
09bacd9cba339787da99d5115b715ded6701137f67d8e3b351b6e5a1e1b1f2fb  dpdk-bench-client
```

Echo endpoints and shared runtime libraries:

```text
fe3897e6954d245e157e6c9087707f3f4112ae9b5bbc6b84b8196560609a51b1  rdma-bench-server
6dc624246bb466f28d247f11972b9934a3aa01974ff9bda4e6ec6d454109143c  rdma-bench-client
3f6743e7faedd37caf3e42bd69664a1e14ec2583425555829fea98cd804b83eb  libfabric-bench-server
2d0c7ac8c9a69181abd12429dd1afd7b1295cda95598765edb85c04ee4baa728  libfabric-bench-client
cb7a09d780dea4e14039b16cd87d0fde4b89fa737204c2c217514e8f0d4ae965  libfabric.so.1
090d7fdf900a1d1ca6865f584feaf398f208e8fc107d673456bede32b0b6b59c  libmana-2e9811b6-rdmav59.so
f54a5f9e953df23cc39d2a614037205567b2444124c35d1a07023ec857788615  mana-rsocket/librdmacm.so.1
```

`latency`:

```text
af96ffa69b90e8692e4c53f3bc4f76ffe78523392dee3934f1f7b5114ff3774d  dpdk-bench-server
4026bd471109f6e78f9191e669f374991d973cc2acc12da5c74a8ca7f998c5ad  dpdk-bench-client
d7cf50569b7bdfd4beb2b33ca4752b37189951b6a08bd037a20ef47475d895ff  xdp-bench-server
c61a3212f11e0cf112cb2af4b11ad702d5a9a665ccd9f040d8652faba8b81ccb  xdp-bench-client
```

`latency-busy`:

```text
bade7423d209ee787be7298164fb5d87a686215a6b393a9df47d9dffad6ac757  dpdk-bench-server
ffe7987c7bd09096292befe76414a93eaae600577c73360de6b998f6db1dc51b  dpdk-bench-client
8975ae2fae6e73114e8ad3bdae86c2cd0dd425054d6e0bbb7b61ff5280da3b49  xdp-bench-server
29275821c09b74fb5eeab8bd100a34dbbe9a8264dce284355d8e40b664843013  xdp-bench-client
```

</details>

## gRPC peak searches

Each flavor ran independently on both hosts over SSH. The workload was
unpaced unary `SayHello` over HTTP/2 and TLS (Tonic 0.14.11, OpenSSL 3.5.5).
The client established the connections before warmup. Each reply contained
the request name prefixed by `Hello `. DPDK ran Hyper HTTP/2 on each
socket's owning queue; the other clients used Tonic channels.

The [peak controller](../../../../../README.md#peak-discovery) measured each
eligible load once (1 s warmup, 1 s measured). At the fastest probe's
worker count it tried adjacent integer midpoints, varying connections or
depth separately. The two fastest distinct probes advanced to three fresh
runs each (2 s warmup, 5 s measured). The highest confirmation median
won. No discovery, refinement or interrupted-search result entered a
confirmation median. Each metric is a separate median, not a pooled
percentile. CPU and latency are client-side.

The peak extension was uncommitted on `069154c` during both studies.
The controller fingerprint, including tracked tests, matched before and
after the campaign. Reproduce it from the repository root:

```sh
git ls-files -z -- bench | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum
# e2ed3ce328ed6c5f9dea78fcf1d1a3827453b2ac91100a70bcf1107e44ab9782
```
