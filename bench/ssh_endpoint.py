"""Run on a benchmark VM; stdin controls the endpoint lifetime."""

from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import resource
import select
import signal
import subprocess
import sys


@contextmanager
def termination_notice():
    # Wake select without raising inside Popen, child teardown or the NIC handoff.
    fd = os.eventfd(0, os.EFD_CLOEXEC | os.EFD_NONBLOCK)

    def notify(signum, frame):
        os.eventfd_write(fd, 1)

    previous = {}
    try:
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, notify)
        yield fd
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        os.close(fd)


def check_interrupted(fd):
    if fd is not None and select.select([fd], [], [], 0)[0]:
        sys.exit("NIC supervisor interrupted")


def main():
    role, timeout, minimum, *args = sys.argv[1:]
    rust_log = "info"
    if args[:1] == ["--rust-log"]:
        _, rust_log, *args = args
    nic = args[:1] in (["--dpdk"], ["--xdp"])
    handoff = nullcontext()
    notice = nullcontext()
    if nic:
        family = args.pop(0)[2:]
        if role not in ("server", "client") or sys.argv[0] == "-c":
            sys.exit(f"{family.upper()} requires the installed endpoint supervisor")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        if family == "xdp":
            import xdp_handoff
            management_ip, peer, mac, pci, *args = args
            handoff = xdp_handoff.handoff(management_ip, peer, mac, pci, args)
            notice = termination_notice()
        elif args[:1] == ["--mana-handoff"]:
            import dpdk_handoff
            _, management_ip, peer, *args = args
            compact = args[:1] == ["--dpdk-compact"]
            if compact:
                args.pop(0)
            handoff = dpdk_handoff.handoff(management_ip, peer, args, compact)
            notice = termination_notice()
    elif args[:1] == ["--mana-provider"]:
        _, expected, *args = args
        provider = Path.home() / "bin/libmana-2e9811b6-rdmav59.so"
        if hashlib.sha256(provider.read_bytes()).hexdigest() != expected:
            sys.exit("MANA provider changed after discovery")
        # libibverbs appends its own private ABI suffix to absolute driver names.
        os.environ["RDMAV_DRIVERS"] = str(provider).removesuffix("-rdmav59.so")
        if args[:1] == ["--mana-rsocket"]:
            _, expected, *args = args
            if "--transport" not in args or args[args.index("--transport") + 1] != "rsocket":
                sys.exit("Private librdmacm requires rsocket transport")
            library = Path.home() / "bin/mana-rsocket/librdmacm.so.1"
            if (not library.is_file() or library.is_symlink() or list(library.parent.iterdir()) != [library]
                    or hashlib.sha256(library.read_bytes()).hexdigest() != expected):
                sys.exit("MANA rsocket library changed after discovery")
            os.environ["LD_LIBRARY_PATH"] = str(library.parent)
    if not nic:
        family = args.pop(0)[2:] if args[:1] in (["--libfabric"], ["--h3"]) else "rdma"
    fabric = family == "libfabric"
    if fabric:
        os.environ.setdefault("FI_MR_CACHE_MONITOR", "disabled")
    if family == "h3" and role == "client" and args[args.index("--transport") + 1] == "quiche":
        os.environ["SSL_CERT_FILE"] = args[args.index("--cert") + 1]
    timeout = int(timeout)
    memory = Path("/proc/meminfo").read_text().splitlines()
    available = next(int(line.split()[1]) // 1024 for line in memory if line.startswith("MemAvailable:"))
    if available < int(minimum):
        sys.exit(f"Only {available} MiB available; require {minimum} MiB")
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    os.environ.update(RUST_LOG=rust_log, RUST_BACKTRACE="1")
    os.chdir(Path.home())
    if nic:
        cmd = [Path(__file__).with_name(f"{family}-bench-{role}"), *args]
    else:
        cmd = [f"bin/{family}-bench-{role}", *args]
    with notice as interrupted:
        with handoff as config:
            check_interrupted(interrupted)
            if config is not None:
                if family == "xdp":
                    # The controller supplied the discovery snapshot. The binary
                    # needs the actual VF readback after any channel reduction.
                    cmd[cmd.index("--mana-rss") + 1] = json.dumps(config, separators=(",", ":"))
                else:
                    cmd.extend(["--vmbus", config])
            status = supervise(cmd, role, timeout, nic, fabric, interrupted)
        check_interrupted(interrupted)
    sys.exit(status)


def supervise(cmd, role, timeout, nic, fabric, interrupted=None):
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL) as child:
        try:
            # Wait for child exit or controller EOF without polling during measurement.
            with os.fdopen(os.pidfd_open(child.pid), "rb") as exited:
                sources = [sys.stdin, exited]
                if interrupted is not None:
                    sources.append(interrupted)
                readable, _, _ = select.select(sources, [], [], timeout)
            if interrupted in readable:
                sys.exit("NIC supervisor interrupted")
            if not readable:
                sys.exit(f"{role} timed out")
            # Libfabric servers exit after their fixed connection cohort drains.
            # The controller keeps stdin open for both endpoints until then.
            if role == "client" or fabric:
                if sys.stdin in readable:
                    sys.exit(f"{role} controller disconnected")
                return child.wait()
            if child.poll() is not None:
                sys.exit(f"server exited early ({child.returncode})")
            if sys.stdin.readline() != "stop\n":
                sys.exit("server controller disconnected")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=15 if nic else 10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    sys.exit(f"{role} shutdown timed out")
        return child.returncode


if __name__ == "__main__":
    main()
