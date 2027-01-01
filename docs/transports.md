# Transports and polling modes

A flavor selects the same transport and polling mode on both endpoints.
Use `--flavor` with a comma-separated list in a [sweep](usage.md#custom-sweeps)
to compare them at the same load. Hardware preflight excludes unsupported
points without substituting another mode.

## Polling modes

`tcp` uses kernel TCP via Tokio. For RDMA, event-driven modes use file
descriptor notifications. Connections either share send and receive
completion queues (SharedFd) or have their own (dedicated FD).
Busy-poll modes check for completions continuously.

| Transport | SharedFd | Dedicated FD | Busy-poll |
|---|---|---|---|
| Native read-ring | `rdma-read` | `rdma-read-fd` | `rdma-read-busy` |
| Native SEND/RECV | `rdma-send` | `rdma-send-fd` | `rdma-send-busy` |
| Native Rust rsocket | `rrsocket` | `rrsocket-fd` | `rrsocket-busy` |
| Libfabric read-ring | — | `fabric-read` | `fabric-read-busy` |
| Libfabric SEND/RECV | — | `fabric-send` | `fabric-send-busy` |

All flavors support TLS gRPC. All except HTTP/3 support echo. HTTP/1.1 is limited to kernel TCP
and native RDMA FD and SharedFd. Libfabric's shared Tokio scheduling is
distinct from native SharedFd.

## HTTP/3 over QUIC

All four providers are built together. Select `--workload grpc` and the
desired flavors at runtime. The
[HTTP/3 endpoints](../crates/h3-bench) use [tonic-h3](../tonic-h3) with
TLS 1.3, ALPN `h3` and the benchmark server certificate.

| Flavor | QUIC implementation | Upstream status |
|---|---|---|
| `h3-quinn` | Quinn | Production |
| `h3-msquic` | MsQuic | Experimental |
| `h3-s2n` | s2n-quic | Experimental |
| `h3-quiche` | Quiche via tokio-quiche | Experimental |
| `h3-quinn-dpdk` | Quinn via [dpdk-net-quinn](../dpdk-net/dpdk-net-quinn) | Experimental, dedicated NICs only |

Each connection gets an independent HTTP/3 channel. RPCs on a channel
use separate bidirectional streams. The server grants at least 100
stream slots or twice the requested depth, whichever is larger, so retiring
streams can await acknowledgements without consuming the whole window.
The client still limits outstanding RPCs to `--in-flight` per connection.
An unexpected reconnect invalidates the run. One-worker kernel UDP runs use
Tokio's current-thread runtime; larger counts use its multithreaded runtime.
MsQuic creates its own native worker pool. The controller assigns
[application and QUIC CPU sets](usage.md#msquic-cpu-budgets) and the endpoint
configures the native pool before registration. Startup fails if the actual
thread affinity masks do not match the assignment.
The kernel UDP binaries require `libmsquic.so.2` even when measuring another HTTP/3
provider. See [provider prerequisites](development.md#http3-providers).

`h3-quinn-dpdk` instead uses the [DPDK endpoints](../crates/dpdk-bench).
One core polls one RX/TX queue, arming RX interrupts after eight consecutive
idle reactor turns. A separate pinned core runs Quinn,
HTTP/3 and the application together on a current-thread Tokio runtime.
The bridge copies datagrams between the two threads without a kernel UDP
socket. All connections share the same Quinn endpoint. Process CPU includes
both threads. The archive records the polling CPU in `dpdk_cores` and the
application CPU in `dpdk_quinn_core` (with `client_` prefixes on the client).

## RDMA and libfabric streams

Both read-ring implementations use a 4096-byte WRITE limit and a local
send pipeline of 43. **Rebuild both endpoints together:** native tag 8
and libfabric `LFR2` reject tag 6 and `LFR1`, respectively.
`fabric-read` and `fabric-read-busy` [prepost the setup receive](../libfabric-io/README.md#pipelined-read-ring-streams)
on both peers before connection establishment, for echo and TLS gRPC.
`fabric-send` and `fabric-send-busy` likewise [prepost the SEND/RECV window](../libfabric-io/README.md#sendrecv-byte-streams)
on both peers. This covers startup, not receive exhaustion during traffic.
Like native SEND/RECV, they derive sizing from `--in-flight` (`n`):
`n + 1` sends and `max(8, 2*n)` receives plus three client or two server
slots. Echo slots are payload-sized up to 64 KiB; TLS gRPC uses 64 KiB.
Rebuild both libfabric binaries before running: the controller now records
these counts and checks each provider queue, combined CQ and registered
memory budget instead of assuming eight slots per direction.
The [read-ring protocol](read-ring.md) returns notification slots on
successful repost, independently of payload consumption. Native advertises
128 slots and refreshes at 32 remaining; libfabric uses 256 and 64.
The controller checks `--ring-recv-window` on both binaries and records
the symmetric window, refresh threshold, wire version and queue requirements
separately from workload depth.
Native read-ring uses 128 KiB of receive space and
128 KiB of send storage per connection, matching rsocket's default payload
buffers. Neither read-ring protocol is wire-compatible with rsocket.

**Upgrade both native endpoints together.** The read ring requires the
same setup tag and doorbell format. Rebuild and redeploy before running remote
native ring benchmarks. The controller passes `--ring-capacity 131072`
to both endpoints and records `ring_capacity` in the archive.

## Reference and Rust rsocket

`rsocket` and `rsocket-busy` use the Linux implementation in librdmacm.
The `rrsocket` flavors implement the same wire protocol independently.

Both rsocket flavors use the experimental [rdma-io-rsocket](../rdma-io/rdma-io-rsocket)
adapter, not the native v3 streams. `rsocket` waits on a blocking poll thread;
`rsocket-busy` polls with zero timeout on the shared Tokio runtime while
I/O is pending. Use a recent librdmacm for multiple
connections. On affected MANA hosts, `just deploy` automatically installs
the [paired compatibility libraries](deployment.md#azure-mana-smoke-checks) needed for
rsocket. The CQ rearm backport alone does not resolve [inline and control
write failures](https://github.com/youyuanwu/rust-rdma-io/issues/116).

The opt-in [rrsocket](../rdma-io/docs/design/rdma-io-v3/rrsocket.md) flavors
implement the rsocket v1 stream protocol in Rust over native v3 RC QPs.
They use 128 KiB per direction, adaptive WRITEs up to 64 KiB, and the system
librdmacm for connection management, not its rsocket API. On MANA only the
reference `rsocket` flavors load the private librdmacm. Rebuild both endpoints
before comparing the implementations. After draining replies and shutting
down writes, both `rrsocket` and `rsocket` echo clients wait for server EOF within the drain
deadline. This avoids racing the server's DISCONNECT with a second close
WRITE. The [observed MANA error](../rdma-io/docs/design/rdma-io-v3/rrsocket.md#mana-close-race-versus-cm-failure)
was a failed WRITE completion, not a reported CM disconnect failure.
Extra bytes or a missing EOF fail the sample. Each sample uses the same
flavor on both ends:

```sh
just bench sweep --profile smoke --workload echo,grpc \
    --flavor rrsocket,rsocket,rrsocket-busy,rsocket-busy --connections 1,2
```

See the [matched Azure MANA comparison](bench/azure-mana-f2als-v7/investigations/rrsocket.md)
for latency, throughput, client CPU and shutdown results.

For native `rrsocket` gRPC, both connection drivers
[drain after Tonic releases the stream](../rdma-io/docs/design/rdma-io-v3/rrsocket.md#grpc-connection-release)
to avoid a competing DISCONNECT after write shutdown. Each connection has
four seconds from release to retire, even while the server is still accepting
connections. A timeout aborts the connection and fails the run. This does not
extend the benchmark shutdown deadline. Per-connection TLS shutdown remains
unobserved.

## Queue and memory limits

Native dedicated FD uses one CQ pair per connection. Shared FD and busy
polling reserve the aggregate depth in one pair; busy polling is also
capped at 1,024 entries per direction. Native read-ring reserves 44 send
and 130 receive entries per connection (128 plus token and FIN). This fits
seven busy-poll connections or 15 SharedFd connections on a device with a
2,048-entry CQ. Use dedicated FD for larger cohorts. The native read ring
retains six registrations: both payload rings, control, feedback sample,
notification pool and the token buffer reused during shutdown.
Rrsocket requires two send SGEs for wrapped WRITEs. Each connection reserves
384 send entries and 388 receives (384 advertised DATA credits plus four
control slots). This fits two busy-poll connections or five SharedFd
connections on a device with a 2,048-entry CQ. Use `rrsocket-fd` for larger
cohorts. The controller records and checks `ring_capacity`, `rrsocket_send_depth`
and `rrsocket_recv_window` independently of application `--in-flight`.
Memory checks use lower bounds for persistent buffers,
not a prediction of page rounding, provider overhead or currently free resources.
The dedicated libfabric read ring requires depth 258 in each direction
and 516 combined CQ entries. With local registration it needs at least
five regions per connection: two published regions, one 257-byte pool for
257 notification receives, an eight-byte READ sample and one WRITE buffer. More
concurrent WRITEs can allocate additional buffers. Rebuild both endpoints
before using this lower bound; older binaries register each receive separately.

## Userspace TCP

The remote-only TCP flavors have additional requirements:

- [DPDK](deployment.md#dpdk-tcp-echo): `dpdk` and `dpdk-adaptive` require a power-of-two
  worker count. Multiple queues require NetVSC/MANA client steering on DPDK
  25.11.3. Adaptive polling also needs an independent RX interrupt per queue.
  See [DPDK driver limitations](dpdk.md).
- [AF_XDP](deployment.md#xdp-tcp-echo): `xdp`, `xdp-adaptive` and `xdp-interrupt` need one active MANA VF
  channel and one physical core per worker on each host.

## Migrating older commands

`dpdk` and `xdp` replace `dpdk-both` and `xdp-both` and now
take over **both** data NICs during each sample. Redeploy both endpoints.
The old kernel-client variants and libfabric LocalSet are retired.
Native and libfabric credit-ring flavors are retired. Use SEND/RECV or
read-ring on both peers. `report` still reads historical credit-ring results;
there is no automatic substitution for a retired flavor.
Native read-ring flavors now start with `rdma-read` instead of `rdma`.
Libfabric `fabric` and `fabric-busy` are now `fabric-read` and `fabric-read-busy`.
Use `rdma-read` for SharedFd, `rdma-read-fd` for dedicated FD and
`rdma-read-busy` for busy polling. Compare flavors in a regular sweep;
preflight excludes each point independently, without substituting another mode.
