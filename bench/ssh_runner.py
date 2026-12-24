"""Ansible host discovery and bounded benchmark execution over direct SSH."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

import host_probe
import lifecycle
from backends import adapter
from backends.base import server_address
from model import BenchmarkPoint, ManaFix, Role

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "infra/ansible"
SUPERVISOR = Path(__file__).with_name("ssh_endpoint.py").read_text()
NIC_SUPERVISOR = ["sudo", "-A", "/usr/bin/python3", "-I", "/usr/local/libexec/net-bench/ssh_endpoint.py"]
MIN_AVAILABLE_MB = 256
SERVER_GRACE = 60
# MANA can spend up to 45s probing and switching drivers before the server
# timer starts. Allow another minute for child exit, rebind and route recovery.
NIC_STARTUP = 60
NIC_RECOVERY = 60


def verify_rsocket_libraries(hosts):
    directory = ROOT / "build/mana"
    for name, key in (("libmana-2e9811b6-rdmav59.so", "sha256"), ("librdmacm.so.1", "rsocket_sha256")):
        path = directory / name
        if not path.is_file():
            raise ValueError(f"Missing controller build of {name}; run just deploy-mana-fix")
        expected = host_probe.digest(path)
        for role, host in hosts.items():
            if host["mana"].get(key) != expected:
                raise ValueError(f"{role}: {name} differs from controller build; run just deploy-mana-fix")


def discover(inventory, families, mana_rearm_fix=False, rdma=True, rsocket=False):
    with tempfile.TemporaryDirectory() as tmp:
        extra = {"bench_facts_dir": tmp, "bench_families": families, "bench_mana_fix": mana_rearm_fix,
                 "bench_rdma": rdma, "bench_mana_rsocket": mana_rearm_fix and rsocket}
        subprocess.run(["ansible-playbook", "-i", inventory, PLAYBOOKS / "bench_facts.yml",
                        "-e", json.dumps(extra)], check=True, timeout=120)
        hosts = {host: json.loads((Path(tmp) / f"{host}.json").read_text())
                 for host in ("vm1", "vm2")}
        if mana_rearm_fix and hosts["vm1"]["mana"] != hosts["vm2"]["mana"]:
            raise ValueError("MANA providers differ between hosts; run just deploy-mana-fix")
        if mana_rearm_fix and rsocket:
            verify_rsocket_libraries(hosts)
        return hosts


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


def endpoint_address(point, ip, rdma_ip):
    # MANA supports RDMA-CM only on port 1, even when both ports report ACTIVE.
    if rdma_ip and adapter(point).uses_rdma:
        return server_address(rdma_ip)
    return server_address(ip)


def client_budget(point):
    # The server stays up until the client's NIC has returned to Linux.
    handoff = NIC_STARTUP + NIC_RECOVERY if adapter(point).privileged else 0
    return point.load.client_timeout + handoff


def endpoint_args(point: BenchmarkPoint, role: Role, address, mana: ManaFix | None, rust_log):
    limit = client_budget(point) + SERVER_GRACE if role == "server" else point.load.client_timeout
    spec = adapter(point).endpoint(point, role, address, mana=mana)
    return [role, str(limit), str(MIN_AVAILABLE_MB), "--rust-log", rust_log, *spec.supervisor_args, *spec.arguments]


def endpoint_command(point, role, address, mana, rust_log):
    args = endpoint_args(point, role, address, mana, rust_log)
    if adapter(point).privileged:
        # Only the installed supervisor and endpoint run privileged, never inline
        # Python or a binary from the benchmark login's writable directory.
        return [*NIC_SUPERVISOR, *args]
    return ["python3", "-c", SUPERVISOR, *args]


def launcher(inventory, mana: ManaFix | None = None, rust_log="info"):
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
        backend = adapter(point)
        nic = backend.privileged
        limit = client_budget(point)

        def command(role):
            return shlex.join(endpoint_command(point, role, address, mana, rust_log))

        log = directory / "server.log"
        events = directory / "server.events.log"
        with log.open("w") as stderr, events.open("w") as stdout, subprocess.Popen(
                [*server, command("server")], stdin=subprocess.PIPE, stdout=stdout, stderr=stderr) as proc:
            try:
                lifecycle.wait_ready(proc, events, point.flavor.backend, address, NIC_STARTUP if nic else 20)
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
                                client_run.wait(timeout=NIC_RECOVERY if nic else 15)
                            except subprocess.TimeoutExpired:
                                client_run.kill()
                                client_run.wait()
                if backend.drains and not client_run.returncode:
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        raise RuntimeError(f"{backend.family} server drain timed out") from None
            finally:
                if proc.poll() is None:
                    try:
                        # EOF cancels a failed libfabric run; other servers use SIGTERM.
                        proc.communicate(input=None if backend.drains else b"stop\n",
                                         timeout=NIC_RECOVERY if nic else 20)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        raise RuntimeError("SSH server shutdown timed out") from None
        if proc.returncode or client_run.returncode:
            raise RuntimeError(f"server exit {proc.returncode}, client exit {client_run.returncode}")
        lifecycle.check_shutdown(events)

    return measure
