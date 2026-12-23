# Azure MANA RoCEv2: single-core VMs

> Historical rust-rdma-io document. [Archive and current instructions](../../../README.md)

[Current scoreboard](2026-12-22-regular/scoreboard.md) · [Run method and exclusions](2026-12-22-regular/README.md) · [Benchmarks](../README.md)

The current results compare native v3 streams with TCP on two single-core
Azure Guest RDMA VMs. The regular run includes busy-poll echo. For the
dedicated FD vs SharedFd comparison, use the exhaustive collection below.

## Archive

- [2026-12-21–22: exhaustive Ubuntu 26.04 scoreboard](2026-12-22-full/scoreboard.md) and [method](2026-12-22-full/README.md)
- [2026-12-21: Ubuntu 26.04 migration](2026-12-21/ubuntu-26-04.md)
- [2026-12-19: stream API experiments](2026-12-19/stream-apis.md)
- [Ubuntu 24.04 v1 scoreboard](../v1/azure-mana-rocev2-small/scoreboard.md)
