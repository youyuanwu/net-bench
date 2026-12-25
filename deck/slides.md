<!-- .slide: class="cover" data-background-color="#10283a" -->

##### net-bench / Developer talk

![Two network adapters exchanging packets between registered memory regions](diagrams/nic.svg)

# RDMA for *Rust services*

Follow a request from a Tokio stream to the network card, then measure the cost against TCP.

Youyuan Wu / rust-rdma-io

Note:
Start with a service that already works over TCP. What changes if we keep the protocol but replace the byte transport?

---

##### 01 / Data movement

## What changes below a socket?

With hardware **Remote Direct Memory Access**, the network card can move bytes between registered buffers without traversing the kernel TCP stack.

| | Kernel TCP | Hardware RDMA |
|---|---|---|
| Submit | Write to a socket | Post work to a queue pair |
| Place bytes | Kernel socket buffers | Registered memory |
| Learn progress | Socket readiness | Completion queue entries |

> The kernel still helps with setup. The application still pays for framing, buffer management and completion processing.

Note:
An RDMA-capable network adapter is often called an RNIC. Kernel bypass describes the hardware data path. It does not imply that an application stream performs no copies, or that every workload gets faster.

---

##### 01 / Data movement

## A request needs three resources

1. **Memory region (MR)**\
   Register a buffer with the adapter. For remote access, grant the appropriate permissions and share a remote address and key.

2. **Queue pair (QP)**\
   Post work to the send queue. The receive queue holds buffers or notification requests prepared by the peer.

3. **Completion queue (CQ)**\
   Poll entries to learn which operations finished and whether they succeeded. Only then can the owner safely reuse the relevant buffers.

Note:
Registration establishes the adapter's access to memory. A SEND does not need a remote payload key. A local send completion does not mean the remote application has processed the request.

---

##### 01 / Data movement

## Who chooses where the bytes land?

![SEND places bytes in the next posted buffer. RDMA WRITE targets a remote address. RDMA READ brings bytes back to the initiator.](diagrams/verbs.svg)

Plain READ and WRITE bypass the peer CPU. **WRITE with immediate** also signals the peer and consumes a posted receive.

Note:
Arrows show payload direction, not the initiating request. For READ, the initiator requests data and the peer adapter returns it.

---

<!-- .slide: class="pair" -->

##### 01 / Data movement

## From placement to notification

- ### SEND / RECV
  1. The receiver posts a free buffer.
  2. The sender posts a SEND. The peer adapter fills the next buffer.
  3. The receiver reads its completion, consumes the bytes and reposts the buffer.

- ### WRITE with immediate
  1. The receiver shares a ring and posts notification receives.
  2. The sender selects an offset, writes the bytes and signals their location.
  3. The receiver checks the range, consumes the bytes and returns capacity.

> Direct placement does not make the Rust stream zero-copy. The reader copies validated bytes out of remotely writable memory.

Note:
The immediate value carries an offset and length for ring data. Reposting a notification receive and freeing ring space are distinct operations.

---

##### 02 / Native streams

## Three ways to return capacity

Each protocol delivers ordered bytes. **When can the sender reuse space?**

| Protocol | How space returns | What to check |
|---|---|---|
| **SEND/RECV** | Peer reposts a buffer | SEND must fit a posted slot. |
| **Credit ring** | Peer sends a count of released records | Requires free bytes and a record credit. |
| **Read ring** | Sender reads the peer’s head offset | Requires outbound READs. |

> Pick the same protocol at both ends. A stream read can split one write or combine several writes.

Note:
Start with SEND/RECV for portability, including iWARP. Both rings place bytes using WRITE with immediate. The credit ring uses a READ during its finish barrier, even though it pushes credits during normal traffic.

---

##### 02 / Native streams

## Push credits or pull the head?

![Credit ring: reader sends the writer a released count. Read ring: writer reads a four-byte head published by the reader.](diagrams/rings.svg)

Both writers can pipeline work. A credit update can release several records; a head sample can refresh space for several WRITEs.

Note:
Here the arrows show who issues each operation. On the right, the READ request goes to the reader's NIC and the sampled offset comes back. The writer can use cached capacity in between samples.

---

##### 02 / Native streams

## Polling is a separate decision

| Completion mode | What the driver does | Cost to watch |
|---|---|---|
| **Dedicated FD** | Parks on notifications with a CQ pair per connection | More queues as connections grow |
| **SharedFd** | Parks on notifications with one CQ pair per driver | Shared capacity and failure domain |
| **Busy-poll** | Repeatedly polls shared queues instead of parking | CPU time even when there is no work |

