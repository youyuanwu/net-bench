"""Host discovery and bounded endpoint execution via SSH or Ansible."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

import grid

PLAYBOOKS = Path(__file__).resolve().parents[1] / "infra/ansible"
SUPERVISOR = Path(__file__).with_name("ssh_endpoint.py").read_text()
NIC_SUPERVISOR = ["sudo", "-A", "/usr/bin/python3", "-I", "/usr/local/libexec/net-bench/ssh_endpoint.py"]
MIN_AVAILABLE_MB = 256
SERVER_GRACE = 60
# MANA can spend up to 45s probing and switching drivers before the server
# timer starts. Allow another minute for child exit, rebind and route recovery.
NIC_STARTUP = 60
NIC_RECOVERY = 60


def discover(inventory, families, client_families, mana_rearm_fix=False, rdma=True):
    with tempfile.TemporaryDirectory() as tmp:
        extra = {"bench_facts_dir": tmp, "bench_families": families, "bench_mana_fix": mana_rearm_fix,
                 "bench_client_families": client_families, "dpdk_client": "dpdk" in client_families,
                 "bench_rdma": rdma}
        subprocess.run(["ansible-playbook", "-i", inventory, PLAYBOOKS / "bench_facts.yml",
                        "-e", json.dumps(extra)], check=True, timeout=120)
        hosts = {host: json.loads((Path(tmp) / f"{host}.json").read_text())
                 for host in ("vm1", "vm2")}
        if mana_rearm_fix and hosts["vm1"]["mana"] != hosts["vm2"]["mana"]:
            raise ValueError("MANA providers differ between hosts; run just deploy-mana-fix")
        return hosts


def devices(cfg, hosts):
    """Resolve domains separately: verbs device names need not match across VMs."""
    selected = {}
    for name, key in (("vm1", "server_device"), ("vm2", "client_device")):
        host = hosts[name]
        device = cfg.get(key) or host.get("libfabric_device") or host["limits"]["device"]
        available = host.get("rdma", {})
        if not device and not host["limits"]["devices"]:
            continue
        if not isinstance(device, str) or not device.strip():
            raise ValueError(f"set --{key.replace('_', '-')} or {name}'s libfabric_device; "
                             f"detected devices: {sorted(available)}")
        if cfg.get("mana_rearm_fix") and available.get(device, {}).get("driver") != "mana":
            raise ValueError(f"{name}: --mana-rearm-fix requires a MANA domain, got {device}")
        selected[key] = device
    return selected


def ssh_command(host):
    cmd = ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=10",
           "-oServerAliveInterval=5", "-oServerAliveCountMax=3",
           "-oControlMaster=no", "-oControlPath=none"]
    if host.get("ansible_user"):
        cmd.extend(["-l", host["ansible_user"]])
    if host.get("ansible_port"):
        cmd.extend(["-p", str(host["ansible_port"])])
    if host.get("ansible_ssh_private_key_file"):
        cmd.extend(["-i", os.path.expanduser(host["ansible_ssh_private_key_file"])])
    cmd.extend(shlex.split(host.get("ansible_ssh_common_args", "")))
    return [*cmd, "--", host["ansible_host"]]


def server_address(ip):
    return f"[{ip}]:50051" if ":" in ip else f"{ip}:50051"


def endpoint_address(point, ip, rdma_ip):
    # MANA supports RDMA-CM only on port 1, even when both ports report ACTIVE.
    if rdma_ip and point["backend"] in grid.RDMA_BACKENDS:
        return server_address(rdma_ip)
    return server_address(ip)


def client_budget(point):
    # The server stays up until the client's NIC has returned to Linux.
    handoff = NIC_STARTUP + NIC_RECOVERY if grid.binary_family(point, "client") in grid.NIC_BACKENDS else 0
    return grid.client_timeout(point) + handoff


def endpoint_args(point, role, address, mana_sha256, rust_log):
    serving = role == "server"
    limit = client_budget(point) + SERVER_GRACE if serving else grid.client_timeout(point)
    args = [role, str(limit), str(MIN_AVAILABLE_MB), "--rust-log", rust_log]
    family = grid.binary_family(point, role)
    if family in grid.NIC_BACKENDS:
        server = f"{family}_"
        prefix = server if serving else f"client_{family}_"
        if address != server_address(point[server + "ip"]):
            raise ValueError(f"{family.upper()} server address changed after data NIC discovery")
        if not serving and (point[prefix + "peer"] != point[server + "ip"]
                            or point[server + "peer"] != point[prefix + "ip"]):
            raise ValueError(f"{family.upper()} client and server data routes disagree")
        args.append("--" + family)
        if family == "xdp":
            args.extend([point[prefix + key] for key in ("management_ip", "peer", "mac", "pci")])
            args.extend(["--queues", str(point["threads"])])
            if "xdp_cores" in point:
                args.extend(["--cores", point["xdp_cores"]])
            if point["threads"] > 1:
                args.extend(["--mana-rss", point[prefix + "rss"]])
            args.extend(["--interface", point[prefix + "vf"]])
        elif point[prefix + "pmd"] == "mana":
            args.extend(["--mana-handoff", point[prefix + "management_ip"], point[prefix + "peer"]])
        args.extend(["--bind", address if serving else point[prefix + "ip"]])
        if family == "dpdk":
            for key in ("pci", "mac", "gateway", "cores"):
                args.extend(["--" + key, point[prefix + key]])
        if serving:
            if family == "xdp":
                return [*args, "--client", "xdp" if point["flavor"] == "xdp-both" else "kernel"]
            return [*args, "--poll-mode", point["poll_mode"]]
        return [*args, "--connect", address, "--connections", str(point["connections"]),
                "--in-flight", str(point["in_flight"]), "--payload", str(point["payload"]),
                *grid.client_args(point)]
    if mana_sha256 and point["backend"] in grid.RDMA_BACKENDS:
        args.extend(["--mana-rearm-fix", mana_sha256])
    if point["backend"] == "libfabric":
        args.extend(["--libfabric", "--device", point[f"{role}_device"]])
    args.extend(["--bind" if serving else "--connect", address, *grid.endpoint_args(point)])
    if point["workload"] != "echo":
        args.extend(["--cert", "certs/cert.pem", "--key", "certs/key.pem"])
    if not serving:
        args.extend(grid.client_args(point))
    return args


def endpoint_command(point, role, address, mana_sha256, rust_log):
    args = endpoint_args(point, role, address, mana_sha256, rust_log)
    if grid.binary_family(point, role) in grid.NIC_BACKENDS:
        # Only the installed supervisor and endpoint run privileged, never inline
        # Python or a binary from the benchmark login's writable directory.
        return [*NIC_SUPERVISOR, *args]
    return ["python3", "-c", SUPERVISOR, *args]


def ready_message(address, backend):
    prefix = {"libfabric": "libfabric ", "dpdk": "DPDK ", "xdp": "XDP "}.get(backend, "")
    return f"{prefix}server listening on {address} "


def check_shutdown(log, fabric):
    if not fabric and "shutdown signal received; draining connections" not in log.read_text():
        raise RuntimeError("missing graceful server shutdown")


def ansible_launcher(inventory, ip, mana_sha256, rust_log, rdma_ip=None):
    def measure(point, directory):
        address = endpoint_address(point, ip, rdma_ip)
        fabric = point["backend"] == "libfabric"
        nic = point["backend"] in grid.NIC_BACKENDS
        watchdog = client_budget(point) + SERVER_GRACE + (NIC_STARTUP + NIC_RECOVERY if nic else 20)
        extra = dict(bench_out=str(directory.resolve()), bench_server_timeout=watchdog, bench_fabric=fabric,
                     bench_ready_timeout=NIC_STARTUP if nic else 20,
                     bench_ready=ready_message(address, point["backend"]),
                     bench_server=endpoint_command(point, "server", address, mana_sha256, rust_log),
                     bench_client=endpoint_command(point, "client", address, mana_sha256, rust_log))
        result = subprocess.run(["ansible-playbook", "-i", inventory, PLAYBOOKS / "bench_run.yml",
                                 "-e", json.dumps(extra)], timeout=watchdog + 70)
        if result.returncode:
            raise RuntimeError(f"Ansible benchmark failed (exit {result.returncode})")
        check_shutdown(directory / "server.log", fabric)

    return measure


def launcher(inventory, mana_sha256=None, rust_log="info"):
    result = subprocess.run(["ansible-inventory", "-i", inventory, "--list"],
                            text=True, stdout=subprocess.PIPE, check=True, timeout=30)
    hosts = json.loads(result.stdout).get("_meta", {}).get("hostvars", {})
    for name in ("vm1", "vm2"):
        if not hosts.get(name, {}).get("ansible_host"):
            raise ValueError(f"SSH requires ansible_host for {name}")
        if hosts[name].get("ansible_connection", "ssh") not in ("smart", "ssh"):
            raise ValueError(f"{name} requires an SSH connection")
    server = ssh_command(hosts["vm1"])
    client = ssh_command(hosts["vm2"])
    server_host = hosts["vm1"]
    ip = server_host.get("data_ip", server_host.get("rdma_ip", server_host["ansible_host"]))

    def measure(point, directory):
        address = endpoint_address(point, ip, server_host.get("rdma_ip"))
        fabric = point.get("backend") == "libfabric"
        nic = point["backend"] in grid.NIC_BACKENDS
        limit = client_budget(point)

        def command(role):
            return shlex.join(endpoint_command(point, role, address, mana_sha256, rust_log))

        log = directory / "server.log"
        with log.open("w") as stderr, subprocess.Popen(
                [*server, command("server")], stdin=subprocess.PIPE, stdout=stderr, stderr=stderr) as proc:
            try:
                deadline = time.monotonic() + (NIC_STARTUP if nic else 20)
                ready = ready_message(address, point["backend"])
                while ready not in log.read_text():
                    if proc.poll() is not None:
                        raise RuntimeError(f"server exited before listening ({proc.returncode})")
                    if time.monotonic() >= deadline:
                        raise RuntimeError("server startup timed out")
                    time.sleep(0.05)
                with (directory / "bench-client.json").open("w") as output, \
                        (directory / "client.log").open("w") as errors, \
                        subprocess.Popen([*client, command("client")], stdin=subprocess.PIPE,
                                         stdout=output, stderr=errors) as client_run:
                    try:
                        # Keep stdin open until exit; EOF cancels the remote client.
                        client_run.wait(timeout=limit + 20)
                    finally:
                        if client_run.poll() is None:
                            client_run.stdin.close()
                            try:
                                client_run.wait(timeout=NIC_RECOVERY if grid.binary_family(point, "client") in grid.NIC_BACKENDS else 15)
                            except subprocess.TimeoutExpired:
                                client_run.kill()
                                client_run.wait()
                if fabric and not client_run.returncode:
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        raise RuntimeError("libfabric server drain timed out") from None
            finally:
                if proc.poll() is None:
                    try:
                        # EOF cancels a failed libfabric run; other servers use SIGTERM.
                        proc.communicate(input=None if fabric else b"stop\n",
                                         timeout=NIC_RECOVERY if nic else 20)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        raise RuntimeError("SSH server shutdown timed out") from None
        if proc.returncode or client_run.returncode:
            raise RuntimeError(f"server exit {proc.returncode}, client exit {client_run.returncode}")
        check_shutdown(log, fabric)

    return measure
