# DPDK driver limitations and debugging

For [Azure host preparation](../README.md#azure-dpdk-host-preparation) and
[deployment and collection](../README.md#dpdk-tcp-echo), see the README.
Only the server uses DPDK. The client uses kernel TCP for both the `tcp`
control and DPDK samples.

## Azure MANA

Use **`--flavor dpdk --threads 1`**. [Preflight](../bench/preflight.py)
excludes unsupported configurations rather than substituting a different
polling mode or worker count.

- **Multiple queues:** The server selects the last RX queue to distribute
  ARP replies on NetVSC/MANA. This does not change NIC steering. We observed
  ARP on queue 1 with two queues, but have not verified that replies consistently
  reach the last queue. Multi-queue runs remain disabled pending validation. See
  [youyuanwu/rust-dpdk-net#68](https://github.com/youyuanwu/rust-dpdk-net/issues/68).
- **Interrupt and adaptive polling:** NetVSC 25.11 lacks the independent
  per-queue RX interrupts required by both modes.

### NIC handoff and recovery

**Use a dedicated VM pair.** Linux must release the server's secondary data
port for DPDK. Other Linux applications cannot use it during the sample.
Management and data ports can share a PCI function, so the shared MANA PCI
driver stays bound throughout.

1. The [supervisor](../bench/ssh_endpoint.py) locks the handoff and
   [rechecks the route, MAC and PCI identity](../bench/dpdk_probe.py).
   It refuses to release a default-route interface.
2. It brings down the data interface and its virtual function (VF), then
   temporarily assigns only the data interface's Hyper-V channel to
   `uio_hv_generic`. NetVSC steers traffic to the MAC-selected MANA VF.
   The [server](../crates/dpdk-bench/src/server.rs) requires nonzero VF RX
   and TX counters before accepting a run.
3. On exit the supervisor restores `hv_netvsc`, brings both links up and
   checks the data route before the next sample. It defers termination
   signals during cleanup. The Ansible watchdog reserves a minute each for
   DPDK startup and recovery in addition to the server deadline.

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