> For a controlled experiment, change only the completion mode. Keep the transport, load and worker budget fixed.

Note:
FD means file descriptor. An event tells the driver to check its completion queue; it is not itself a completion. Busy polling supports echo and gRPC.

---

##### 02 / Native streams

## Shared queues have a hard limit

For a native read ring with pipeline depth **43**, each connection reserves **45 receive entries**. Consider a device with a 2,048-entry CQ limit.

![32 connections need 1,440 entries; 45 need 2,025; 64 need 2,880.](diagrams/queue-budget.svg)

> At 64 connections the default would exceed the limit. A depth of 16 would need 1,152 entries. Check both endpoints with `--preflight`.

Note:
These are calculated queue reservations, not measured performance. Adaptive native sizing selects depth 16 at in-flight one. A workload also needs enough queue pairs, registrations, locked memory and other resources.

---

<!-- .slide: class="dark layers" data-background-color="#10283a" -->

##### 03 / Rust integration

## The service keeps its byte stream

- **Service** Application framing, HTTP/1.1 or tonic gRPC
- **Tokio I/O** AsyncRead + AsyncWrite · optional TLS adapter
- **rdma-io v3** Concrete stream + connection driver
- **RDMA driver** Completion queues · queue pairs · memory
- **rdma-io-sys** libibverbs / librdmacm / hardware provider

Note:
Unlike the TCP case, the caller owns progress. The connection driver advances its stream protocol; the shared RDMA driver polls the NIC. Both must run concurrently with the application.

---

<!-- .slide: class="dark" data-background-color="#10283a" -->

##### 03 / Rust integration

## Open a v3 stream

```rust
use rdma_io::v3::{RdmaDriver, TokioReactor, resolve_context};
use rdma_io::v3::stream::{SendRecvConfig, SendRecvStream};

let ctx = resolve_context(&TokioReactor, addr).await?;
let (handle, driver) = RdmaDriver::builder()
    .reactor(TokioReactor).build(ctx)?;
let progress = tokio::spawn(driver.run());

let (mut stream, connection) =
    SendRecvStream::connect(&handle, addr, SendRecvConfig::default()).await?;
let transport = tokio::spawn(connection);
```

Resolve the route, then keep **both tasks** alive while the stream is in use.

Note:
This is the success path inside a Tokio async function. The address is a SocketAddr. On the server, use handle.listen and SendRecvStream::accept with matching configuration.

---

<!-- .slide: class="dark" data-background-color="#10283a" -->

##### 03 / Rust integration

## Check the reply, then drain

```rust
use tokio::io::{AsyncReadExt, AsyncWriteExt};

stream.write_all(b"ping").await?;
let mut reply = [0; 4];
stream.read_exact(&mut reply).await?;
assert_eq!(&reply, b"ping");

stream.shutdown().await?;
drop(stream);
transport.await??;
handle.shutdown();
progress.await??;
```

Join the connection **before** stopping the driver. Set deadlines for setup and shutdown.

Note:
This example owns a single connection. Do not shut down a shared driver while other streams still need it. A successful local drain does not independently verify the peer's TLS shutdown.

---

<!-- .slide: class="dark" data-background-color="#10283a" -->

##### 03 / Rust integration

## Give tonic a connection factory

```rust
let connector = RdmaConnector::new(move |addr| {
    let driver = handle.clone();
    let tasks = tasks.clone();
    async move {
        let (stream, connection) =
            SendRecvStream::connect(&driver, addr, config).await?;
        tasks.lock().unwrap().spawn(connection);
        Ok(stream)
    }
});
let channel = endpoint.connect_with_connector(connector).await?;
```

The RPC service stays the same. Register **every** connection driver, including reconnects. The server uses `RdmaIncoming`.

Note:
Here handle and tasks are clones reserved for the factory. The supervisor retains its own handles, checks the Tokio JoinSet and shuts down the driver. The snippet omits TLS for clarity; net-bench uses OpenSSL TLS on both gRPC paths.

---

##### 04 / Measurement

## Default paths through net-bench

