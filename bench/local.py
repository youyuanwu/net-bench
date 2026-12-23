"""Local benchmark processes pinned to disjoint physical cores."""

import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import tempfile
import time

import grid


def query(*args):
    return json.loads(subprocess.check_output(args, text=True))


def environment(device, threads, rdma):
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        siblings = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
        cores.setdefault(siblings.read_text().strip(), cpu)
    if len(cores) < 2 * threads:
        raise ValueError(f"need {2 * threads} physical cores in the allowed CPU set")
    cpus = list(cores.values())[-2 * threads:]
    env = dict(server_cpus=cpus[::2], client_cpus=cpus[1::2], ip="127.0.0.1",
               kernel=platform.release(), os=platform.freedesktop_os_release()["PRETTY_NAME"])
    if not rdma:
        return env
    links = [link for link in query("rdma", "-j", "link", "show")
             if link["ifname"].startswith("rxe") and link.get("state") == "ACTIVE"
             and (device is None or link["ifname"] == device)]
    if len(links) != 1:
        raise ValueError("expected one active RXE link; select one with --device rxe0")
    link = links[0]
    netdev = link["netdev"]
    addresses = query("ip", "-j", "-4", "addr", "show", "dev", netdev, "scope", "global")
    ips = [addr["local"] for interface in addresses for addr in interface["addr_info"]]
    if len(ips) != 1:
        raise ValueError(f"expected one global IPv4 address on {netdev}, got {ips}")
    env.update(link=f"{link['ifname']}/{link['port']}", device=link["ifname"], netdev=netdev, ip=ips[0])
    return env


def counters(link):
    stats, = query("rdma", "-j", "statistic", "show", "link", link)
    keys = ("rcvd_rnr_err", "completer_retry_err", "out_of_seq_request")
    if not all(isinstance(stats.get(key), int) for key in keys):
        raise ValueError(f"{link} does not report the required RXE counters: {keys}")
    return {key: stats[key] for key in keys}


def listening(server, log, ip):
    deadline = time.monotonic() + 10
    while server.poll() is None:
        match = re.search(r"server listening on (" + re.escape(ip) + r":[1-9]\d*) ", log.read_text())
        if match:
            return match[1]
        if time.monotonic() >= deadline:
            raise RuntimeError("server startup timed out")
        time.sleep(0.02)
    raise RuntimeError(f"server exited {server.returncode} during startup")


def launcher(binaries, env, rust_log=None):
    def measure(point, directory):
        common = grid.endpoint_args(point)
        family = grid.binary_family(point)
        fabric = family == "libfabric"
        tcp = point["backend"] == "tcp"
        child_env = os.environ.copy()
        if rust_log is not None:
            child_env["RUST_LOG"] = rust_log
        if fabric:
            common.extend(["--device", env["device"]])
            child_env.setdefault("FI_MR_CACHE_MONITOR", "disabled")
        ip = env["ip"]
        port = 0
        if tcp:
            # The TCP servers print the requested address, not the assigned port.
            with socket.socket() as probe:
                probe.bind((ip, 0))
                port = probe.getsockname()[1]

        def command(role, flag, address):
            cpus = ",".join(map(str, env[f"{role}_cpus"]))
            return ["taskset", "-c", cpus, binaries / f"{family}-bench-{role}", flag, address, *common]

        log = directory / "server.log"
        before = {} if tcp else counters(env["link"])
        with tempfile.TemporaryDirectory() as tls, log.open("w") as stderr:
            if point["workload"] != "echo":
                cert, key = Path(tls) / "cert.pem", Path(tls) / "key.pem"
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                                "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=rdma-bench",
                                "-addext", "subjectAltName=DNS:rdma-bench",
                                "-addext", "basicConstraints=critical,CA:FALSE"], check=True, stderr=stderr)
                common.extend(["--cert", cert, "--key", key])
            server = subprocess.Popen(command("server", "--bind", f"{ip}:{port}"),
                                      stdout=stderr, stderr=stderr, env=child_env)
            try:
                addr = listening(server, log, ip)
                with (directory / "bench-client.json").open("w") as output, (directory / "client.log").open("w") as errors:
                    subprocess.run([*command("client", "--connect", addr), *grid.client_args(point)],
                                   stdout=output, stderr=errors, check=True, env=child_env,
                                   timeout=grid.client_timeout(point))
                if fabric:
                    server.wait(timeout=10)
                elif server.poll() is not None:
                    raise RuntimeError(f"server exited early ({server.returncode})")
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
                        raise RuntimeError("server shutdown timed out") from None
        if server.returncode:
            raise RuntimeError(f"server exited {server.returncode}")
        if not tcp:
            after = counters(env["link"])
            delta = {key: after[key] - before[key] for key in before}
            if min(delta.values()) < 0:
                raise RuntimeError(f"{env['link']} counters reset during measurement")
            return delta

    return measure
