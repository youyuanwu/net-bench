# Azure MANA investigations

These studies explain implementation decisions and operational failures.
They include experimental and retired protocols. For matched results, see
the [campaign archive](../archive/2026-12-29/README.md); for host setup and
limitations, see the [environment guide](../README.md).

| Topic | Evidence |
|---|---|
| [Read-ring scaling](read-ring-scaling.md) | Connection limits, TLS gRPC teardown, token preposting and balanced repeats |
| [Rsocket and ring posting](ring-posting.md) | WRITE sizing, receive coverage, posting costs and busy polling |
| [Notification reposts](reposts.md) | Independent byte and notification accounting and early feedback |
| [Rust and reference rsocket](rrsocket.md) | FIFO send storage, shutdown and interoperability |
| [SEND/RECV](send-recv.md) | Receiver readiness, pipeline sizing and receiver-not-ready events |
| [RDMA-CM setup retries](setup-retries.md) | Source-port reuse, completion failures and control runs |
| [DPDK startup and compaction](matched-echo.md) | NetVSC allocation failure, fragmentation and handoff recovery |

The [read-ring stall](../archive/2026-12-29/matched.md#read-ring-stall-investigation)
and [sender guard experiments](../archive/2026-12-29/matched.md#sender-guard-experiment)
remain with the matched study that established their baseline. See also
the [post-reboot DPDK comparison](../archive/2026-12-29/matched-depth32.md#dpdk-follow-up).