| Flavor | Data path | Workloads |
|---|---|---|
| `tcp` | Kernel sockets with Tokio | Echo, gRPC, HTTP/1.1 |
| `rdma-read` | Native v3 read ring, SharedFd | Echo, gRPC, HTTP/1.1 |
| `fabric-read` | Libfabric read ring, shared Tokio scheduling | Echo, gRPC |
| `rsocket` | librdmacm rsockets, blocking polling driver | Echo, gRPC |
| `dpdk` | DPDK TCP, busy polling | Echo, gRPC (remote) |
| `xdp` | AF_XDP TCP, busy polling | Echo, gRPC (remote) |

> Shared Tokio scheduling and native SharedFd are different choices.

Note:
The latency case uses the first four paths plus dpdk-adaptive and xdp-adaptive. After eight idle turns, DPDK arms RX interrupts and XDP waits for socket readiness. The latency-busy case uses rdma-read-busy, fabric-read-busy, rsocket-busy, DPDK and XDP at the same load. Efficiency and echo sweeps default to the six paths in the table. Local runs omit DPDK and XDP. On affected MANA hosts, both rsocket modes need the CQ rearm backport and the patched librdmacm.

---

##### 04 / Measurement

## Compare completion modes

Use one worker per endpoint to compare shared and dedicated completion queues.

```sh
just bench sweep --local --device rxe0 --threads 1 \
  --flavor rdma-read,rdma-read-fd,fabric-read --payload 64 \
  --connections 4 --in-flight 4
```

- **rdma-read** shares a completion queue pair across connections.
- **fabric-read** can schedule both on the worker pool. It requires a thread-safe provider.
- **rdma-read-fd** is the native dedicated FD read-ring control at the same load.

Note:
The --local flag places both processes on one machine, pinned to separate physical cores. Libfabric uses the shared Tokio scheduler, not native SharedFd.

---

##### 04 / Measurement

## Where should you test?

| Environment | What it tests | Where to start |
|---|---|---|
| **TCP loopback** | Workload, TLS and reporting | Local smoke test |
| **SIW** | Software iWARP, native SEND/RECV | Library integration tests |
| **RXE** | Software RoCE, including ring protocols | Local pinned processes |
| **Azure MANA** | Hardware RoCEv2 and cross-host cost | Two Guest RDMA VMs |

> Test correctness with software providers. Measure performance on the target hardware.

Note:
The local benchmark runner requires an active RXE link for non-TCP workloads. SIW is a library CI path, not an alternative for the benchmark's local rings.

---

##### 04 / Measurement

## Verify the path before the sweep

On an existing Azure Guest RDMA pair, check the private route, the device and the capacity of both endpoints.

```sh
just inventory-refresh
just prepare-rdma
just rping-test
just deploy
just bench collect --profile smoke --preflight \
  --flavor tcp,rdma-read,fabric-read,rsocket
```

> Check the exclusions. On affected MANA hosts, `just deploy` automatically stages and verifies the RDMA libraries.

Note:
Set AZURE_RESOURCE_GROUP first. Preparation checks provider compatibility. Deployment builds the required libraries on the controller and verifies them on both hosts. Discovery only reads the deployment. Only rsocket uses the private librdmacm. Use --dry-run for a fully offline plan.

---

##### 04 / Measurement

## Depth controls outstanding work

Keep the connection count fixed. Each bar spans one request and its reply.

![At depth one four requests wait for each other. At depth four the four requests overlap on one connection.](diagrams/depth.svg)

Overlap can hide round-trip time. Once queues fill, extra depth can raise p99 without increasing throughput. HTTP/1.1 stays at depth one.

Note:
This is a timing illustration, not measured speedup. At saturation, total outstanding capacity is connections multiplied by per-connection depth. Change one axis at a time.

---

##### 04 / Measurement

## Keep the comparison fair

1. **Choose a workload.** Echo measures complete byte replies. gRPC adds HTTP/2 and TLS on all paths. HTTP/1.1 uses TLS on kernel TCP and non-busy native RDMA.

2. **Hold the load constant.** Match payload, connections, depth, workers and provider. Use the same warmup and measurement window.

3. **Choose what to optimize.** Compare throughput at saturation, or compare client CPU and tail latency at a fixed offered rate.

> A fast TCP run at a different load is not a matched control.

Note:
Use `collect` for named echo cases or `sweep` for custom loads. Both profiles run the two latency cases by default: smoke runs each flavor once, standard three times. Run `efficiency` separately at one explicit rate. Compare medians at matching loads. Use `peak` for echo or `peak --workload grpc` for unary RPCs over TLS. Only fresh confirmations count toward the ranking. gRPC bandwidth counts the request payload once per completed RPC.

