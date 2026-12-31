"""Ansible host discovery and bounded benchmark execution over direct SSH."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

import dpdk_handoff
import lifecycle
import mana_counters
from backends import adapter
from backends.base import server_address
from model import BenchmarkPoint, Role

PLAYBOOKS = Path(__file__).resolve().parents[1] / "infra/ansible"
SUPERVISOR = Path(__file__).with_name("ssh_endpoint.py").read_text()
MANA_PROBE = Path(__file__).with_name("mana_counters.py").read_text()
NIC_SUPERVISOR = ["sudo", "-A", "/usr/bin/python3", "-I", "/usr/local/libexec/net-bench/ssh_endpoint.py"]
MIN_AVAILABLE_MB = 256
SERVER_GRACE = 60
# MANA can spend up to 45s probing and switching drivers before the server
# timer starts. Allow another minute for child exit, rebind and route recovery.
NIC_STARTUP = 60
NIC_RECOVERY = 60


def discover(inventory, families, rdma=True):
    with tempfile.TemporaryDirectory() as tmp:
        extra = {"bench_facts_dir": tmp, "bench_families": families, "bench_rdma": rdma}
        subprocess.run(["ansible-playbook", "-i", inventory, PLAYBOOKS / "bench_facts.yml",
                        "-e", json.dumps(extra)], check=True, timeout=120)
        hosts = {host: json.loads((Path(tmp) / f"{host}.json").read_text()) for host in ("vm1", "vm2")}
        if "azure" in hosts["vm2"]:
            hosts["azure"] = hosts["vm2"].pop("azure")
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


def endpoint_args(point: BenchmarkPoint, role: Role, address, rust_log):
    limit = client_budget(point) + SERVER_GRACE if role == "server" else point.load.client_timeout
    spec = adapter(point).endpoint(point, role, address)
    return [role, str(limit), str(MIN_AVAILABLE_MB), "--rust-log", rust_log, *spec.supervisor_args, *spec.arguments]


def endpoint_command(point, role, address, rust_log):
    args = endpoint_args(point, role, address, rust_log)
    if adapter(point).privileged:
        # Only the installed supervisor and endpoint run privileged, never inline
        # Python or a binary from the benchmark login's writable directory.
        return [*NIC_SUPERVISOR, *args]
    return ["python3", "-c", SUPERVISOR, *args]


def snapshot_pair(point, directory, phase, server, client):
    def capture(role, ssh, device):
        if not isinstance(device, str):
            raise ValueError(f"missing {role} MANA device")
        command = shlex.join(["python3", "-I", "-c", MANA_PROBE, device])
        path = directory / f"mana-{role}-{phase}.json"
        with path.open("w") as output, path.with_suffix(".log").open("w") as errors:
            try:
                probe = subprocess.run([*ssh, command], stdin=subprocess.DEVNULL, stdout=output, stderr=errors, timeout=25)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"{role} MANA {phase} snapshot timed out") from exc
        if probe.returncode:
            raise RuntimeError(f"{role} MANA {phase} snapshot failed; see {path.with_suffix('.log').name}")
        mana_counters.check_snapshot(json.loads(path.read_text()), device)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(capture, mana_counters.ROLES, (server, client), (point.server, point.client)))


def launcher(inventory, rust_log="info"):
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
            return shlex.join(endpoint_command(point, role, address, rust_log))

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
        if point.dpdk_compact:
            for role in ("server", "client"):
                with (directory / f"{role}.log").open(errors="replace") as stream:
                    for line in stream:
                        if line.startswith(dpdk_handoff.COMPACTION_LOG):
                            print(f"{role}: {line}", file=sys.stderr, end="")
                            break
                    else:
                        raise RuntimeError(f"{role}: missing compaction log; redeploy the DPDK supervisor")

    def observed(point, directory):
        if not point.mana_counters:
            return measure(point, directory)
        snapshot_pair(point, directory, "before", server, client)
        try:
            measure(point, directory)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as failure:
            try:
                snapshot_pair(point, directory, "after", server, client)
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as probe_error:
                raise RuntimeError(f"{failure}; {probe_error}") from failure
            raise
        else:
            snapshot_pair(point, directory, "after", server, client)

    return observed
