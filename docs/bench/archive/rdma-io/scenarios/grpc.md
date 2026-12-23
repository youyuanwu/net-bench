# gRPC-over-RDMA scenario (`rh2`)

> Historical rust-rdma-io document. [Archive and current instructions](../../../README.md)

The tonic gRPC benchmark: a Greeter unary RPC driven over the full **TLS 1.3 +
HTTP/2 + protobuf + hyper** stack on top of a [v3 RDMA byte stream](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/rdma-io-tonic/README.md),
versus a `tcp` baseline running the *same* tonic + TLS stack
over a kernel socket. This measures gRPC-over-RDMA end to end — the layers gRPC
adds on top of the transport, not the raw transport (for that see the
[echo](echo.md) scenario).

- **`rh2`** — gRPC / HTTP-2 over one of the RDMA transports (`send-recv` /
  `read-ring` / `credit-ring`); v3 rings use MR keys.
- **`tcp`** — the kernel-socket baseline (same tonic + TLS stack).

HTTP/2 multiplexes many concurrent RPCs over one connection, so both
`--connections` and `--in-flight` (streams per connection) drive offered load.
This workload exposed a historical **flow-control deadlock** in the v1 stream /
HTTP-2 layer — see
[the archived analysis](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/docs/archive/v1/bugs/read-ring-concurrent-stream-deadlock.md).

## References

- **Strategy / methodology / metrics**: [../strategy.md](../strategy.md) ·
  [../methodology.md](../methodology.md) · [../metrics.md](../metrics.md)
- **How to run:** [v3 stream benchmarks](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/e2e/README.md#v3-stream-benchmarks)
  and [fixed-workload grid](../fixed-grid/run-procedure.md).
- **Measured results:** [Azure MANA](../azure-mana-rocev2-small/README.md).
- **Other scenarios**: [echo](echo.md) · [HTTP/1.1](h1.md)
