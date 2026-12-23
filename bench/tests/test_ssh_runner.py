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

    def test_data_address_takes_precedence_over_management_address(self):
        hosts = json.loads(self.inventory)
        hosts["_meta"]["hostvars"]["vm1"].update(data_ip="192.0.2.1", rdma_ip="192.0.2.2")
        self.inventory = json.dumps(hosts)
        self.measure = self.launcher()
        self.run_point()
        self.assertIn("--connect 192.0.2.1:50051", (self.root / "client.args").read_text())

    def test_valid_json_cannot_mask_either_endpoint_failing(self):
        for server, client in ((1, 0), (0, 2)):
            with self.assertRaisesRegex(RuntimeError, f"server exit {server}, client exit {client}"):
                self.run_point(server, client)
        self.assertFalse(list((self.root / "results").iterdir()))
        self.assertEqual(len(list(self.root.glob("failures/*/server.log"))), 2)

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
        launch = ssh_runner.ansible_launcher("inventory", "192.0.2.1", "hash", "info,bench=debug")
        with patch.object(subprocess, "run") as run:
            run.return_value.returncode = 2
            with self.assertRaisesRegex(RuntimeError, "Ansible benchmark failed"):
                launch(point, self.root)
        extra = json.loads(run.call_args.args[0][-1])
        for role, device in (("server", "server0"), ("client", "client1")):
            args = extra[f"bench_{role}"]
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