---

##### 04 / Measurement

## Run a matched-rate experiment

```sh
just bench sweep --workload echo --flavor tcp,rdma-read-fd,rdma-read \
  --threads 1 --payload 64 --connections 4 --in-flight 4 \
  --rate 1000 --repeats 3
```

**1,000 requests/s total** means 250 per connection. Latency starts at the scheduled issue time, so queuing delay counts.

| Check | Interpretation |
|---|---|
| Throughput | 950–1,050 req/s is within the ±5% target band |
| CPU µs/op | Only in-band repeats, with an in-band median |
| p99 latency | Check tail cost alongside achieved throughput |

Note:
Use --dry-run to preview. A missed target is not a zero-cost result. For several offered rates, the report includes observed CPU and latency even for missed targets. Paced runs support echo, gRPC and HTTP/1.1. HTTP/2 streams share the per-connection rate.

---

<!-- .slide: id="results" -->

##### 04 / Measurement

## Compare a collection

Azure MANA · stock provider · median of 3 runs · 23 Dec 2026

Historical labels: `rdma` used dedicated FD and `rdma-shared-fd` used SharedFd.
`fabric-busy` is now `fabric-read-busy`.

```csv
workload,payload,connections,in_flight,threads,flavor,throughput_rps,cpu_us_per_op,p99_us
echo,64,16,4,1,tcp,121761.8,8.159351979997275,667.0
echo,64,16,4,1,rdma,184442.6,3.7348648042422985,416.0
echo,64,16,4,1,rdma-shared-fd,195868.0,3.4717258561888618,387.0
echo,64,16,4,1,rdma-busy,201375.4,4.928185062255445,391.0
echo,64,16,4,1,fabric-busy,189907.8,5.255181725026566,411.0
echo,8192,16,4,1,tcp,56944.8,17.336557324695473,1418.0
echo,8192,16,4,1,rdma,114062.0,8.521681190931247,888.0
echo,8192,16,4,1,rdma-shared-fd,134152.0,6.649174071202815,801.0
echo,8192,16,4,1,rdma-busy,137254.6,7.256587393063694,792.0
echo,8192,16,4,1,fabric-busy,122124.4,8.171995113179676,840.0
```

Note:
These are confirmed medians from the stock Azure MANA echo collection 20261223T052600.510319Z, net-bench revision 6d7f42c. Both hosts had one physical core. Each run used a two-second warmup and five seconds of measurement. This is the same load for every flavor, not a hardware ceiling. Busy polling spends CPU to avoid wakeups. Switch metrics to compare cost and tail latency. Open another summary.csv to replace the example in this tab. Missing matched CPU means the load did not qualify.

---

##### 05 / Decision

## When would you switch from TCP?

1. **Keep TCP as the control.** If it meets the latency and CPU budget, quantify the benefit before adding a new operational dependency.

2. **Start with SEND/RECV.** Verify the application exchange and both shutdown paths. Then compare the ring protocols on supported hardware.

3. **Change one variable at a time.** Measure polling cost, queue pressure and tail latency under the same load. Check failures before ranking runs.

> Choose the simplest path that meets the service’s requirements.

Note:
Avoid promising a universal speedup. Performance depends on the provider, number of cores, workload, queue limits and whether both sides can keep up.

---

##### 05 / Field guide

## Code and further reading

| Start here | What to look for |
|---|---|
| [rust-rdma-io](https://github.com/youyuanwu/rust-rdma-io) | v3 streams, drivers and the tonic adapter |
| [Native protocol comparison](https://github.com/youyuanwu/rust-rdma-io/blob/main/docs/design/rdma-transport-comparison.md) | Placement, flow control and queue sizing |
| [rust-libfabric-io](https://github.com/youyuanwu/rust-libfabric-io) | Provider capabilities and stream ownership |
| [net-bench](https://github.com/youyuanwu/net-bench) | Named flavors, deployment, sampling and reports |
| [Azure Guest RDMA](https://learn.microsoft.com/azure/virtual-network/guest-rdma) | Hardware availability and prerequisites |

Note:
The deck and diagrams work offline. These references open external documentation when a network is available.

---

<!-- .slide: class="cover" data-background-color="#10283a" -->

##### net-bench / Discussion

![](diagrams/nic.svg)

# **Questions**?

Which constraint would you test first: client CPU, tail latency or connection count?

github.com/youyuanwu/net-bench
