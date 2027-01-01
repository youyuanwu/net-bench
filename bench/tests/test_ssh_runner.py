import contextlib
import csv
import hashlib
import io
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import collect
import cli
import grid
import mana_counters
import report
import ssh_runner
from model import ManaFix, Nic


class SSHRunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "bin").mkdir()
        (self.root / "results").mkdir()
        home = patch.dict(os.environ, HOME=temp.name)
        home.start()
        self.addCleanup(home.stop)
        hosts = {"vm1": dict(ansible_host="server", rdma_ip="192.0.2.1"),
                 "vm2": dict(ansible_host="client")}
        self.inventory = json.dumps({"_meta": {"hostvars": hosts}})
        self.measure = self.launcher()
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "rdma-read"]))
        self.executable("server", """
            echo "$@" >server.args
            stop() { echo '{"event":"shutdown","status":"ok"}'; exit "$server_rc"; }
            trap stop TERM
            echo '{"event":"ready","backend":"rdma","address":"192.0.2.1:50051"}'
            while true; do sleep 0.02; done
        """)
        self.executable("client", """
            echo "$@" >client.args
            echo "$RUST_LOG" >&2
            echo '{"result_version":1,"backend":"rdma","mode":"stream-echo","transport":"read-ring",
                   "completion_mode":"shared-fd","api_version":"v3",
                   "connections":1,"in_flight":1,"threads":1,"duration_secs":3,"payload_bytes":64,
                   "total_requests":30,"throughput_rps":10,"errors":0,"latency_us":{"p50":1,"p99":2},
                   "cpu_us_per_op":10,"peak_rss_kb":1024}'
            exit "$client_rc"
        """)

    def launcher(self, rust_log="info"):
        # Run the real endpoint supervisors locally, without Ansible, network or RDMA.
        with patch.object(ssh_runner, "ssh_command", return_value=["sh", "-c"]), \
                patch.object(subprocess, "run") as query:
            query.return_value.stdout = self.inventory
            return ssh_runner.launcher("inventory", rust_log)

    def executable(self, role, script, prefix="rdma"):
        binary = self.root / "bin" / f"{prefix}-bench-{role}"
        binary.write_text(f'#!/bin/sh\necho "$RDMAV_DRIVERS" >{role}.driver\n'
                          f'echo "$LD_LIBRARY_PATH" >{role}.libs\n' + script)
        binary.chmod(0o755)

    def run_point(self, server=0, client=0):
        with patch.dict(os.environ, server_rc=str(server), client_rc=str(client)):
            collect.run([self.point], self.cfg, self.root, self.measure)

    def test_matching_modes_and_private_address(self):
        self.run_point()
        for role, flag in (("server", "--bind"), ("client", "--connect")):
            args = (self.root / f"{role}.args").read_text()
            self.assertIn(f"{flag} 192.0.2.1:50051", args)
            self.assertIn("--completion-mode shared-fd", args)
            self.assertNotIn("--api-version", args)
        self.assertIn("--duration 3", args)
        self.assertIn("--warmup 1", args)
        self.assertTrue((self.root / "results/00000-1.json").exists())

    def simulate_mana(self):
        (self.root / "mana").mkdir()
        for device in ("srv0", "cli0"):
            base = self.root / device
            (base / "device").mkdir(parents=True)
            (base / "device/driver").symlink_to(self.root / "mana")
            port = base / "ports/1"
            (port / "hw_counters").mkdir(parents=True)
            (port / "state").write_text("4: ACTIVE\n")
            for key in mana_counters.EVENTS + mana_counters.FAULTS:
                (port / "hw_counters" / key).write_text("10\n")
        probe = f"""
import json, sys
from pathlib import Path
sys.path.insert(0, {str(Path(mana_counters.__file__).parent)!r})
import mana_counters
mana_counters.IB_DEVICES = Path.home()
print(json.dumps(mana_counters.snapshot(sys.argv[1])))
"""
        remote = patch.object(ssh_runner, "MANA_PROBE", probe)
        remote.start()
        self.addCleanup(remote.stop)
        self.point = replace(self.point, server="srv0", client="cli0", mana_counters=True)

    def test_whole_trial_mana_counts_include_startup_and_shutdown(self):
        self.simulate_mana()
        self.executable("server", """
            echo 13 >srv0/ports/1/hw_counters/responder_rnr_nak
            stop() {
                echo 12 >srv0/ports/1/hw_counters/requester_timeout
                echo '{"event":"shutdown","status":"ok"}'
                exit 0
            }
            trap stop TERM
            echo '{"event":"ready","backend":"rdma","address":"192.0.2.1:50051"}'
            while true; do sleep 0.02; done
        """)
        client = self.root / "bin/rdma-bench-client"
        client.write_text(client.read_text().replace('echo "$@" >client.args',
                                                      "echo 13 >cli0/ports/1/hw_counters/requester_rnr_nak"))
        self.run_point()
        path = self.root / "results/00000-1.json"
        data = json.loads(path.read_text())
        self.assertEqual(data["mana_snapshots"]["client"]["before"]["values"]["requester_rnr_nak"], 10)
        collect.save(self.root / "plan.json", dict(schema_version=2, settings=self.cfg.archive(),
                                                   points=[self.point.archive()], revisions={}))
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["report", str(self.root)])
        with (self.root / "summary.csv").open() as stream:
            row, = csv.DictReader(stream)
        self.assertEqual((row["client_requester_rnr_nak"], row["server_responder_rnr_nak"],
                          row["server_requester_timeout"], row["client_requester_timeout"]), ("3", "3", "2", "0"))
        self.assertIn("Whole-trial port-wide deltas", (self.root / "report.md").read_text())
        after = data["mana_snapshots"]["client"]["after"]
        for change in (dict(boot_id="other"), dict(device="srv0"), dict(monotonic_ns=0),
                       dict(values={}), dict(values=dict(after["values"], requester_timeout=True))):
            with self.subTest(change=change), patch.dict(after, change):
                collect.save(path, data)
                with self.assertRaisesRegex(ValueError, "MANA"):
                    cli.main(["report", str(self.root)])

    def test_mana_missing_counter_stops_before_launch_and_faults_preserve_evidence(self):
        self.simulate_mana()
        counters = self.root / "cli0/ports/1/hw_counters"
        (counters / "general_hw_error").unlink()
        with self.assertRaisesRegex(RuntimeError, "client MANA before snapshot failed"):
            self.run_point()
        self.assertFalse((self.root / "server.args").exists())
        (counters / "general_hw_error").write_text("10")
        client = self.root / "bin/rdma-bench-client"
        script = client.read_text()
        for value, reason in ((9, "reset"), (11, "MANA fault")):
            client.write_text(script.replace('echo "$@" >client.args',
                                             f"echo {value} >cli0/ports/1/hw_counters/general_hw_error"))
            with self.assertRaisesRegex(RuntimeError, reason):
                self.run_point()
        self.assertEqual(len(list(self.root.glob("failures/*/mana-server-after.json"))), 2)
        self.assertFalse(list((self.root / "results").iterdir()))

    def test_failed_mana_after_probe_does_not_mask_client_failure(self):
        self.simulate_mana()
        self.executable("client", """
            rm cli0/ports/1/hw_counters/requester_timeout
            exit 2
        """)
        with self.assertRaisesRegex(RuntimeError, "client exit 2; client MANA after snapshot failed"):
            self.run_point()
        failure, = (self.root / "failures").iterdir()
        self.assertIn("requester_timeout", (failure / "mana-client-after.log").read_text())
        self.assertEqual(json.loads((failure / "mana-server-after.json").read_text())["device"], "srv0")
        self.assertFalse(list((self.root / "results").iterdir()))

    def test_readiness_requires_expected_backend_and_address_on_stdout(self):
        self.executable("server", """
            trap 'exit 0' TERM
            echo 'v3 server listening on 192.0.2.1:50051 (stream-echo/read-ring, SharedFd)' >&2
            echo "$event"
            while true; do sleep 0.02; done
        """)
        for backend, address in (("tcp", "192.0.2.1:50051"), ("rdma", "192.0.2.1:50052"),
                                 ("rdma", "192.0.2.2:50051")):
            event = json.dumps(dict(event="ready", backend=backend, address=address))
            with patch.dict(os.environ, event=event), self.assertRaisesRegex(RuntimeError, "expected .*server"):
                self.run_point()
            self.assertFalse((self.root / "client.args").exists())

    def test_split_networks_use_primary_for_rdma_and_secondary_for_tcp(self):
        hosts = json.loads(self.inventory)
        hosts["_meta"]["hostvars"]["vm1"].update(data_ip="192.0.2.2", rdma_ip="192.0.2.1")
        self.inventory = json.dumps(hosts)
        self.measure = self.launcher()
        self.run_point()
        self.assertIn("--connect 192.0.2.1:50051", (self.root / "client.args").read_text())
        _, points = grid.plan(cli.parser().parse_args(
            ["sweep", "--profile", "smoke", "--flavor", "tcp,dpdk,rdma-read,fabric-read,rsocket"]))
        self.assertEqual([ssh_runner.endpoint_address(p, "192.0.2.2", "192.0.2.1") for p in points],
                         ["192.0.2.2:50051"] * 2 + ["192.0.2.1:50051"] * 3)

    def test_h3_runs_unprivileged_endpoints_on_the_data_network(self):
        hosts = json.loads(self.inventory)
        hosts["_meta"]["hostvars"]["vm1"]["data_ip"] = "192.0.2.2"
        self.inventory = json.dumps(hosts)
        self.measure = self.launcher()
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(
            ["sweep", "--profile", "smoke", "--workload", "grpc", "--flavor", "h3-quiche"]))
        self.executable("server", """
            trap 'echo "{\\"event\\":\\"shutdown\\",\\"status\\":\\"ok\\"}"; exit 0' TERM
            echo '{"event":"ready","backend":"h3","address":"192.0.2.2:50051"}'
            while true; do sleep 0.02; done
        """, "h3")
        self.executable("client", """
            echo "$@" >client.args
            test "$SSL_CERT_FILE" = certs/cert.pem || exit 1
            echo '{"result_version":1,"backend":"h3","flavor":"h3-quiche","mode":"h3","transport":"quiche",
                   "connections":1,"in_flight":1,"threads":1,"duration_secs":3,"payload_bytes":64,
                   "total_requests":30,"throughput_rps":10,"errors":0,"latency_us":{"p50":1,"p99":2},
                   "cpu_us_per_op":10,"peak_rss_kb":1024}'
        """, "h3")
        self.run_point()
        self.assertIn("--connect 192.0.2.2:50051 --mode h3 --transport quiche", (self.root / "client.args").read_text())

    def test_valid_json_cannot_mask_either_endpoint_failing(self):
        for server, client in ((1, 0), (0, 2)):
            with self.assertRaisesRegex(RuntimeError, f"server exit {server}, client exit {client}"):
                self.run_point(server, client)
        self.assertFalse(list((self.root / "results").iterdir()))
        self.assertEqual(len(list(self.root.glob("failures/*/server.log"))), 2)

    def dpdk_endpoints(self):
        supervisor = self.root / "bin/ssh_endpoint.py"
        supervisor.write_text(ssh_runner.SUPERVISOR)
        self.executable("server", """
            stop() { echo '{"event":"shutdown","status":"ok"}'; exit 0; }
            trap stop TERM
            echo '{"event":"ready","backend":"dpdk","address":"192.0.2.1:50051"}'
            while true; do sleep 0.02; done
        """, "dpdk")
        self.executable("client", """
            echo "$@" >client.args
            echo '{"result_version":1,"backend":"dpdk","flavor":"dpdk","mode":"echo","transport":"tcp","connections":1,
                   "in_flight":1,"threads":1,"duration_secs":3,"payload_bytes":64,
                   "total_requests":30,"errors":0,"throughput_rps":10,"latency_us":{"p50":1,"p99":2},
                   "cpu_us_per_op":10,"peak_rss_kb":1024}'
        """, "dpdk")
        return supervisor

    def test_dpdk_runs_the_installed_client_and_requires_its_hash(self):
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "dpdk"]))
        server = Nic("192.0.2.1", "192.0.2.2", "10.0.1.4", "192.0.2.254", "c001:00:02.0",
                     "00:0d:3a:01:02:03", "mlx5", cores=(3,))
        client = replace(server, ip=server.peer, peer=server.ip, management_ip="10.0.1.5",
                         pci="c002:00:02.0", mac="00:0d:3a:01:02:04", cores=(4,))
        self.point = replace(self.point, server=server, client=client)
        supervisor = self.dpdk_endpoints()
        with patch.object(ssh_runner, "NIC_SUPERVISOR", [sys.executable, "-I", str(supervisor)]):
            self.run_point()
        args = (self.root / "client.args").read_text().split()
        flags = dict(zip(args[::2], args[1::2], strict=True))
        self.assertEqual(flags["--bind"], "192.0.2.2")
        self.assertEqual(flags["--connect"], "192.0.2.1:50051")
        self.assertEqual(flags["--cores"], "4")
        self.assertEqual(flags["--pci"], "c002:00:02.0")
        self.assertNotIn("--poll-mode", flags)
        collect.save(self.root / "plan.json", dict(schema_version=2, settings=self.cfg.archive(), points=[self.point.archive()]))
        env = {"vm1": {"sha256": {"dpdk-bench-server": "server"}},
               "vm2": {"sha256": {"rdma-bench-client": "wrong"}}}
        collect.save(self.root / "environment.json", env)
        with self.assertRaisesRegex(ValueError, "missing hash for dpdk-bench-client"):
            report.comparison_input(self.root)

    def test_dpdk_rejects_address_drift_before_launch(self):
        _, (point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "dpdk"]))
        server = Nic("192.0.2.2", "192.0.2.1", "10.0.1.4", "192.0.2.254", "c001:00:02.0",
                     "00:0d:3a:01:02:03", "mlx5", cores=(3,))
        point = replace(point, server=server)
        with self.assertRaisesRegex(ValueError, "address changed"):
            self.measure(point, self.root)
        self.assertFalse((self.root / "server.args").exists())

    def test_xdp_supervises_both_roles_and_rejects_route_drift(self):
        _, (native,) = grid.plan(cli.parser().parse_args(
            ["sweep", "--profile", "smoke", "--flavor", "xdp", "--rate", "500"]))
        address = "10.0.2.4:50051"
        device = Nic("10.0.2.4", "10.0.2.5", "10.0.1.4", "10.0.2.1", "7870:00:00.0",
                     "00:0d:3a:01:02:03", "mana", vf="ens1d1")
        native = replace(native, server=device)
        server = ssh_runner.endpoint_command(native, "server", address, "info")
        self.assertIn("--xdp", server)
        self.assertEqual(server[-4:], ["--interface", "ens1d1", "--bind", address])
        native = replace(native, client=replace(device, management_ip="10.0.1.5", ip=device.peer,
                                               peer=device.ip, mac="00:0d:3a:01:02:04", vf="ens2d1"))
        client = ssh_runner.endpoint_command(native, "client", address, "info")
        self.assertEqual(client[:len(ssh_runner.NIC_SUPERVISOR)], ssh_runner.NIC_SUPERVISOR)
        self.assertIn("--interface ens2d1 --bind 10.0.2.5 --connect " + address, " ".join(client))
        self.assertEqual(client[-2:], ["--target-rps", "500"])
        native = replace(native, client=replace(native.client, peer="10.0.2.6"))
        with self.assertRaisesRegex(ValueError, "routes disagree"):
            ssh_runner.endpoint_command(native, "client", address, "info")

    def test_xdp_supervisor_passes_resized_rss_to_the_binary(self):
        supervisor = self.root / "bin/ssh_endpoint.py"
        supervisor.write_text(ssh_runner.SUPERVISOR)
        supervisor.with_name("xdp_handoff.py").write_text("""
from contextlib import contextmanager

@contextmanager
def handoff(*args):
    yield {"rss-indirection-table": [0, 1, 0, 1]}
""")
        self.executable("client", 'printf "%s\\n" "$@" >client.args', "xdp")
        with subprocess.Popen([sys.executable, "-I", supervisor, "client", "5", "0", "--xdp",
                               "10.0.1.4", "10.0.2.5", "mac", "pci", "--queues", "2", "--mana-rss",
                               '{"rss-indirection-table":[0,1,2,3]}'], stdin=subprocess.PIPE) as child:
            self.assertEqual(child.wait(timeout=10), 0)
        args = (self.root / "client.args").read_text().splitlines()
        self.assertEqual(json.loads(args[args.index("--mana-rss") + 1]), {"rss-indirection-table": [0, 1, 0, 1]})

    def test_mana_handoff_is_symmetric_and_separate_from_rdma_backport(self):
        _, (point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "dpdk"]))
        device = Nic("10.0.2.4", "10.0.2.5", "10.0.1.4", "10.0.2.1", "7870:00:00.0",
                     "00:0d:3a:01:02:03", "mana", cores=(0,))
        point = replace(point, server=device, client=replace(device, management_ip="10.0.1.5", ip=device.peer,
                                                            peer=device.ip, mac="00:0d:3a:01:02:04", cores=(1,)))
        server, client = [ssh_runner.endpoint_args(point, role, "10.0.2.4:50051", "info")
                          for role in ("server", "client")]
        self.assertEqual(server[server.index("--dpdk"):server.index("--bind")],
                         ["--dpdk", "--mana-handoff", "10.0.1.4", "10.0.2.5"])
        self.assertEqual(client[client.index("--dpdk"):client.index("--bind")],
                         ["--dpdk", "--mana-handoff", "10.0.1.5", "10.0.2.4"])
        self.assertNotIn("--mana-provider", server + client)

        # The server must outlive client startup, measurement and NIC restoration.
        cleanup = 15 + 7 + 2 * 5 + 12 + 3
        self.assertGreater(ssh_runner.client_budget(point), ssh_runner.NIC_STARTUP + int(client[1]) + cleanup)
        self.assertGreater(int(server[1]), ssh_runner.client_budget(point))

    def test_mana_signals_during_restoration_do_not_interrupt_cleanup_or_report_success(self):
        supervisor = self.root / "bin/ssh_endpoint.py"
        supervisor.write_text(ssh_runner.SUPERVISOR)
        supervisor.with_name("dpdk_handoff.py").write_text("""
from contextlib import contextmanager
from pathlib import Path
import signal

@contextmanager
def handoff(*args):
    try:
        yield "test-channel"
    finally:
        signal.raise_signal(signal.SIGHUP)
        signal.raise_signal(signal.SIGTERM)
        Path("restored").touch()
""")
        self.executable("server", "exec sleep 10", "dpdk")
        result = subprocess.run([sys.executable, "-I", supervisor, "server", "5", "0",
                                 "--dpdk", "--mana-handoff", "192.0.2.1", "192.0.2.2"],
                                input="stop\n", text=True, capture_output=True, timeout=5)
        self.assertTrue((self.root / "restored").exists(), result.stderr)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("supervisor interrupted", result.stderr)

    def test_dpdk_compaction_is_supervisor_only_and_reported_for_both_hosts(self):
        self.cfg, (point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "dpdk"]))
        self.assertNotIn("dpdk_compact", point.archive())
        device = Nic("192.0.2.1", "192.0.2.2", "10.0.1.4", "192.0.2.254", "7870:00:00.0",
                     "00:0d:3a:01:02:03", "mana", cores=(0,))
        self.point = replace(point, dpdk_compact=True, server=device,
                             client=replace(device, ip=device.peer, peer=device.ip, management_ip="10.0.1.5"))
        supervisor = self.dpdk_endpoints()
        supervisor.with_name("dpdk_handoff.py").write_text("""
from contextlib import contextmanager
import sys

@contextmanager
def handoff(management_ip, peer, args, compact):
    assert compact and args[0] == "--bind" and "--dpdk-compact" not in args
    print("DPDK compaction: WARNING: still below 4 blocks; proceeding", file=sys.stderr)
    yield "test-channel"
""")
        with patch.object(ssh_runner, "NIC_SUPERVISOR", [sys.executable, "-I", str(supervisor)]), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            self.run_point()
        for role in ("server", "client"):
            self.assertIn(f"{role}: DPDK compaction: WARNING", errors.getvalue())
        sample = self.root / "results/00000-1.json"
        self.assertEqual(report.read_sample(sample, self.point.archive())["dpdk_compact"], 4)
        with self.assertRaisesRegex(ValueError, "dpdk_compact"):
            report.read_sample(sample, replace(self.point, dpdk_compact=False).archive())

    def test_debug_run_requires_shutdown_and_always_preserves_failure_logs(self):
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(["run", "--rust-log", "debug"]))
        self.measure = self.launcher(rust_log=self.cfg.rust_log)
        self.executable("server", """
            trap 'echo "$marker"; exit 0' TERM
            echo '{"event":"ready","backend":"rdma","address":"192.0.2.1:50051"}'
            while true; do sleep 0.02; done
        """)
        with patch.dict(os.environ, marker=""), self.assertRaisesRegex(RuntimeError, "missing graceful server shutdown"):
            self.run_point()
        self.assertFalse(list((self.root / "results").iterdir()))
        self.assertEqual(next(self.root.glob("failures/*/client.log")).read_text().strip(), "debug")
        with patch.dict(os.environ, marker='{"event":"shutdown","status":"ok"}'):
            self.run_point()
        self.assertFalse((self.root / "logs").exists())
        self.assertTrue((self.root / "results/00000-1.json").is_file())

    def test_debug_run_forwards_provider_devices_and_client_only_rate(self):
        _, (point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "fabric-read", "--rate", "100"]))
        point = replace(point, server="server0", client="client1", mana=ManaFix("hash", "unused"))
        address = ssh_runner.endpoint_address(point, "192.0.2.2", "192.0.2.1")
        for role, device in (("server", "server0"), ("client", "client1")):
            args = ssh_runner.endpoint_args(point, role, address, "info,bench=debug")
            self.assertIn("192.0.2.1:50051", args)
            self.assertEqual(args[args.index("--device") + 1], device)
            self.assertEqual(args[args.index("--rust-log") + 1], "info,bench=debug")
            self.assertEqual(args[args.index("--mana-provider") + 1], "hash")
            if role == "server":
                self.assertNotIn("--target-rps", args)
            else:
                self.assertEqual(args[-2:], ["--target-rps", "100"])

    def libfabric_endpoints(self):
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "fabric-read"]))
        self.point = replace(self.point, server="server0", client="client1")
        self.executable("server", """
            echo "$@" >server.args
            trap 'exit 9' TERM
            echo '{"event":"ready","backend":"libfabric","address":"192.0.2.1:50051"}'
            while [ ! -e client.args ]; do sleep 0.01; done
            sleep 0.1
            echo '{"event":"shutdown","status":"ok"}'
            exit "$server_rc"
        """, "libfabric")
        self.executable("client", """
            echo "$@" >client.args
            echo "$FI_MR_CACHE_MONITOR" >monitor
            echo '{"result_version":1,"mode":"stream-echo","backend":"libfabric","transport":"read-ring",
                   "completion_mode":"fd","connections":1,"in_flight":1,"threads":1,
                   "duration_secs":3,"payload_bytes":64,"total_requests":30,"threading":"shared",
                   "cpu_us_per_op":10,"peak_rss_kb":1024,
                   "throughput_rps":10,"errors":0,"latency_us":{"p50":1,"p99":2}}'
            exit "$client_rc"
        """, "libfabric")

    def test_libfabric_uses_role_devices_and_drains_without_sigterm(self):
        self.libfabric_endpoints()
        with patch.dict(os.environ):
            os.environ.pop("FI_MR_CACHE_MONITOR", None)
            self.run_point()
        for role, device in (("server", "server0"), ("client", "client1")):
            args = (self.root / f"{role}.args").read_text()
            self.assertIn(f"--device {device}", args)
            self.assertIn("--ring-queue-depth 43", args)
            self.assertNotIn("--threading", args)
            self.assertNotIn("--cert", args)
            self.assertNotIn("--key", args)
            self.assertNotIn("--libfabric", args)
        self.assertEqual((self.root / "monitor").read_text().strip(), "disabled")
        result = json.loads((self.root / "results/00000-1.json").read_text())
        self.assertEqual(result["provider"], "verbs")
        self.assertNotIn("api_version", result)

    def test_libfabric_failed_drain_rejects_successful_client(self):
        self.libfabric_endpoints()
        with self.assertRaisesRegex(RuntimeError, "server exit 3, client exit 0"):
            self.run_point(server=3)
        self.assertFalse(list((self.root / "results").iterdir()))

    def test_only_rdma_endpoints_use_the_selected_mana_provider(self):
        self.libfabric_endpoints()
        driver = self.root / "bin/libmana-2e9811b6"
        Path(f"{driver}-rdmav59.so").write_bytes(b"backport")
        selected = replace(self.point, mana=ManaFix(hashlib.sha256(b"backport").hexdigest(), "unused"))
        with patch.dict(os.environ, RDMAV_DRIVERS="", LD_LIBRARY_PATH="", server_rc="0", client_rc="0"):
            for point, expected in ((self.point, ""), (selected, str(driver))):
                (self.root / "client.args").unlink(missing_ok=True)
                self.measure(point, self.root)
                for role in ("server", "client"):
                    self.assertEqual((self.root / f"{role}.driver").read_text().strip(), expected)
                    self.assertEqual((self.root / f"{role}.libs").read_text().strip(), "")
            _, (tcp,) = grid.plan(cli.parser().parse_args(
                ["collect", "--profile", "smoke", "--flavor", "tcp"]))
            self.executable("server", """
                stop() { echo '{"event":"shutdown","status":"ok"}'; exit 0; }
                trap stop TERM
                echo '{"event":"ready","backend":"tcp","address":"192.0.2.1:50051"}'
                while true; do sleep 0.02; done
            """)
            self.measure(tcp, self.root)
            for role in ("server", "client"):
                self.assertEqual((self.root / f"{role}.driver").read_text().strip(), "")
                self.assertEqual((self.root / f"{role}.libs").read_text().strip(), "")

    def test_private_librdmacm_is_rsocket_only_and_rechecked_at_launch(self):
        (self.root / "bin/libmana-2e9811b6-rdmav59.so").write_bytes(b"backport")
        directory = self.root / "bin/mana-rsocket"
        directory.mkdir()
        library = directory / "librdmacm.so.1"
        library.write_bytes(b"patched")
        fix = ManaFix(hashlib.sha256(b"backport").hexdigest(), hashlib.sha256(b"patched").hexdigest())
        with patch.dict(os.environ, LD_LIBRARY_PATH="", server_rc="0", client_rc="0"):
            self.measure(replace(self.point, mana=fix), self.root)
            for role in ("server", "client"):
                self.assertEqual((self.root / f"{role}.libs").read_text().strip(), "")
            _, (self.point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "rsocket"]))
            self.point = replace(self.point, mana=fix)
            self.executable("server", """
                trap 'echo "{\\"event\\":\\"shutdown\\",\\"status\\":\\"ok\\"}"; exit 0' TERM
                echo '{"event":"ready","backend":"rsocket","address":"192.0.2.1:50051"}'
                while true; do sleep 0.02; done
            """)
            self.measure(self.point, self.root)
            for role in ("server", "client"):
                self.assertEqual((self.root / f"{role}.libs").read_text().strip(), str(directory))
            library.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "before listening"):
                self.measure(self.point, self.root)
            self.assertIn("library changed", (self.root / "server.log").read_text())

    def test_changed_mana_provider_fails_before_server_launch(self):
        self.libfabric_endpoints()
        (self.root / "bin/libmana-2e9811b6-rdmav59.so").write_bytes(b"changed")
        self.point = replace(self.point, mana=ManaFix(hashlib.sha256(b"original").hexdigest(), "unused"))
        with self.assertRaisesRegex(RuntimeError, "before listening"):
            self.run_point()
        self.assertFalse((self.root / "server.args").exists())
        self.assertIn("provider changed", next(self.root.glob("failures/*/server.log")).read_text())

    def test_failed_libfabric_client_cancels_waiting_server(self):
        self.libfabric_endpoints()
        self.executable("server", """
            echo '{"event":"ready","backend":"libfabric","address":"192.0.2.1:50051"}'
            echo $$ >server.pid
            exec sleep 30
        """, "libfabric")
        with self.assertRaisesRegex(RuntimeError, "client exit 2"):
            self.run_point(client=2)
        pid = int((self.root / "server.pid").read_text())
        self.assertFalse(Path(f"/proc/{pid}").exists())
        self.assertIn("server controller disconnected",
                      next(self.root.glob("failures/*/server.log")).read_text())

    def test_client_disconnect_terminates_and_reaps_child(self):
        self.executable("client", "echo $$; exec sleep 5")
        endpoint = Path(ssh_runner.__file__).with_name("ssh_endpoint.py")
        with subprocess.Popen([sys.executable, endpoint, "client", "10", "0"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as supervisor:
            pid = int(supervisor.stdout.readline())
            supervisor.stdin.close()
            self.assertNotEqual(supervisor.wait(timeout=2), 0)
            self.assertIn("client controller disconnected", supervisor.stderr.read())
            self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_memory_guard_stops_before_starting_client(self):
        with patch.object(ssh_runner, "MIN_AVAILABLE_MB", 10**12), \
                self.assertRaisesRegex(RuntimeError, "before listening"):
            self.run_point()
        self.assertFalse((self.root / "client.args").exists())
        self.assertIn("MiB available", next(self.root.glob("failures/*/server.log")).read_text())
