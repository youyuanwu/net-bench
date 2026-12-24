# DPDK driver limitations and debugging

For [Azure host preparation](../README.md#azure-dpdk-host-preparation) and
[deployment and collection](../README.md#dpdk-tcp-echo), see the README.
`dpdk` uses a kernel TCP client and a DPDK server. `dpdk-both` uses a DPDK
client and server. Both are remote TCP echo workloads.

## DPDK client

`dpdk-both` uses one busy-polling queue per endpoint by default. With
multiple workers, the client requires NetVSC/MANA reply steering.
The [active-open RSS policy](../dpdk-net/docs/Design/TcpActiveOpen.md)
selects a source port whose reverse TCP tuple maps to the worker that owns
the socket. The [benchmark client](../crates/dpdk-bench/src/client.rs) supplies
`RssProfile::new(c"net_netvsc").with_validator(...)`. At startup and before
each connect it requires matching NetVSC and MANA VF MACs and RX queue counts,
the standard 40-byte Microsoft key, and only the nonfragmented IPv4 TCP hash
flag on both ports. NetVSC must report a 128-entry round-robin table:
entry `i` maps to queue `i % N` for `N` configured workers.
Changed or unreadable configuration stops new connections rather than
falling back. Multi-queue mlx5 clients are not qualified.

MANA has no RETA query. Its ordered receive work queues must match NetVSC
steering; readback cannot prove this or protect against live VF changes.
On Azure F2als_v7 with DPDK 25.11.3 and Linux 7.0.0-1024-azure, an independent
Toeplitz calculation matched all 1,751 client ingress packets from a Linux
TCP peer (17 connections, split 9/8), including SYN-ACKs and FINs. Against
a DPDK peer, all 1,648 client ingress packets matched (16 connections, 8/8).
Both used the private on-link data subnet and busy polling.

For placement diagnostics, use `just bench run --flavor dpdk-both --threads 2
--connections 16 --rate 800 --rust-log info,dpdk_net::device::dpdk_device=trace
--save-logs`. Check `TCP wire ingress` entries in `client.log` against the
reverse tuple, including SYN-ACKs and FINs. Per-packet tracing affects
throughput; do not use these runs for performance comparisons.

## Azure MANA

Use `dpdk` or `dpdk-both` with a power-of-two `--threads` count.
[Preflight](../bench/preflight.py) checks available cores, RX/TX queues and
hugepages on each DPDK endpoint. It does not reduce the requested worker count.
**Counts above two are unverified on hardware.** Check both TCP reply
placement and ARP ingress before relying on results from a larger configuration.

- **Multiple queues:** Use DPDK 25.11.3 on the build controller and DPDK
  hosts. Each endpoint selects the last RX queue to distribute ARP replies.
  With two queues on the tested F2als_v7 pair, replies arrived on queue 1 and both queues
  received TCP traffic. This is not a general NIC steering guarantee. See
  [youyuanwu/rust-dpdk-net#68](https://github.com/youyuanwu/rust-dpdk-net/issues/68).
- **Interrupt and adaptive polling:** NetVSC 25.11 lacks the independent
  per-queue RX interrupts required by both modes.

### NIC handoff and recovery

**Use a dedicated VM pair.** Linux must release the secondary data port for
each DPDK endpoint (`vm1` only for `dpdk`, both hosts for `dpdk-both`).
Other Linux applications cannot use that interface during the sample.
Management and data ports can share a PCI function, so the shared MANA PCI
driver stays bound throughout.

1. The [supervisor](../bench/ssh_endpoint.py) locks the handoff and
   [rechecks the route, MAC and PCI identity](../bench/dpdk_probe.py).
   It refuses to release a default-route interface.
2. It brings down the data interface and its virtual function (VF), then
   temporarily assigns only the data interface's Hyper-V channel to
   `uio_hv_generic`. NetVSC steers traffic to the MAC-selected MANA VF.
   Each [DPDK endpoint](../crates/dpdk-bench/src/lib.rs) requires nonzero
   VF RX and TX counters before accepting a run.
3. On exit the supervisor restores `hv_netvsc`, brings both links up and
   checks the data route before the next sample. It defers termination
   signals during cleanup. The server deadline includes the DPDK client's
   startup and recovery when applicable. The Ansible watchdog additionally
   reserves a minute each for server startup and recovery.

A forced kill, host failure or stalled driver can still prevent restoration.
After a hard interruption, verify the data interface, `hv_netvsc` binding
and peer route before resuming. See also
[Microsoft's MANA and DPDK guide](https://learn.microsoft.com/azure/virtual-network/setup-dpdk-mana).

## mlx5

Multi-queue receive-side scaling (RSS) is **not verified**. The server
requests TCP hashing and checks for a nonempty redirection table (RETA),
but the driver may reject subsequent RSS updates with only a warning.
The benchmark does not read back the active hash fields or RETA. Several
connections can therefore land on one queue. Check per-queue RX counters
before interpreting a multi-worker result as evidence of scaling.

### Manual mlx5 debugging

`just build-dpdk` builds only the server. Use the data VF's PCI address and
lowercase MAC reported by `just prepare-dpdk`, never the SSH interface.
Set `DATA_IP` to the server's private secondary address on both hosts.
Supply one allowed CPU ID per queue, separated by commas.

```sh
# vm1, with the privileges required for the data VF and hugepages
./dpdk-bench-server --bind "$DATA_IP:50051" --gateway 10.0.2.1 \
    --pci "$DATA_PCI" --mac "$DATA_MAC" --cores 0 --poll-mode busy

# vm2, after the server reports that all queues are listening
./rdma-bench-client --connect "$DATA_IP:50051" --mode echo --transport tcp \
    --threads 1 --connections 1 --payload 64 --in-flight 1 \
    --warmup 1 --duration 3 --report json
```

Stop the server with SIGINT or SIGTERM after the client exits. Multiple queues
require RSS. `--poll-mode interrupt` and `--poll-mode adaptive` require
independent RX interrupts per queue. Adaptive mode defaults to 64 idle turns
before arming interrupts; override with `--idle-poll-threshold` when running
manually.
