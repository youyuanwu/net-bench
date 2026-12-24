"""Read the Rust server's stdout protocol, independently of diagnostic logs."""

import json
from pathlib import Path
import subprocess
import time


def wait_ready(server: subprocess.Popen, events: Path, backend: str, bind: str, timeout: int) -> str:
    deadline = time.monotonic() + timeout
    while server.poll() is None:
        # SSH can deliver a line in multiple writes.
        line, newline, _ = events.read_bytes().partition(b"\n")
        if newline:
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("event") != "ready" or event.get("backend") != backend:
                raise ValueError(f"expected {backend} server ready event, got {event!r}")
            address = event.get("address")
            if not isinstance(address, str):
                raise ValueError("missing server ready address")
            host, _, port = address.rpartition(":")
            expected, _, requested = bind.rpartition(":")
            if (host != expected or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535
                    or requested not in ("0", port)):
                raise ValueError(f"expected server at {bind}, got {address}")
            return address
        if time.monotonic() >= deadline:
            raise RuntimeError("server startup timed out waiting for ready event; check deployed binaries")
        time.sleep(0.02)
    raise RuntimeError(f"server exited before listening ({server.returncode})")


def check_shutdown(events: Path):
    lines = events.read_bytes().splitlines()
    if len(lines) != 2 or not lines[1] or json.loads(lines[1]) != {"event": "shutdown", "status": "ok"}:
        raise RuntimeError("missing graceful server shutdown event")
