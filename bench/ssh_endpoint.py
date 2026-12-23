"""Run on a benchmark VM; stdin controls the endpoint lifetime."""

import hashlib
import os
from pathlib import Path
import resource
import select
import subprocess
import sys


def main():
    role, timeout, minimum, *args = sys.argv[1:]
    rust_log = "info"
    if args[:1] == ["--rust-log"]:
        _, rust_log, *args = args
    if args[:1] == ["--mana-rearm-fix"]:
        _, expected, *args = args
        provider = Path.home() / "bin/libmana-2e9811b6-rdmav59.so"
        if hashlib.sha256(provider.read_bytes()).hexdigest() != expected:
            sys.exit("MANA provider changed after discovery")
        # libibverbs appends its own private ABI suffix to absolute driver names.
        os.environ["RDMAV_DRIVERS"] = str(provider).removesuffix("-rdmav59.so")
    fabric = args[:1] == ["--libfabric"]
    if fabric:
        args.pop(0)
        os.environ.setdefault("FI_MR_CACHE_MONITOR", "disabled")
    timeout = int(timeout)
    memory = Path("/proc/meminfo").read_text().splitlines()
    available = next(int(line.split()[1]) // 1024 for line in memory if line.startswith("MemAvailable:"))
    if available < int(minimum):
        sys.exit(f"Only {available} MiB available; require {minimum} MiB")
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    os.environ.update(RUST_LOG=rust_log, RUST_BACKTRACE="1")
    os.chdir(Path.home())
    prefix = "libfabric-bench" if fabric else "rdma-bench"
    cmd = [f"bin/{prefix}-{role}", *args]
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL) as child:
        try:
            # Wait for child exit or controller EOF without polling during measurement.
            with os.fdopen(os.pidfd_open(child.pid), "rb") as exited:
                readable, _, _ = select.select([sys.stdin, exited], [], [], timeout)
            if not readable:
                sys.exit(f"{role} timed out")
            # Libfabric servers exit after their fixed connection cohort drains.
            # The controller keeps stdin open for both endpoints until then.
            if role == "client" or fabric:
                if sys.stdin in readable:
                    sys.exit(f"{role} controller disconnected")
                sys.exit(child.wait())
            if child.poll() is not None:
                sys.exit(f"server exited early ({child.returncode})")
            if sys.stdin.readline() != "stop\n":
                sys.exit("server controller disconnected")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    sys.exit(f"{role} shutdown timed out")
        sys.exit(child.returncode)


if __name__ == "__main__":
    main()
