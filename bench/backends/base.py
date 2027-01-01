"""Backend contract and the endpoint arguments shared by the Rust binaries."""

from model import BenchmarkPoint, EndpointSpec, Flavor, HostFacts, Load, ManaFix, Nic, Problem, Role, Settings

TCP_MODES = {"echo": "echo", "grpc": "tcp", "http1": "tcp1"}
STREAM_MODES = {"echo": "stream-echo", "grpc": "rh2", "http1": "rh1"}


def client_args(load: Load) -> list[str]:
    args = ["--report", "json", "--warmup", str(load.warmup), "--duration", str(load.duration)]
    if load.diagnostics == "echo":
        # NIC handoff validates arguments as option/value pairs.
        args.extend(["--echo-diagnostics", "true"])
    if load.target_rps is not None:
        args.extend(["--target-rps", str(load.target_rps)])
    return args


def load_args(load: Load) -> list[str]:
    return ["--connections", str(load.connections), "--in-flight", str(load.in_flight),
            "--payload", str(load.payload)]


def tls_args(role: Role, cert_dir: str) -> list[str]:
    args = ["--cert", f"{cert_dir}/cert.pem"]
    if role == "server":
        args.extend(["--key", f"{cert_dir}/key.pem"])
    return args


def server_address(ip: str) -> str:
    return f"[{ip}]:50051" if ":" in ip else f"{ip}:50051"


class Backend:
    family: str
    supervisor_args: tuple[str, ...] = ()
    uses_rdma = False
    privileged = False
    drains = False

    def supports(self, flavor: Flavor, workload: str) -> bool:
        return workload in ("echo", "grpc")

    def plan(self, flavor: Flavor, load: Load, settings: Settings) -> BenchmarkPoint:
        return BenchmarkPoint(load, flavor, TCP_MODES[load.workload])

    def bind(self, point: BenchmarkPoint, host: HostFacts, role: Role, device: str | None) -> Nic | str | None:
        return None

    def provider(self, point: BenchmarkPoint, host: HostFacts, role: Role) -> ManaFix | None:
        return None

    def check(self, point: BenchmarkPoint, host: HostFacts, role: Role, local: bool) -> Problem | None:
        return None

    def local_env(self, facts: dict) -> dict[str, str]:
        return {}

    def endpoint(self, point: BenchmarkPoint, role: Role, address: str, *,
                 local_device: str | None = None, cert_dir: str = "certs") -> EndpointSpec:
        load, flavor = point.load, point.flavor
        supervisor = ("--mana-provider", point.mana.provider_sha256) if point.mana and self.uses_rdma else self.supervisor_args
        args = ["--bind" if role == "server" else "--connect", address,
                "--mode", point.mode, "--transport", flavor.transport]
        if flavor.completion:
            args.extend(["--completion-mode", flavor.completion])
        args.extend(["--threads", str(load.threads), *load_args(load)])
        if point.msquic_cpu:
            app, quic = point.msquic_cpu.masks(role)
            if not app or not quic:
                raise ValueError(f"missing {role} MsQuic CPU placement")
            args.extend(["--app-cpus", app, "--quic-cpus", quic])
        if point.ring_queue_depth:
            args.extend(["--ring-max-msg", str(point.ring_max_msg), "--ring-queue-depth", str(point.ring_queue_depth)])
        if point.ring_capacity:
            args.extend(["--ring-capacity", str(point.ring_capacity)])
        if point.ring_recv_window:
            args.extend(["--ring-recv-window", str(point.ring_recv_window)])
        if load.workload != "echo":
            args.extend(tls_args(role, cert_dir))
        if role == "client":
            args.extend(client_args(load))
        return EndpointSpec(f"{self.family}-bench-{role}", tuple(args), supervisor)


class Tcp(Backend):
    family = "rdma"

    def supports(self, flavor: Flavor, workload: str) -> bool:
        return workload in TCP_MODES


class H3(Backend):
    family = "h3"
    supervisor_args = ("--h3",)

    def supports(self, flavor: Flavor, workload: str) -> bool:
        return workload == "grpc"

    def plan(self, flavor: Flavor, load: Load, settings: Settings) -> BenchmarkPoint:
        return BenchmarkPoint(load, flavor, "h3")
