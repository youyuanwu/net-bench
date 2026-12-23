# Echo scenario (`stream-echo` / `echo`)

> Historical rust-rdma-io document. [Archive and current instructions](../../../README.md)

Use `--mode stream-echo` with `send-recv`, `read-ring` or `credit-ring` for
[v3 RDMA streams](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/e2e/README.md#v3-stream-benchmarks).
The [regular two-host sweep](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/e2e/README.md#hardware-sized-benchmark-collection)
compares native shared FD and [rsocket](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/docs/design/rsocket/README.md)
blocking against busy-poll on each transport. Use `--mode echo --transport tcp`
for the single kernel baseline. All paths echo bytes without TLS, gRPC or HTTP framing.

`--in-flight N` bounds outstanding fixed-size requests per connection.
A response counts only after reading the full payload. `--target-rps` sets
an optional total offered rate split evenly across connections. Latency then
starts at the scheduled issue time, not when the first write succeeds.

Historical RDMA `echo` measured individual v1 messages, not byte streams.
Do not combine those measurements with current results. `echo-busy` and
`echo-park` used the
[retired v1 pinned pools](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/docs/archive/v1/design/rdma-read-ring-busy-poll.md).

## References

- **Strategy / methodology / metrics**: [../strategy.md](../strategy.md) ·
  [../methodology.md](../methodology.md) · [../metrics.md](../metrics.md)
- **Design:** [v3 streams](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/docs/design/rdma-transport-comparison.md) and
  [historical v1 echo](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/docs/archive/v1/design/EchoBenchmark.md).
- **How to run:** [local RXE](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/benchv3/README.md#local-rxe-stream-comparison)
  or [two-host benchmarks](https://github.com/youyuanwu/rust-rdma-io/blob/a90e8dfdb736e3ffe2620202bc7a1f02f21c03bf/tests/e2e/README.md#v3-stream-benchmarks).
- **Measured results:** [local RXE](../local-rxe-streams.md) and
  [Azure MANA](../azure-mana-rocev2-small/README.md).
- **Other scenarios**: [gRPC](grpc.md) · [HTTP/1.1](h1.md)
