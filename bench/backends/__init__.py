"""Static selection of benchmark adapters, independent of the execution engine."""

from model import BenchmarkPoint
from .base import Backend, H3, Tcp
from .nic import Dpdk, Xdp
from .verbs import Libfabric, Rdma, Rsocket

BACKENDS: dict[str, Backend] = {
    "tcp": Tcp(),
    "h3": H3(),
    "rdma": Rdma(),
    "libfabric": Libfabric(),
    "rsocket": Rsocket(),
    "dpdk": Dpdk(),
    "xdp": Xdp(),
}
RDMA_BACKENDS = {name for name, backend in BACKENDS.items() if backend.uses_rdma}
NIC_BACKENDS = {name for name, backend in BACKENDS.items() if backend.privileged}


def adapter(point: BenchmarkPoint) -> Backend:
    return BACKENDS[point.flavor.backend]
