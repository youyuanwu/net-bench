import hashlib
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
import report
import ssh_runner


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
            ["collect", "--profile", "smoke", "--flavor", "rsocket"]))
        self.executable("server", """
            echo "$@" >server.args
            trap 'echo "shutdown signal received; draining connections"; exit "$server_rc"' TERM
            echo 'rsocket server listening on 192.0.2.1:50051 (stream-echo/rsocket, Blocking)'
            while true; do sleep 0.02; done
        """)
        self.executable("client", """
            echo "$@" >client.args
            echo '{"mode":"stream-echo","transport":"rsocket","completion_mode":"blocking",
                   "connections":1,"in_flight":1,"threads":1,"duration_secs":3,"payload_bytes":64,
                   "total_requests":30,"throughput_rps":10,"errors":0,"latency_us":{"p50":1,"p99":2},
                   "cpu_us_per_op":10,"peak_rss_kb":1024}'
            exit "$client_rc"
        """)

    def launcher(self, sha256=None):
        # Run the real endpoint supervisors locally, without Ansible, network or RDMA.
        with patch.object(ssh_runner, "ssh_command", return_value=["sh", "-c"]), \
                patch.object(subprocess, "run") as query:
            query.return_value.stdout = self.inventory
            return ssh_runner.launcher("inventory", sha256)

    def executable(self, role, script, prefix="rdma"):
        binary = self.root / "bin" / f"{prefix}-bench-{role}"
        binary.write_text(f'#!/bin/sh\necho "$RDMAV_DRIVERS" >{role}.driver\n' + script)
        binary.chmod(0o755)

    def run_point(self, server=0, client=0):
        with patch.dict(os.environ, server_rc=str(server), client_rc=str(client)):
            collect.run([self.point], self.cfg, self.root, self.measure)

    def test_matching_modes_and_private_address(self):
        self.run_point()
        for role, flag in (("server", "--bind"), ("client", "--connect")):
            args = (self.root / f"{role}.args").read_text()
            self.assertIn(f"{flag} 192.0.2.1:50051", args)
            self.assertIn("--completion-mode blocking", args)
            self.assertNotIn("--api-version", args)
        self.assertIn("--duration 3", args)
        self.assertIn("--warmup 1", args)
        self.assertTrue((self.root / "results/00000-1.json").exists())

    def test_split_networks_use_primary_for_rdma_and_secondary_for_tcp(self):
        hosts = json.loads(self.inventory)
        hosts["_meta"]["hostvars"]["vm1"].update(data_ip="192.0.2.2", rdma_ip="192.0.2.1")
        self.inventory = json.dumps(hosts)
        self.measure = self.launcher()
        self.run_point()
        self.assertIn("--connect 192.0.2.1:50051", (self.root / "client.args").read_text())
        _, points = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "tcp,dpdk,rdma,fabric,rsocket"]))
        self.assertEqual([ssh_runner.endpoint_address(p, "192.0.2.2", "192.0.2.1") for p in points],
                         ["192.0.2.2:50051"] * 2 + ["192.0.2.1:50051"] * 3)

    def test_valid_json_cannot_mask_either_endpoint_failing(self):
        for server, client in ((1, 0), (0, 2)):
            with self.assertRaisesRegex(RuntimeError, f"server exit {server}, client exit {client}"):
                self.run_point(server, client)
        self.assertFalse(list((self.root / "results").iterdir()))
        self.assertEqual(len(list(self.root.glob("failures/*/server.log"))), 2)

    def test_dpdk_server_with_kernel_client_archives_and_checks_role_specific_binaries(self):
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "dpdk-adaptive"]))
        self.point.update(dpdk_ip="192.0.2.1", dpdk_gateway="192.0.2.254", dpdk_pmd="mlx5",
                          dpdk_pci="c001:00:02.0", dpdk_mac="00:0d:3a:01:02:03", dpdk_cores="3")
        supervisor = self.root / "bin/ssh_endpoint.py"
        supervisor.write_text(ssh_runner.SUPERVISOR)
        self.executable("server", """
            echo "$@" >server.args
            trap 'echo "shutdown signal received; draining connections"; exit 0' TERM
            echo 'DPDK server listening on 192.0.2.1:50051 (mode=echo, transport=tcp)'
            while true; do sleep 0.02; done
        """, "dpdk")
        self.executable("client", """
            echo "$@" >client.args
            echo '{"mode":"echo","transport":"tcp","connections":1,"in_flight":1,"threads":1,
                   "duration_secs":3,"payload_bytes":64,"total_requests":30,"errors":0,
                   "throughput_rps":10,"latency_us":{"p50":1,"p99":2},
                   "cpu_us_per_op":10,"peak_rss_kb":1024}'
        """)
        self.measure = self.launcher("not-for-dpdk")
        with patch.object(ssh_runner, "NIC_SUPERVISOR", [sys.executable, "-I", str(supervisor)]):
            self.run_point()
        server = (self.root / "server.args").read_text()
        client = (self.root / "client.args").read_text()
        self.assertIn("--cores 3 --poll-mode adaptive", server)
        self.assertIn("--pci c001:00:02.0", server)
        self.assertNotIn("--connections", server)
        self.assertIn("--connect 192.0.2.1:50051 --mode echo --transport tcp", client)
        self.assertNotIn("--poll-mode", client)
        self.assertNotIn("--completion-mode", client)
        collect.save(self.root / "plan.json", dict(settings=self.cfg, points=[self.point]))
        env = {"vm1": {"sha256": {"dpdk-bench-server": "server"}},
               "vm2": {"sha256": {"rdma-bench-client": "client"}}}
        collect.save(self.root / "environment.json", env)
        _, _, rows = report.comparison_input(self.root)
        self.assertEqual(next(iter(rows.values()))["flavor"], "dpdk-adaptive")
        env["vm1"]["sha256"] = {"rdma-bench-server": "wrong"}
        collect.save(self.root / "environment.json", env)
        with self.assertRaisesRegex(ValueError, "missing hash for dpdk-bench-server"):
            report.comparison_input(self.root)

    def test_dpdk_both_runs_the_installed_client_and_requires_its_hash(self):
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "dpdk-both"]))
        self.point.update(dpdk_ip="192.0.2.1", dpdk_gateway="192.0.2.254", dpdk_pmd="mlx5",
                          dpdk_pci="c001:00:02.0", dpdk_mac="00:0d:3a:01:02:03", dpdk_cores="3",
                          dpdk_peer="192.0.2.2", client_dpdk_peer="192.0.2.1", client_dpdk_ip="192.0.2.2",
                          client_dpdk_gateway="192.0.2.254", client_dpdk_pmd="mlx5",
                          client_dpdk_pci="c002:00:02.0", client_dpdk_mac="00:0d:3a:01:02:04",
                          client_dpdk_cores="4")
        supervisor = self.root / "bin/ssh_endpoint.py"
        supervisor.write_text(ssh_runner.SUPERVISOR)
        self.executable("server", """
            trap 'echo "shutdown signal received; draining connections"; exit 0' TERM
            echo 'DPDK server listening on 192.0.2.1:50051 (mode=echo, transport=tcp)'
            while true; do sleep 0.02; done
        """, "dpdk")
        self.executable("client", """
            echo "$@" >client.args
            echo '{"flavor":"dpdk-both","mode":"echo","transport":"tcp","connections":1,
                   "in_flight":1,"threads":1,"duration_secs":3,"payload_bytes":64,
                   "total_requests":30,"errors":0,"throughput_rps":10,"latency_us":{"p50":1,"p99":2},
                   "cpu_us_per_op":10,"peak_rss_kb":1024}'
        """, "dpdk")
        with patch.object(ssh_runner, "NIC_SUPERVISOR", [sys.executable, "-I", str(supervisor)]):
            self.run_point()
        args = (self.root / "client.args").read_text().split()
        flags = dict(zip(args[::2], args[1::2], strict=True))
        self.assertEqual(flags["--bind"], "192.0.2.2")
        self.assertEqual(flags["--connect"], "192.0.2.1:50051")
        self.assertEqual(flags["--cores"], "4")
        self.assertEqual(flags["--pci"], "c002:00:02.0")
        self.assertNotIn("--poll-mode", flags)
        collect.save(self.root / "plan.json", dict(settings=self.cfg, points=[self.point]))
        env = {"vm1": {"sha256": {"dpdk-bench-server": "server"}},
               "vm2": {"sha256": {"rdma-bench-client": "wrong"}}}
        collect.save(self.root / "environment.json", env)
        with self.assertRaisesRegex(ValueError, "missing hash for dpdk-bench-client"):
            report.comparison_input(self.root)

    def test_dpdk_rejects_address_drift_before_launch(self):
        _, (point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "dpdk"]))
        point["dpdk_ip"] = "192.0.2.2"
        with self.assertRaisesRegex(ValueError, "address changed"):
            self.measure(point, self.root)
        self.assertFalse((self.root / "server.args").exists())

    def test_xdp_supervises_only_native_roles_and_rejects_route_drift(self):
        _, (kernel, native) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "xdp,xdp-both", "--rate", "500"]))
        address = "10.0.2.4:50051"
        for point, peer in ((kernel, "kernel"), (native, "xdp")):
            point.update(xdp_management_ip="10.0.1.4", xdp_ip="10.0.2.4", xdp_peer="10.0.2.5",
                         xdp_mac="00:0d:3a:01:02:03", xdp_pci="7870:00:00.0", xdp_vf="ens1d1")
            server = ssh_runner.endpoint_command(point, "server", address, None, "info")
            self.assertIn("--xdp", server)
            self.assertEqual(server[-6:], ["--interface", "ens1d1", "--bind", address, "--client", peer])
        client = ssh_runner.endpoint_command(kernel, "client", address, None, "info")
        self.assertEqual(client[:2], ["python3", "-c"])
        native.update(client_xdp_management_ip="10.0.1.5", client_xdp_ip="10.0.2.5", client_xdp_peer="10.0.2.4",
                      client_xdp_mac="00:0d:3a:01:02:04", client_xdp_pci="7870:00:00.0", client_xdp_vf="ens2d1")
        client = ssh_runner.endpoint_command(native, "client", address, None, "info")
        self.assertEqual(client[:len(ssh_runner.NIC_SUPERVISOR)], ssh_runner.NIC_SUPERVISOR)
        self.assertIn("--interface ens2d1 --bind 10.0.2.5 --connect " + address, " ".join(client))
        self.assertEqual(client[-2:], ["--target-rps", "500"])
        native["client_xdp_peer"] = "10.0.2.6"
        with self.assertRaisesRegex(ValueError, "routes disagree"):
            ssh_runner.endpoint_command(native, "client", address, None, "info")

    def test_xdp_supervisor_passes_resized_rss_to_the_binary(self):
        supervisor = self.root / "bin/ssh_endpoint.py"
        supervisor.write_text(ssh_runner.SUPERVISOR)
        supervisor.with_name("dpdk_probe.py").write_text("""
from contextlib import contextmanager

@contextmanager
def xdp_handoff(*args):
    yield {"rss-indirection-table": [0, 1, 0, 1]}
""")
        self.executable("client", 'printf "%s\\n" "$@" >client.args', "xdp")
        with subprocess.Popen([sys.executable, "-I", supervisor, "client", "5", "0", "--xdp",
                               "10.0.1.4", "10.0.2.5", "mac", "pci", "--queues", "2", "--mana-rss",
                               '{"rss-indirection-table":[0,1,2,3]}'], stdin=subprocess.PIPE) as child:
            self.assertEqual(child.wait(timeout=10), 0)
        args = (self.root / "client.args").read_text().splitlines()
        self.assertEqual(json.loads(args[args.index("--mana-rss") + 1]), {"rss-indirection-table": [0, 1, 0, 1]})

    def test_mana_handoff_is_server_only_and_separate_from_rdma_backport(self):
        _, (point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "dpdk"]))
        point.update(dpdk_pmd="mana", dpdk_management_ip="10.0.1.4", dpdk_peer="10.0.2.5",
                     dpdk_ip="10.0.2.4", dpdk_gateway="10.0.2.1", dpdk_mac="00:0d:3a:01:02:03",
                     dpdk_pci="7870:00:00.0", dpdk_cores="0")
        server, client = [ssh_runner.endpoint_args(point, role, "10.0.2.4:50051", "hash", "info")
                          for role in ("server", "client")]
        self.assertEqual(server[server.index("--dpdk"):server.index("--bind")],
                         ["--dpdk", "--mana-handoff", "10.0.1.4", "10.0.2.5"])
        self.assertNotIn("--mana-handoff", client)
        self.assertNotIn("--mana-rearm-fix", server + client)

        launch = ssh_runner.ansible_launcher("inventory", "10.0.2.4", None, "info")
        with patch.object(subprocess, "run") as playbook, patch.object(ssh_runner, "check_shutdown"):
            playbook.return_value.returncode = 0
            launch(point, self.root)
        extra = json.loads(playbook.call_args.args[0][-1])
        # Handoff precedes the supervisor timer; drain, udev, link and route
        # recovery can all run after it expires on a controller disconnect.
        cleanup = 15 + 7 + 2 * 5 + 12 + 3
        self.assertGreater(extra["bench_server_timeout"], extra["bench_ready_timeout"] + int(server[1]) + cleanup)
        self.assertGreater(playbook.call_args.kwargs["timeout"], extra["bench_server_timeout"])

    def test_mana_signals_during_restoration_do_not_interrupt_cleanup_or_report_success(self):
        supervisor = self.root / "bin/ssh_endpoint.py"
        supervisor.write_text(ssh_runner.SUPERVISOR)
        supervisor.with_name("dpdk_probe.py").write_text("""
from contextlib import contextmanager
from pathlib import Path
import signal

@contextmanager
def mana_handoff(*args):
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

    def test_ansible_debug_run_requires_shutdown_and_always_preserves_failure_logs(self):
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "rsocket"]))
        self.measure = ssh_runner.ansible_launcher("inventory", "192.0.2.1", None, "debug")
        with patch.object(subprocess, "run") as playbook:
            def result(cmd, **kwargs):
                extra = json.loads(cmd[-1])
                out = Path(extra["bench_out"])
                (out / "server.log").write_text(marker)
                (out / "client.log").write_text("debug")
                collect.save(out / "bench-client.json", dict(
                    self.point, payload_bytes=64, duration_secs=3, total_requests=30, throughput_rps=10,
                    errors=0, latency_us=dict(p50=1, p99=2), cpu_us_per_op=10, peak_rss_kb=1024))
                return subprocess.CompletedProcess(cmd, 0)

            playbook.side_effect = result
            marker = ""
            with self.assertRaisesRegex(RuntimeError, "missing graceful server shutdown"):
                self.run_point()
            self.assertFalse(list((self.root / "results").iterdir()))
            self.assertEqual(next(self.root.glob("failures/*/client.log")).read_text(), "debug")
            marker = "shutdown signal received; draining connections"
            self.run_point()
            self.assertFalse((self.root / "logs").exists())
            self.assertTrue((self.root / "results/00000-1.json").is_file())

    def test_ansible_forwards_provider_devices_and_client_only_rate(self):
        _, (point,) = grid.plan(cli.parser().parse_args(["run", "--flavor", "fabric", "--rate", "100"]))
        point.update(server_device="server0", client_device="client1")
        launch = ssh_runner.ansible_launcher("inventory", "192.0.2.2", "hash", "info,bench=debug",
                                             rdma_ip="192.0.2.1")
        with patch.object(subprocess, "run") as run:
            run.return_value.returncode = 2
            with self.assertRaisesRegex(RuntimeError, "Ansible benchmark failed"):
                launch(point, self.root)
        extra = json.loads(run.call_args.args[0][-1])
        for role, device in (("server", "server0"), ("client", "client1")):
            args = extra[f"bench_{role}"]
            self.assertIn("192.0.2.1:50051", args)
            self.assertEqual(args[args.index("--device") + 1], device)
            self.assertEqual(args[args.index("--rust-log") + 1], "info,bench=debug")
            self.assertEqual(args[args.index("--mana-rearm-fix") + 1], "hash")
        self.assertNotIn("--target-rps", extra["bench_server"])
        self.assertEqual(extra["bench_client"][-2:], ["--target-rps", "100"])

    def libfabric_endpoints(self):
        self.cfg, (self.point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "fabric"]))
        self.point.update(server_device="server0", client_device="client1")
        self.executable("server", """
            echo "$@" >server.args
            trap 'exit 9' TERM
            echo 'libfabric server listening on 192.0.2.1:50051 (stream-echo/read-ring)'
            while [ ! -e client.args ]; do sleep 0.01; done
            sleep 0.1
            exit "$server_rc"
        """, "libfabric")
        self.executable("client", """
            echo "$@" >client.args
            echo "$FI_MR_CACHE_MONITOR" >monitor
            echo '{"mode":"stream-echo","backend":"libfabric","transport":"read-ring",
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
            self.assertIn("--threading shared", args)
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
        selected = self.launcher(hashlib.sha256(b"backport").hexdigest())
        with patch.dict(os.environ, RDMAV_DRIVERS="", server_rc="0", client_rc="0"):
            for measure, expected in ((self.measure, ""), (selected, str(driver))):
                (self.root / "client.args").unlink(missing_ok=True)
                measure(self.point, self.root)
                for role in ("server", "client"):
                    self.assertEqual((self.root / f"{role}.driver").read_text().strip(), expected)
            _, (tcp,) = grid.plan(cli.parser().parse_args(
                ["collect", "--profile", "smoke", "--flavor", "tcp"]))
            selected(tcp, self.root)
            for role in ("server", "client"):
                self.assertEqual((self.root / f"{role}.driver").read_text().strip(), "")

    def test_changed_mana_provider_fails_before_server_launch(self):
        self.libfabric_endpoints()
        (self.root / "bin/libmana-2e9811b6-rdmav59.so").write_bytes(b"changed")
        self.measure = self.launcher(hashlib.sha256(b"original").hexdigest())
        with self.assertRaisesRegex(RuntimeError, "before listening"):
            self.run_point()
        self.assertFalse((self.root / "server.args").exists())
        self.assertIn("provider changed", next(self.root.glob("failures/*/server.log")).read_text())

    def test_failed_libfabric_client_cancels_waiting_server(self):
        self.libfabric_endpoints()
        self.executable("server", """
            echo 'libfabric server listening on 192.0.2.1:50051 (stream-echo/read-ring)'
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
