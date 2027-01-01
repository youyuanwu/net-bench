import contextlib
import csv
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cli
import collect
import grid
import peak
import local
import preflight
import rdma_probe
import report
from archive import reader, writer
from backends import adapter, msquic
from experiment.execute import run_trials
from experiment.schedule import repeated
from model import Nic

ECHO_FLAVORS = [name for name in grid.FLAVORS if not name.startswith("h3-")]


def plan(*args):
    return grid.plan(cli.parser().parse_args(["sweep", *args]))


class FlavorTests(unittest.TestCase):
    def test_single_run_preserves_flat_archive_and_zero_warmup(self):
        settings, (point,) = grid.plan(cli.parser().parse_args(
            ["run", "--warmup", "0", "--rate", "100"]))
        self.assertEqual(settings.archive(), dict(
            profile="single", runner="ssh", threads=1, payload=[64], connections=[1],
            in_flight=[64], warmup=0, duration=3, repeats=1, rates=[100], rust_log="info", save_logs=False))
        self.assertEqual(point.archive(), dict(
            flavor="rdma-read", workload="echo", backend="rdma", transport="read-ring", threading="shared",
            mode="stream-echo", threads=1, payload=64, connections=1, in_flight=64,
            warmup=0, duration=3, target_rps=100, completion_mode="shared-fd", api_version="v3",
            ring_max_msg=4096, ring_queue_depth=43, ring_capacity=131072, ring_protocol="tag-8",
            ring_recv_window=128, ring_refresh_low=32, ring_send_depth=44, ring_recv_depth=130,
            ring_send_cq_entries=44, ring_recv_cq_entries=130))

    def test_collect_matches_named_echo_cases_across_flavors(self):
        regular = ("tcp", "rdma-read", "fabric-read", "rsocket", "dpdk-adaptive", "xdp-adaptive")
        busy = ("rdma-read-busy", "fabric-read-busy", "rsocket-busy", "dpdk", "xdp")
        latency = {"latency": regular, "latency-busy": busy}
        for options, timing in (([], (2, 5, 3)), (["--profile", "smoke"], (1, 3, 1))):
            settings, points = grid.plan(cli.parser().parse_args(["collect", *options]))
            self.assertEqual(settings.archive()["cases"], list(latency))
            self.assertEqual((settings.warmup, settings.duration, settings.repeats), timing)
            self.assertEqual([(p.load.case, p.flavor.name, p.load.payload, p.load.connections, p.load.in_flight)
                              for p in points],
                             [(case, flavor, 64, 1, 1) for case, group in latency.items() for flavor in group])
            self.assertTrue(all(p.load.workload == "echo" and p.load.target_rps is None for p in points))

    def test_local_defaults_omit_remote_only_flavors(self):
        regular = ["tcp", "rdma-read", "fabric-read", "rsocket"]
        _, points = grid.plan(cli.parser().parse_args(["collect", "--local", "--profile", "smoke"]))
        self.assertEqual([p.flavor.name for p in points],
                         regular + ["rdma-read-busy", "fabric-read-busy", "rsocket-busy"])
        _, points = plan("--local", "--profile", "smoke")
        self.assertEqual([p.flavor.name for p in points], regular)

    def test_latency_routes_explicit_flavors_once_and_preserves_selection_order(self):
        _, points = grid.plan(cli.parser().parse_args(
            ["collect", "--case", "latency-busy,latency", "--flavor",
             "rdma-send-fd,xdp,fabric-send-busy,tcp,rdma-send-busy,dpdk", "--xdp-cores", "1"]))
        self.assertEqual([(p.load.case, p.flavor.name) for p in points],
                         [("latency-busy", "xdp"), ("latency-busy", "fabric-send-busy"),
                          ("latency-busy", "rdma-send-busy"), ("latency-busy", "dpdk"),
                          ("latency", "rdma-send-fd"), ("latency", "tcp")])
        self.assertEqual(points[0].xdp_cores, (1,))
        settings, (point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "dpdk"]))
        self.assertEqual(settings.cases, ("latency-busy",))
        self.assertEqual(point.archive()["case"], "latency-busy")

    def test_latency_mismatches_fail_before_host_access(self):
        with patch.object(collect, "prepare") as prepare:
            for case, flavors in (("latency", "tcp,xdp"), ("latency", "rdma-read-busy"),
                                  ("latency", "rsocket-busy"), ("latency-busy", "rdma-send-fd"),
                                  ("latency-busy", "rsocket"), ("latency-busy", "dpdk-adaptive"),
                                  ("latency-busy", "xdp-interrupt"), ("latency-busy", "xdp-adaptive")):
                with self.subTest(case=case, flavors=flavors), self.assertRaisesRegex(ValueError, "requires --case"):
                    cli.main(["collect", "--case", case, "--flavor", flavors, "--preflight"])
            with self.assertRaisesRegex(ValueError, "requires an XDP flavor"):
                cli.main(["collect", "--case", "latency", "--flavor", "tcp", "--xdp-cores", "0", "--preflight"])
            prepare.assert_not_called()

    def test_collect_selection_overrides_smoke_case_but_not_timing(self):
        settings, points = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--case", "efficiency,efficiency",
             "--rate", "10000", "--flavor", ",".join(ECHO_FLAVORS)]))
        self.assertEqual([(p.archive()["case"], p.flavor.name) for p in points],
                         [("efficiency", flavor) for flavor in ECHO_FLAVORS])
        self.assertEqual((settings.warmup, settings.duration, settings.repeats), (1, 3, 1))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            cli.main(["collect", "--profile", "smoke", "--flavor", "tcp", "--dry-run"])
        self.assertIn("case=latency payload=64 connections=1 in_flight=1", output.getvalue())
        self.assertEqual(output.getvalue().count("case="), 1)

    def test_case_and_grid_options_cannot_mix(self):
        with patch.object(collect, "prepare") as prepare, contextlib.redirect_stderr(io.StringIO()):
            for command, option, value in (("collect", "--payload", "64"), ("collect", "--rate", "1000,2000"),
                                           ("collect", "--workload", "grpc"), ("collect", "--case", "unknown"),
                                           ("sweep", "--case", "latency"), ("run", "--case", "latency")):
                with self.subTest(command=command, option=option), self.assertRaises(SystemExit):
                    cli.main([command, "--preflight", option, value])
            prepare.assert_not_called()

    def test_sweep_profiles_compare_only_primary_flavors_at_matching_loads(self):
        for profile, count in (("smoke", 6), ("standard", 72)):
            settings, points = plan("--profile", profile, "--threads", "4")
            self.assertEqual(len(points), count)
            self.assertEqual({p.load.threads for p in points}, {4})
            loads = {}
            for p in points:
                load = (p.load.payload, p.load.connections, p.load.in_flight)
                loads.setdefault(load, []).append(p.flavor.name)
            for flavors in loads.values():
                self.assertEqual(flavors, ["tcp", "rdma-read", "fabric-read", "rsocket", "dpdk", "xdp"])
            if profile == "standard":
                self.assertEqual(settings.repeats * len(points), 216)

    def test_experiments_are_opt_in_and_deduplicated(self):
        _, points = plan("--profile", "smoke", "--flavor", "fabric-read,rdma-read-fd,fabric-read",
                         "--connections", "4,4")
        shared, dedicated = points
        self.assertEqual(shared.flavor.threading, "shared")
        self.assertEqual(dedicated.flavor.completion, "fd")

    def test_stream_matrix_maps_to_explicit_completion_and_fixed_ring_sizes(self):
        for backend, modes in (("rdma", {"": "shared-fd", "-fd": "fd", "-busy": "busy-poll"}),
                               ("fabric", {"": "fd", "-busy": "busy-poll"})):
            for suffix, transport, ring in (("-read", "read-ring", (4096, 43)), ("-send", "send-recv", None)):
                for mode, completion in modes.items():
                    name = backend + suffix + mode
                    with self.subTest(flavor=name):
                        _, (point,) = plan("--profile", "smoke", "--flavor", name, "--threads", "2",
                                           "--payload", "8192", "--in-flight", "32")
                        args = adapter(point).endpoint(point, "server", "127.0.0.1:0", local_device="rxe0").arguments
                        flags = dict(zip(args[::2], args[1::2], strict=True))
                        self.assertEqual(flags["--transport"], transport)
                        self.assertEqual(flags["--completion-mode"], completion)
                        self.assertNotIn("--threading", flags)
                        self.assertEqual(flags.get("--ring-capacity"), "131072" if backend == "rdma" and ring else None)
                        window = "128" if backend == "rdma" else "256"
                        self.assertEqual(flags.get("--ring-recv-window"), window if suffix == "-read" else None)
                        self.assertEqual((flags.get("--ring-max-msg"), flags.get("--ring-queue-depth")),
                                         tuple(map(str, ring)) if ring else (None, None))

    def test_retired_options_fail_before_host_access(self):
        options = [("--flavor", name) for name in ("fabric-local", "dpdk-both",
                                                     "xdp-both", "dpdk-interrupt", "fabric-credit", "fabric-credit-busy",
                                                     "rdma-credit", "rdma-credit-fd", "rdma-credit-busy",
                                                     "rdma", "rdma-fd", "rdma-busy", "fabric", "fabric-busy")]
        options += [("--case", name) for name in ("pipeline", "concurrency", "scaling", "bandwidth")]
        options += [("--comparison", "fd-compare"), ("--sampling", "two-stage"),
                    ("--native-ring-sizing", "adaptive"), ("--profile", "full"), ("--mana-rearm-fix",)]
        with contextlib.redirect_stderr(io.StringIO()), patch.object(collect, "execute") as execute:
            for flags in options:
                with self.subTest(flags=flags), self.assertRaises(SystemExit):
                    cli.main(["collect", *flags])
            execute.assert_not_called()

    def test_adaptive_result_must_match_the_planned_idle_threshold(self):
        _, (point,) = plan("--profile", "smoke", "--flavor", "dpdk-adaptive")
        data = dict(point.archive(), result_version=1, payload_bytes=64, duration_secs=3, errors=0,
                    total_requests=300, throughput_rps=100, cpu_us_per_op=10, peak_rss_kb=1024,
                    latency_us=dict(p50=1, p99=2))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            for threshold in (None, 64):
                collect.save(path, dict(data, idle_poll_threshold=threshold))
                with self.assertRaisesRegex(ValueError, "idle_poll_threshold"):
                    report.read_sample(path, point.archive(), archived=False)

    def test_rsocket_echo_modes_without_v3_ring_settings(self):
        for name, completion, threading in (("rsocket", "blocking", "blocking"),
                                            ("rsocket-busy", "busy-poll", "shared")):
            _, (point,) = plan("--profile", "smoke", "--flavor", name)
            self.assertNotIn("api_version", point.archive())
            self.assertEqual(point.archive()["threading"], threading)
            for role in ("client", "server"):
                spec = adapter(point).endpoint(point, role, "192.0.2.1:50051")
                self.assertEqual(spec.binary, f"rdma-bench-{role}")
                args = dict(zip(spec.arguments[::2], spec.arguments[1::2], strict=True))
                self.assertEqual(args["--mode"], "stream-echo")
                self.assertEqual(args["--transport"], "rsocket")
                self.assertEqual(args["--completion-mode"], completion)
                self.assertNotIn("--ring-queue-depth", args)
            with self.assertRaisesRegex(ValueError, "does not support"):
                plan("--workload", "http1", "--flavor", name)

    def test_busy_streams_use_native_echo(self):
        names = "rdma-send-busy,rdma-read-busy,rrsocket-busy"
        _, points = plan("--profile", "smoke", "--flavor", names)
        for point, transport in zip(points, ("send-recv", "read-ring", "rrsocket"), strict=True):
            spec = adapter(point).endpoint(point, "server", "127.0.0.1:0")
            args = spec.arguments
            self.assertEqual(spec.binary, "rdma-bench-server")
            self.assertEqual(args[args.index("--mode") + 1], "stream-echo")
            self.assertEqual(args[args.index("--transport") + 1], transport)
            self.assertEqual(args[args.index("--completion-mode") + 1], "busy-poll")
            self.assertEqual(point.archive()["api_version"], "v3")
            with self.assertRaisesRegex(ValueError, "does not support"):
                plan("--workload", "http1", "--flavor", point.flavor.name)

    def test_echo_diagnostics_are_client_only_and_preserve_nic_option_pairs(self):
        _, points = plan("--profile", "smoke", "--flavor", ",".join(ECHO_FLAVORS),
                         "--echo-diagnostics", "--rate", "1000")
        for point in points:
            backend = adapter(point)
            if backend.privileged:
                server = Nic("10.0.2.4", "10.0.2.5", "10.0.1.4", "10.0.2.1", "7870:00:00.0",
                             "00:0d:3a:01:02:03", "mana", cores=(0,), vf="ens1d1")
                point = replace(point, server=server, client=replace(server, ip=server.peer, peer=server.ip))
            self.assertEqual(point.archive()["diagnostics"], "echo")
            for role in ("server", "client"):
                with self.subTest(flavor=point.flavor.name, role=role):
                    args = backend.endpoint(point, role, "10.0.2.4:50051", local_device="rxe0").arguments
                    flags = dict(zip(args[::2], args[1::2], strict=True))
                    self.assertEqual(flags.get("--echo-diagnostics"), "true" if role == "client" else None)
        for command, workloads in [("sweep", "echo,http1"), ("run", "grpc"), ("peak", "grpc")]:
            with self.assertRaisesRegex(ValueError, "echo-only"):
                cli.main([command, "--workload", workloads, "--echo-diagnostics", "--dry-run"])

    def test_grpc_all_flavors_use_tls_on_both_endpoints(self):
        _, points = plan("--profile", "smoke", "--workload", "grpc", "--flavor", ",".join(grid.FLAVORS),
                         "--threads", "2", "--connections", "2", "--in-flight", "4", "--rate", "5000")
        self.assertEqual([p.flavor.name for p in points], list(grid.FLAVORS))
        for point in points:
            backend = adapter(point)
            if backend.privileged:
                server = Nic("10.0.2.4", "10.0.2.5", "10.0.1.4", "10.0.2.1", "7870:00:00.0",
                             "00:0d:3a:01:02:03", "mana", cores=(0,) if point.mode == "h3" else (0, 1),
                             vf="ens1d1", rss='{"rss-indirection-table":[0,1]}',
                             quinn_core=1 if point.mode == "h3" else None)
                point = replace(point, server=server, client=replace(server, ip=server.peer, peer=server.ip))
            for role in ("server", "client"):
                with self.subTest(flavor=point.flavor.name, role=role):
                    options = {} if backend.privileged else dict(cert_dir="/tmp/tls", local_device="rxe0")
                    spec = backend.endpoint(point, role, "10.0.2.4:50051", **options)
                    args = dict(zip(spec.arguments[::2], spec.arguments[1::2], strict=True))
                    cert_dir = "/usr/local/libexec/net-bench" if backend.privileged else "/tmp/tls"
                    self.assertEqual(args["--cert"], f"{cert_dir}/cert.pem")
                    self.assertEqual(args.get("--key"), f"{cert_dir}/key.pem" if role == "server" else None)
                    self.assertEqual(args.get("--target-rps"), "5000" if role == "client" else None)
                    expected = "rh2" if backend.uses_rdma else "tcp"
                    if point.flavor.name == "h3-quinn-dpdk":
                        self.assertEqual(args["--quinn-core"], "1")
                        self.assertNotIn("--mode", args)
                    else:
                        self.assertEqual(args["--mode"], "h3" if point.flavor.backend == "h3" else expected)
                    if role == "client":
                        self.assertEqual((args["--connections"], args["--in-flight"]), ("2", "4"))
                    if point.flavor.completion == "adaptive":
                        self.assertEqual(args["--idle-poll-threshold"], "8")

    def test_h3_only_accepts_grpc_and_does_not_need_rdma(self):
        with patch.object(collect, "prepare") as prepare:
            for cmd in (["run"], ["collect"], ["sweep", "--workload", "http1"], ["peak"]):
                with self.assertRaisesRegex(ValueError, "h3-quinn does not support"):
                    cli.main([*cmd, "--flavor", "h3-quinn", "--preflight"])
            prepare.assert_not_called()
        names = "h3-quinn,h3-msquic,h3-s2n,h3-quiche"
        args = cli.parser().parse_args(["peak", "--workload", "grpc", "--local", "--flavor", names,
                                        "--connections", "2", "--in-flight", "4", "--threads", "1"])
        settings, points = peak.plan(args)
        with patch.object(local, "discover", return_value=dict(server_cpus=[2], client_cpus=[6])) as discover, \
                patch.object(msquic, "cpu_quota", return_value=None):
            _, points, excluded = collect.prepare(args, settings, points)
        self.assertFalse(excluded)
        discover.assert_called_once_with(None, 1, False, ["h3"])
        self.assertEqual([p.archive()["transport"] for p in points], ["quinn", "msquic", "s2n", "quiche"])
        self.assertEqual(points[1].msquic_cpu.masks("client"), ("6", "6"))
        self.assertTrue(all(p.msquic_cpu is None for p in points if p.flavor.transport != "msquic"))

    def test_msquic_automatic_budget_uses_smaller_host_and_records_both_masks(self):
        hosts = {"vm1": {"msquic_cpus": [0, 2, 4, 6, 8]}, "vm2": {"msquic_cpus": [3, 5, 7, 9]}}
        argv = ["sweep", "--profile", "smoke", "--workload", "grpc", "--flavor", "h3-msquic",
                "--cpu-budget", "auto", "--connections", "1,4"]
        with patch.object(collect.ssh_runner, "discover", return_value=hosts), \
                patch.object(collect, "revision", return_value="test"), tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            args = cli.parser().parse_args([*argv, "--output", tmp])
            msquic.configure(args)
            directory, saved, _, (one, four) = collect.start(args, *grid.plan(args))
            self.assertEqual(reader.read_plan(directory), saved)
            self.assertEqual(saved["settings"]["threads"], 4)
            self.assertEqual(one.msquic_cpu.masks("server"), ("2,4,6", "8"))
            self.assertEqual(four.archive()["client_quic_cpus"], "7,9")
            for role, app, quic in (("client", "3,5", "7,9"), ("server", "2,4", "6,8")):
                spec = adapter(four).endpoint(four, role, "192.0.2.1:50051")
                flags = dict(zip(spec.arguments[::2], spec.arguments[1::2], strict=True))
                self.assertEqual((flags["--app-cpus"], flags["--quic-cpus"]), (app, quic))

    def test_msquic_shared_dedicated_and_custom_cpu_budgets(self):
        argv = ["run", "--local", "--workload", "grpc", "--flavor", "h3-msquic", "--connections", "4"]
        for options, split in [
            (["--cpu-budget", "3"], ("dedicated", 2, 1)),
            (["--threads", "2", "--cpu-policy", "shared"], ("shared", 2, 2)),
            (["--cpu-budget", "4", "--app-workers", "1", "--quic-workers", "3"], ("dedicated", 1, 3)),
        ]:
            with self.subTest(options=options), contextlib.redirect_stdout(io.StringIO()) as preview:
                cli.main([*argv, *options, "--dry-run"])
                policy, app, native = split
                self.assertIn(f"cpu_policy={policy} app_workers={app} quic_workers={native}", preview.getvalue())
        with patch.object(collect, "prepare") as prepare:
            for options in (["--threads", "1", "--cpu-policy", "dedicated"], ["--app-workers", "1"],
                            ["--cpu-budget", "2", "--app-workers", "2", "--quic-workers", "1"],
                            ["--flavor", "h3-quinn", "--cpu-policy", "dedicated"]):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    cli.main([*argv, *options, "--preflight"])
            prepare.assert_not_called()

    def test_msquic_alone_auto_detects_without_expanding_a_mixed_run(self):
        argv = ["sweep", "--profile", "smoke", "--workload", "grpc", "--flavor"]
        with contextlib.redirect_stdout(io.StringIO()) as preview:
            cli.main([*argv, "h3-msquic", "--dry-run"])
        self.assertIn("threads=auto cpu_policy=auto", preview.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as preview:
            cli.main([*argv, "tcp,h3-msquic", "--dry-run"])
        self.assertIn("threads=1 cpu_policy=shared", preview.getvalue())

    def test_msquic_auto_local_budget_splits_quota_and_excludes_smt_siblings(self):
        with patch("os.sched_getaffinity", return_value=set(range(12))), \
                patch.object(Path, "read_text", side_effect=[str(i // 2) for i in range(12)]), \
                patch.object(local, "cpu_quota", return_value=5):
            env = local.environment(None, None, False)
        self.assertEqual(env["server_cpus"], [4, 8])
        self.assertEqual(env["client_cpus"], [6, 10])

    def test_default_tls_comparisons_and_http_depth(self):
        _, points = plan("--workload", "grpc,http1", "--connections", "1", "--payload", "64")
        self.assertEqual([(p.flavor.name, p.load.in_flight) for p in points if p.load.workload == "grpc"],
                         [(flavor, depth) for depth in (1, 4) for flavor in grid.PRIMARY])
        self.assertEqual([(p.mode, p.load.in_flight) for p in points if p.load.workload == "http1"],
                         [("tcp1", 1), ("rh1", 1)])
        _, local_points = plan("--local", "--workload", "grpc", "--profile", "smoke")
        self.assertEqual([p.flavor.name for p in local_points], list(grid.REGULAR))

    def test_reject_incompatible_combinations_before_host_access(self):
        with patch.object(collect, "execute") as execute:
            for options in (["--workload", "http1", "--flavor", "fabric-read"],
                            ["--workload", "http1", "--flavor", "dpdk"],
                            ["--flavor", "dpdk", "--threads", "3"],
                            ["--flavor", "dpdk", "--local"],
                            ["--flavor", "xdp", "--local"],
                            ["--flavor", "xdp", "--threads", "2", "--xdp-cores", "1"],
                            ["--flavor", "xdp", "--threads", "2", "--xdp-cores", "0,0"],
                            ["--flavor", "tcp", "--xdp-cores", "0"],
                            ["--flavor", "xdp", "--workload", "http1"],
                            ["--workload", "http1", "--flavor", "rdma-read-busy"],
                            ["--workload", "http1", "--in-flight", "4"]):
                with self.assertRaises(ValueError):
                    cli.main(["sweep", *options])
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["collect", "--dry-run"])
            execute.assert_not_called()

    def test_tcp_only_uses_no_rdma_discovery(self):
        with patch.object(local, "query") as query, patch("os.sched_getaffinity", return_value={1, 2}), \
                patch.object(Path, "read_text", side_effect=["1", "2"]):
            env = local.environment(None, 1, False)
            self.assertEqual(env["ip"], "127.0.0.1")
            query.assert_not_called()


class SingleRunTests(unittest.TestCase):
    def test_single_load_uses_smoke_defaults_and_same_runner_as_collect(self):
        with patch.object(collect, "execute") as execute:
            for options, runner in (([], "ssh"), (["--runner", "ssh"], "ssh"), (["--local"], "local")):
                cli.main(["run", *options, "--rate", "1000", "--rust-log", "debug", "--save-logs"])
                _, settings, (point,) = execute.call_args.args
                self.assertEqual(settings.runner, runner)
                self.assertEqual(settings.rust_log, "debug")
                self.assertTrue(settings.save_logs)
                self.assertEqual(settings.repeats, 1)
                self.assertEqual([point], plan("--profile", "smoke", "--flavor", "rdma-read", "--rate", "1000")[1])
            cli.main(["collect"])
            self.assertEqual(execute.call_args.args[1].runner, "ssh")

    def test_retired_ansible_runner_is_not_silently_redirected(self):
        with patch.object(collect, "execute") as execute, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["run", "--runner", "ansible"])
            execute.assert_not_called()

    def test_single_load_rejects_sweeps_before_preflight(self):
        with patch.object(collect, "prepare") as prepare:
            for key, values in (("flavor", "tcp,rdma-read"), ("workload", "echo,http1"),
                                ("connections", "1,4"), ("rate", "100,200")):
                with self.assertRaisesRegex(ValueError, "use sweep"):
                    cli.main(["run", "--preflight", "--" + key, values])
            prepare.assert_not_called()


class OfferedRateTests(unittest.TestCase):
    def test_efficiency_matches_fixed_depth_sweep_across_flavors(self):
        flavors = ",".join(ECHO_FLAVORS)
        settings, points = grid.plan(cli.parser().parse_args(
            ["collect", "--case", "efficiency", "--flavor", flavors, "--rate", "100000"]))
        _, sweep = plan("--flavor", flavors, "--payload", "64", "--connections", "16",
                        "--in-flight", "4", "--rate", "100000")
        self.assertEqual(settings.archive()["rates"], [100000])
        self.assertEqual(settings.repeats, 3)
        self.assertEqual([p.archive() for p in points], [dict(p.archive(), case="efficiency") for p in sweep])

    def test_efficiency_requires_one_feasible_rate_and_no_unpaced_cases(self):
        with patch.object(collect, "prepare") as prepare:
            for options, message in ((["--case", "efficiency"], "exactly one"),
                                     (["--case", "efficiency", "--rate", "10", "--rate", "20"], "exactly one"),
                                     (["--case", "latency,efficiency", "--rate", "1000"], "separately"),
                                     (["--rate", "1000"], "requires --case efficiency"),
                                     (["--case", "efficiency", "--rate", "1"], "schedules no requests"),
                                     (["--case", "efficiency", "--rate", str(2**53 + 1)], "exact integer")):
                with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                    cli.main(["collect", "--preflight", *options])
            prepare.assert_not_called()

    def test_schedule_must_have_an_issue_time_in_the_half_open_measurement_window(self):
        with patch.object(collect, "prepare") as prepare:
            for rates in ("1", "16,4"):
                with self.assertRaisesRegex(ValueError, "schedules no requests"):
                    cli.main(["sweep", "--preflight", "--profile", "smoke", "--flavor", "rdma-read",
                              "--connections", "1,16", "--rate", rates])
            prepare.assert_not_called()
        for warmup, rate in (("0", "1"), ("1", "5"), ("4", "4")):
            _, points = plan("--profile", "smoke", "--flavor", "tcp", "--workload", "echo,http1",
                             "--connections", "16", "--rate", rate, "--warmup", warmup)
            self.assertEqual(len(points), 2)

    def test_rates_are_aggregate_and_client_only(self):
        _, points = plan("--profile", "smoke", "--workload", "echo,http1", "--flavor", "tcp,rdma-read",
                         "--connections", "4", "--rate", "500,1000,500")
        self.assertEqual(len(points), 8)
        self.assertEqual([(p.load.workload, p.load.in_flight, p.load.target_rps) for p in points[::2]],
                         [("echo", 64, 500), ("echo", 64, 1000), ("http1", 1, 500), ("http1", 1, 1000)])
        for p in points:
            self.assertNotIn("--target-rps", adapter(p).endpoint(p, "server", "127.0.0.1:0").arguments)
            client = adapter(p).endpoint(p, "client", "127.0.0.1:50051")
            self.assertEqual(client.arguments[-2:], ("--target-rps", str(p.load.target_rps)))
        _, (fabric,) = plan("--profile", "smoke", "--flavor", "fabric-read", "--rate", "50", "--in-flight", "4")
        self.assertEqual(fabric.load.in_flight, 4)
        self.assertIn("target=50", report.exclusion(dict(point=fabric.archive(), role="client",
                                                        kind="capacity", reason="test")))

    def test_paced_grpc_depth_and_measurement_window(self):
        _, mixed = plan("--profile", "smoke", "--workload", "echo,grpc,http1", "--flavor", "tcp",
                        "--rate", "5000,10000")
        self.assertEqual([(p.load.workload, p.load.in_flight, p.load.target_rps) for p in mixed],
                         [(w, d, r) for w, d in (("echo", 64), ("grpc", 64), ("http1", 1))
                          for r in (5000, 10000)])
        with self.assertRaisesRegex(ValueError, "schedules no requests"):
            plan("--profile", "smoke", "--workload", "grpc", "--connections", "16", "--rate", "1")

    def test_target_and_open_loop_metrics_are_required_before_archiving(self):
        _, (point,) = plan("--profile", "smoke", "--flavor", "tcp", "--rate", "100")
        data = dict(point.archive(), result_version=1, payload_bytes=64, duration_secs=3, errors=0, total_requests=300,
                    throughput_rps=100, cpu_seconds=0.3, cpu_us_per_op=1000, peak_rss_kb=1024,
                    latency_us=dict(p50=1, p99=2, p999=3))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            for changes, key in [({"target_rps": 99}, "target_rps"), ({"cpu_seconds": -1}, "cpu_seconds"),
                                 ({"latency_us": dict(p50=1, p99=2)}, "p999")]:
                collect.save(path, {**data, **changes})
                with self.assertRaisesRegex(ValueError, key):
                    report.read_sample(path, point.archive(), archived=False)

    def test_matched_cost_uses_only_in_range_repeats_including_boundaries(self):
        for rate, status in [(0.949, "unsustained"), (0.95, "matched"),
                             (1.05, "matched"), (1.051, "above target")]:
            self.assertEqual(report.rate_status(rate, 1), status)

        settings, (point,) = plan("--profile", "smoke", "--flavor", "tcp", "--rate", "100", "--repeats", "3")
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings.archive(), points=[point.archive()], revisions={}))

            def render(rates):
                for n, rate in enumerate(rates, 1):
                    collect.save(root / "results" / f"00000-{n}.json", dict(
                        point.archive(), payload_bytes=64, duration_secs=3, errors=0, total_requests=rate * 3,
                        throughput_rps=rate, cpu_seconds=0.3 * n, cpu_us_per_op=n * 10, peak_rss_kb=1024,
                        latency_us=dict(p50=1, p99=2, p999=n + 2)))
                report.generate(root)
                with (root / "summary.csv").open() as f:
                    return next(csv.DictReader(f)), (root / "report.md").read_text()

            row, text = render([95, 105, 50])
            self.assertEqual(row["cpu_us_per_op"], "20")
            self.assertEqual(float(row["matched_cpu_us_per_op"]), 15)
            self.assertAlmostEqual(float(row["matched_cores"]), 0.15)
            self.assertIn("matched | 2/3 | 1.0 | 2.0 | 4.0 | 15.000 | 0.150", text)
            row, text = render([90, 94, 100])
            self.assertEqual(row["matched_cores"], "")
            self.assertIn("unsustained | 1/3", text)
            self.assertIn("| n/a | n/a |", text)
            settings = replace(settings, repeats=2)
            collect.save(root / "plan.json", dict(settings=settings.archive(), points=[point.archive()], revisions={}))
            row, text = render([90, 110])
            self.assertEqual(row["rate_status"], "mixed misses")
            self.assertIn("| n/a | n/a |", text)

    def test_loaded_latency_keeps_missed_rate_costs_separate(self):
        settings, points = plan("--profile", "smoke", "--flavor", "tcp", "--rate", "100,200")
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings.archive(), points=[p.archive() for p in points], revisions={}))
            for index, point in enumerate(points):
                collect.save(root / "results" / f"{index:05d}-1.json", dict(
                    point.archive(), payload_bytes=64, duration_secs=3, errors=0, total_requests=330,
                    throughput_rps=110, cpu_seconds=0.3, cpu_us_per_op=10, peak_rss_kb=1024,
                    latency_us=dict(p50=1, p99=2, p999=3)))
            report.generate(root)
            text = (root / "report.md").read_text()
            self.assertIn("100 | 110.00 | above target", text)
            self.assertIn("200 | 110.00 | unsustained", text)
            self.assertEqual(text.count("| 3.0 | 10.000 | 0.100 |"), 2)


class LegacyFdReportTests(unittest.TestCase):
    def test_legacy_deltas_compare_medians_not_individual_ratios(self):
        settings, points = plan("--profile", "smoke", "--flavor", "rdma-read-fd,rdma-read", "--repeats", "3")
        legacy = dict(settings.archive(), comparison="fd-compare")
        points = [replace(p, flavor=replace(p.flavor, name=name, transport="credit-ring"),
                          ring_queue_depth=32, ring_recv_window=0)
                  for p, name in zip(points, ("rdma-credit", "rdma-credit-shared-fd"))]
        calls = []

        def measure(point, work):
            rate, cost = [(100, 4), (50, 2), (110, 8), (120, 1), (150, 3), (300, 5)][len(calls)]
            calls.append(point.flavor.completion)
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=64, duration_secs=3, total_requests=rate * 3, throughput_rps=rate,
                errors=0, latency_us=dict(p50=1, p99=2), cpu_us_per_op=cost, peak_rss_kb=1024))

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=legacy, points=[p.archive() for p in points], revisions={}))
            collect.run(points, settings, root, measure)
            self.assertEqual(calls, ["fd"] * 3 + ["shared-fd"] * 3)
            collect.run(points, settings, root, self.fail)
            report.generate(root)
            self.assertIn("| +50.0% | -25.0% |", (root / "report.md").read_text())
            with (root / "summary.csv").open() as stream:
                fd, shared = csv.DictReader(stream)
            self.assertEqual(fd["throughput_vs_fd_pct"], "")
            self.assertEqual(float(shared["throughput_vs_fd_pct"]), 50)
            self.assertEqual(float(shared["cpu_us_per_op_vs_fd_pct"]), -25)
            collect.save(root / "plan.json", dict(settings=legacy, points=[points[0].archive()], revisions={}))
            with self.assertRaisesRegex(ValueError, "complete FD/SharedFd"):
                report.generate(root)

    def test_mismatched_queue_settings_and_zero_cost_baseline(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma-read-fd,rdma-read")
        points = [p.archive() for p in points]
        points[0]["flavor"], points[1]["flavor"] = "rdma", "rdma-shared-fd"
        rows = [dict(throughput_rps=100, cpu_us_per_op=0), dict(throughput_rps=90, cpu_us_per_op=2)]
        report.fd_metrics(points, rows)
        self.assertIsNone(rows[1]["cpu_us_per_op_vs_fd_pct"])
        points[1]["ring_queue_depth"] -= 1
        with self.assertRaisesRegex(ValueError, "matching FD/SharedFd"):
            report.fd_metrics(points, rows)


class PreflightTests(unittest.TestCase):
    def test_multi_queue_xdp_checks_each_native_role_and_keeps_controls(self):
        args = cli.parser().parse_args(["sweep", "--profile", "smoke", "--flavor", "tcp,xdp",
                                        "--threads", "4", "--xdp-cores", "3,2,1,0", "--connections", "480,481"])
        settings, points = grid.plan(args)
        rss = {"ifname": "ens1d1", "rss-hash-key": list(range(40)), "rss-hash-function": "toeplitz",
               "rss-indirection-table": [0, 1, 2, 3] * 16,
               "rss-input-transformation": {"symmetric-xor": False, "symmetric-or-xor": False}}
        server = dict(vf="ens1d1", pci="7870:00:00.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", management_ip="10.0.1.4", peer="10.0.2.5", pmd="mana",
                      interface="eth1", queues=4, cpus=[0, 1, 2, 3], rss=rss)
        client = dict(server, ip=server["peer"], peer=server["ip"], queues=8,
                      rss={**rss, "rss-hash-key": list(range(1, 41)), "rss-indirection-table": list(range(8)) * 16})
        hosts = {"vm1": dict(cores=4, xdp=server), "vm2": dict(cores=4, xdp=client)}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts):
            _, eligible, excluded = collect.prepare(args, settings, points)
        self.assertEqual([p.flavor.name for p in eligible], ["tcp", "xdp", "tcp"])
        self.assertEqual([e.kind for e in excluded], ["capacity"])
        tcp, native, _ = eligible
        self.assertFalse(tcp.xdp_cores)
        self.assertEqual(native.xdp_cores, (3, 2, 1, 0))
        self.assertIsNone(points[1].client)
        self.assertEqual(native.client.vf, client["vf"])
        for role, device in (("server", server), ("client", client)):
            cmd = collect.ssh_runner.endpoint_args(native, role, "10.0.2.4:50051", "info")
            self.assertEqual(cmd[cmd.index("--queues") + 1], "4")
            self.assertEqual(cmd[cmd.index("--cores") + 1], "3,2,1,0")
            self.assertEqual(json.loads(cmd[cmd.index("--mana-rss") + 1]), device["rss"])
        with patch.dict(hosts["vm1"], cores=3):
            _, skipped = preflight.partition(eligible, hosts, False)
            self.assertEqual([s.kind for s in skipped], ["capacity"])
        for change in (dict(queues=2), dict(queues=4), dict(cpus=[0]),
                       dict(rss={**client["rss"], "rss-indirection-table": list(range(8)) * 3}),
                       dict(rss={**client["rss"], "rss-indirection-table": list(range(4))}),
                       dict(rss={**client["rss"], "rss-hash-function": "xor"}),
                       dict(rss={**client["rss"], "rss-hash-key": [0] * 39}),
                       dict(rss={**client["rss"], "rss-input-transformation": {"symmetric-xor": True}})):
            with self.subTest(change=change), patch.dict(client, change):
                allowed, (skip,) = preflight.partition(eligible, hosts, False)
                self.assertEqual(skip.role, "client")
                self.assertEqual([p.flavor.name for p in allowed], ["tcp", "tcp"])

    def test_xdp_roles_and_socket_budget_preserve_tcp_controls(self):
        args = cli.parser().parse_args(["sweep", "--profile", "smoke", "--flavor", "tcp,xdp",
                                        "--connections", "120,121"])
        settings, points = grid.plan(args)
        server = dict(vf="ens1d1", pci="7870:00:00.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", management_ip="10.0.1.4", peer="10.0.2.5", pmd="mana",
                      interface="eth1", queues=1, cpus=[0])
        client = dict(server, vf="ens2d1", ip=server["peer"], peer=server["ip"], management_ip="10.0.1.5")
        hosts = {"vm1": {"xdp": server}, "vm2": {"xdp": client}}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts) as discover:
            _, eligible, excluded = collect.prepare(args, settings, points)
        discover.assert_called_once_with(args.inventory, ["rdma", "xdp"], rdma=False)
        self.assertEqual([p.flavor.name for p in eligible], ["tcp", "xdp", "tcp"])
        self.assertEqual([s.kind for s in excluded], ["capacity"])
        self.assertEqual(eligible[1].client.vf, client["vf"])
        _, latency = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "xdp,xdp-adaptive,xdp-interrupt", "--xdp-cores", "0"]))
        (adaptive, interrupt, busy), skipped = preflight.partition(latency, hosts, False)
        self.assertFalse(skipped)
        self.assertEqual((adaptive.load.case, interrupt.load.case, busy.load.case),
                         ("latency", "latency", "latency-busy"))
        self.assertEqual(adaptive.archive()["poll_mode"], "adaptive")
        self.assertEqual(adaptive.archive()["idle_poll_threshold"], 8)
        self.assertEqual(interrupt.archive()["poll_mode"], "interrupt")
        self.assertEqual(busy.archive()["poll_mode"], "busy")
        for role in ("client", "server"):
            args = adapter(adaptive).endpoint(adaptive, role, "10.0.2.4:50051").arguments
            self.assertEqual(args[args.index("--poll-mode") + 1], "adaptive")
            self.assertEqual(args[args.index("--idle-poll-threshold") + 1], "8")
            args = adapter(interrupt).endpoint(interrupt, role, "10.0.2.4:50051").arguments
            self.assertEqual(args[args.index("--poll-mode") + 1], "interrupt")
            self.assertNotIn("--idle-poll-threshold", args)
            self.assertEqual(args[args.index("--cores") + 1], "0")
            self.assertNotIn("--poll-mode", adapter(busy).endpoint(busy, role, "10.0.2.4:50051").arguments)
        with patch.dict(client, pmd="mlx5"):
            allowed, (skip,) = preflight.partition(eligible, hosts, False)
            self.assertEqual(skip.role, "client")
            self.assertEqual([p.flavor.name for p in allowed], ["tcp", "tcp"])

    def test_dpdk_quinn_uses_one_queue_and_two_physical_cores_per_host(self):
        args = ["--workload", "grpc", "--flavor", "h3-quinn-dpdk", "--in-flight", "32"]
        _, (point,) = plan("--profile", "smoke", *args)
        server = dict(interface="eth1", pci="c001:00:02.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", cpus=[1, 4], queues=1, required_pages=512, free_pages=512,
                      management_ip="10.0.1.4", peer="10.0.2.5", pmd="mana", version="25.11.3")
        client = dict(server, cpus=[2, 7], ip=server["peer"], peer=server["ip"], management_ip="10.0.1.5")
        hosts = {"vm1": {"dpdk": server}, "vm2": {"dpdk": client}}
        (bound,), excluded = preflight.partition([point], hosts, False)
        self.assertFalse(excluded)
        record = bound.archive()
        self.assertEqual((record["mode"], record["transport"], record["threads"], record["poll_mode"]),
                         ("h3", "quinn", 2, "adaptive"))
        self.assertEqual(record["idle_poll_threshold"], 8)
        self.assertEqual((record["dpdk_quinn_core"], record["client_dpdk_quinn_core"]), (4, 7))
        for role, poll, app in (("server", "1", "4"), ("client", "2", "7")):
            spec = adapter(bound).endpoint(bound, role, "10.0.2.4:50051")
            self.assertEqual(spec.binary, f"dpdk-bench-{role}")
            self.assertEqual(spec.supervisor_args[:2], ("--dpdk", "--mana-handoff"))
            flags = dict(zip(spec.arguments[::2], spec.arguments[1::2], strict=True))
            self.assertEqual((flags["--cores"], flags["--quinn-core"], flags["--in-flight"]), (poll, app, "32"))
            self.assertEqual(flags["--idle-poll-threshold"], "8")
        with patch.dict(client, version="25.11.2"):
            eligible, (skip,) = preflight.partition([point], hosts, False)
            self.assertFalse(eligible)
            self.assertIn("adaptive RX interrupts", skip.reason)
        with patch.dict(client, cpus=[2]):
            eligible, (skip,) = preflight.partition([point], hosts, False)
            self.assertFalse(eligible)
            self.assertEqual(skip.role, "client")
        settings, points = peak.plan(cli.parser().parse_args(["peak", *args]))
        self.assertEqual(settings.thread_counts, (2,))
        self.assertTrue(all(p.load.threads == 2 for p in points))
        for invalid, message in ((["--threads", "1"], "requires --threads 2"),
                                 (["--threads", "4"], "requires --threads 2"),
                                 (["--local"], "dedicated data NICs"), (["--workload", "echo"], "does not support")):
            with self.assertRaisesRegex(ValueError, message):
                plan(*args, *invalid)

    def test_dpdk_only_probes_data_nics_and_excludes_insufficient_server_capacity(self):
        args = cli.parser().parse_args(["collect", "--profile", "smoke", "--threads", "2",
                                        "--flavor", "tcp,dpdk"])
        settings, points = grid.plan(args)
        device = dict(interface="eth1", pci="c001:00:02.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", cpus=[1, 4], queues=2, required_pages=512, free_pages=512,
                      management_ip="10.0.1.4", peer="10.0.2.5", pmd="mlx5")
        client = dict(device, pmd="mana", version="25.11.3", ip=device["peer"], peer=device["ip"])
        hosts = {"vm1": {"dpdk": device}, "vm2": {"dpdk": client}}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts) as discover:
            _, eligible, excluded = collect.prepare(args, settings, points)
            discover.assert_called_once_with(args.inventory, ["dpdk", "rdma"], rdma=False)
        self.assertFalse(excluded)
        tcp, dpdk = eligible
        self.assertEqual(dpdk.server.cores, (1, 4))
        for change in (dict(queues=1), dict(cpus=[1]), dict(free_pages=511)):
            with self.subTest(change=change), patch.dict(device, change):
                allowed, skips = preflight.partition(points, hosts, False)
                self.assertEqual(allowed, [tcp])
                self.assertEqual([s.role for s in skips], ["server"])

    def test_dpdk_checks_client_resources_without_excluding_tcp(self):
        args = cli.parser().parse_args(["collect", "--profile", "smoke", "--flavor", "tcp,dpdk"])
        settings, points = grid.plan(args)
        server = dict(interface="eth1", pci="0000:00:02.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", cpus=[1], queues=1, required_pages=512, free_pages=512,
                      management_ip="10.0.1.4", peer="10.0.2.5", pmd="mana")
        client = dict(server, ip=server["peer"], peer=server["ip"], mac="00:0d:3a:01:02:04",
                      management_ip="10.0.1.5", cpus=[3], free_pages=0)
        hosts = {"vm1": {"dpdk": server}, "vm2": {"dpdk": client}}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts) as discover:
            _, (control,), (excluded,) = collect.prepare(args, settings, points)
        discover.assert_called_once_with(args.inventory, ["dpdk", "rdma"], rdma=False)
        self.assertEqual(control.flavor.name, "tcp")
        self.assertIsNone(control.client)
        self.assertEqual(excluded.role, "client")
        self.assertIn("hugepages", excluded.reason)
        self.assertEqual(excluded.point.client.cores, (3,))

    def mana_pair(self, queues):
        server = dict(interface="eth1", pmd="mana", version="25.11.3", cpus=list(range(queues)), queues=queues,
                      required_pages=1024, free_pages=1024, pci="7870:00:00.0", mac="00:0d:3a:01:02:03",
                      ip="10.0.2.4", peer="10.0.2.5", management_ip="10.0.1.4", gateway="10.0.2.1")
        return server, dict(server, ip=server["peer"], peer=server["ip"], management_ip="10.0.1.5")

    def test_compaction_requires_dpdk_only_and_mana_at_both_ends(self):
        args = ["sweep", "--dpdk-compact", "--profile", "smoke", "--flavor"]
        with patch.object(collect, "prepare", side_effect=AssertionError("unexpected discovery")):
            with self.assertRaisesRegex(ValueError, "DPDK-only"):
                cli.main([*args, "dpdk,tcp"])
            with contextlib.redirect_stdout(io.StringIO()) as output:
                cli.main([*args, "dpdk,dpdk-adaptive", "--dry-run"])
            self.assertEqual(output.getvalue().count("dpdk_compact=4"), 2)
        server, client = self.mana_pair(2)
        hosts = {"vm1": {"dpdk": server}, "vm2": {"dpdk": client}}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts), \
                patch.dict(client, pmd="mlx5"), self.assertRaisesRegex(ValueError, "MANA device on the client"):
            cli.main([*args, "dpdk", "--preflight"])

    def test_adaptive_dpdk_selects_matching_latency_and_both_vf_endpoints(self):
        server, client = self.mana_pair(1)
        hosts = {"vm1": {"dpdk": server}, "vm2": {"dpdk": client}}
        _, points = grid.plan(cli.parser().parse_args(
            ["collect", "--profile", "smoke", "--flavor", "dpdk,dpdk-adaptive"]))
        (adaptive, busy), skipped = preflight.partition(points, hosts, False)
        self.assertFalse(skipped)
        self.assertEqual((adaptive.load.case, busy.load.case), ("latency", "latency-busy"))
        self.assertEqual(adaptive.archive()["poll_mode"], "adaptive")
        self.assertEqual(adaptive.archive()["idle_poll_threshold"], 8)
        self.assertNotIn("idle_poll_threshold", busy.archive())
        for role in ("client", "server"):
            spec = adapter(adaptive).endpoint(adaptive, role, "10.0.2.4:50051")
            self.assertIn("--mana-handoff", spec.supervisor_args)
            self.assertEqual(spec.arguments[spec.arguments.index("--idle-poll-threshold") + 1], "8")
            self.assertNotIn("--idle-poll-threshold", adapter(busy).endpoint(busy, role, "10.0.2.4:50051").arguments)
        with patch.dict(client, version="25.11.2"):
            allowed, (skip,) = preflight.partition(points, hosts, False)
            self.assertEqual(allowed, [busy])
            self.assertEqual(skip.role, "client")
            self.assertIn("adaptive RX interrupts", skip.reason)

    def test_mana_requires_qualified_multi_queue_client_and_keeps_tcp_controls(self):
        device, client = self.mana_pair(2)
        hosts = {"vm1": {"dpdk": device}, "vm2": {"dpdk": client}}
        _, points = plan("--profile", "smoke", "--flavor", "tcp,dpdk", "--threads", "2")
        allowed, excluded = preflight.partition(points, hosts, False)
        self.assertFalse(excluded)
        self.assertEqual([p.flavor.name for p in allowed], ["tcp", "dpdk"])
        for change in (dict(pmd="mlx5"), dict(version="25.11.2"), dict(queues=1)):
            with self.subTest(change=change), patch.dict(client, change):
                eligible, (skip,) = preflight.partition(points, hosts, False)
                self.assertEqual(eligible, points[:1])
                self.assertEqual(skip.role, "client")
        with patch.dict(device, version="25.11.2"):
            eligible, skipped = preflight.partition(points, hosts, False)
            self.assertEqual(eligible, points[:1])
            self.assertEqual([s.role for s in skipped], ["server"])

    def test_mana_queue_counts_follow_endpoint_capacity(self):
        server, client = self.mana_pair(8)
        hosts = {"vm1": {"dpdk": server}, "vm2": {"dpdk": client}}
        for threads in ("4", "8"):
            _, points = plan("--profile", "smoke", "--flavor", "dpdk", "--threads", threads)
            (resolved,), excluded = preflight.partition(points, hosts, False)
            self.assertFalse(excluded)
            self.assertEqual(resolved.nic("client").cores, tuple(range(int(threads))))
            with patch.dict(client, queues=2):
                eligible, (skip,) = preflight.partition(points, hosts, False)
                self.assertFalse(eligible)
                self.assertEqual(skip.role, "client")
                self.assertIn(f"queues: need {threads}, limit 2", skip.reason)
        with self.assertRaisesRegex(ValueError, "power of two"):
            plan("--profile", "smoke", "--flavor", "dpdk", "--threads", "3")

    def setUp(self):
        self.hosts = {}
        for name in ("vm1", "vm2"):
            caps = dict(max_qp=256, max_cq=1024, max_cqe=2048, max_qp_wr=2048,
                        max_mr=8192, max_mr_size=2**32, max_qp_init_rd_atom=16, max_qp_rd_atom=64, max_sge=2)
            self.hosts[name] = dict(limits=dict(device="nic", devices={"nic": caps}, memlock_bytes=-1))

    def test_bound_server_address_selects_active_network_device_not_first_adapter(self):
        address = "192.0.2.1"
        devices = [{"ifname": "rdma0", "state": "ACTIVE"},
                   {"ifname": "roce0", "netdev": "eth0", "state": "ACTIVE"}]
        limits = self.hosts["vm1"]["limits"]["devices"]["nic"]
        outputs = [json.dumps(devices), json.dumps([dict(type="local", dev="lo", dst=address)]),
                   json.dumps([dict(ifname="eth0", addr_info=[dict(local=address)])]),
                   "\n".join(f"{k}: {v}" for k, v in limits.items())]
        with patch.object(rdma_probe.subprocess, "check_output", side_effect=outputs) as query:
            result = rdma_probe.discover(address, False)
        self.assertEqual(result["device"], "roce0")
        self.assertEqual(result["devices"], {"roce0": limits})
        self.assertEqual(query.call_args.args[0][-1], "roce0")

    def test_mana_counters_require_ssh_verbs_and_resolved_mana_devices(self):
        with patch.object(collect, "prepare", side_effect=AssertionError("unexpected host access")):
            for options in (["--local", "--flavor", "rdma-send"], ["--flavor", "rdma-send,tcp"]):
                with self.assertRaisesRegex(ValueError, "RDMA-only"):
                    cli.main(["sweep", "--mana-counters", *options])
        _, (point,) = plan("--profile", "smoke", "--flavor", "rdma-send")
        selected = replace(point, mana_counters=True)
        for host in self.hosts.values():
            host["rdma"] = {"nic": {"driver": "mana"}}
        (bound,), _ = preflight.partition([selected], self.hosts, False)
        self.assertEqual((bound.server, bound.client), ("nic", "nic"))
        self.assertNotIn("mana_counters", point.archive())
        self.hosts["vm2"]["rdma"]["nic"]["driver"] = "mlx5"
        with self.assertRaisesRegex(ValueError, "MANA device on the client"):
            preflight.partition([selected], self.hosts, False)

    def test_shared_cq_boundaries_do_not_reject_dedicated_fd(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma-read-fd,rdma-read,rdma-read-busy",
                         "--connections", "7,8,15,16")
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertEqual([(e.point.flavor.name, e.point.load.connections) for e in excluded],
                         [("rdma-read-busy", 8), ("rdma-read-busy", 15),
                          ("rdma-read", 16), ("rdma-read-busy", 16)])
        self.assertEqual(len(allowed), 8)
        self.assertIn("need 1040, limit 1024", excluded[0].reason)
        self.assertIn("need 2080, limit 2048", excluded[2].reason)

    def test_native_read_ring_memory_boundary(self):
        _, rings = plan("--profile", "smoke", "--flavor", "rdma-read")
        client = self.hosts["vm2"]["limits"]
        client["memlock_bytes"] = 256 * 1024 + 12 + 8 + 129 + 32
        self.assertEqual(preflight.partition(rings, self.hosts, False)[0], rings)
        client["memlock_bytes"] -= 1
        allowed, (excluded,) = preflight.partition(rings, self.hosts, False)
        self.assertEqual(allowed, [])
        self.assertEqual(excluded.kind, "capacity")

    def test_rrsocket_reserves_control_receives_and_two_sges_but_no_reads(self):
        for host in self.hosts.values():
            host["limits"]["devices"]["nic"].update(max_qp_init_rd_atom=0, max_qp_rd_atom=0)
        _, points = plan("--profile", "smoke", "--flavor", "rrsocket,rrsocket-fd,rrsocket-busy",
                         "--connections", "2,3,5,6", "--in-flight", "256")
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertEqual(len(allowed), 8)
        self.assertEqual([(e.point.flavor.name, e.point.load.connections) for e in excluded],
                         [("rrsocket-busy", 3), ("rrsocket-busy", 5), ("rrsocket", 6), ("rrsocket-busy", 6)])
        self.assertIn("need 1164, limit 1024", excluded[0].reason)
        self.assertIn("need 2328, limit 2048", excluded[2].reason)
        caps = self.hosts["vm2"]["limits"]["devices"]["nic"]
        for resource, need in (("max_qp_wr", 388), ("max_sge", 2), ("max_mr", 10)):
            with patch.dict(caps, {resource: need - 1}):
                _, (skip,) = preflight.partition(points[:1], self.hosts, False)
                self.assertEqual(skip.role, "client")
                self.assertIn(f"{resource}: need {need}", skip.reason)

    def test_rrsocket_plan_matches_both_native_endpoints_and_registered_storage(self):
        for host in self.hosts.values():
            host.update(rdma={"nic": dict(driver="mana")},
                        mana=dict(file="libmana-2e9811b6-rdmav59.so", sha256="provider", rsocket_sha256="library"))
        _, points = plan("--profile", "smoke", "--flavor", "rrsocket,rrsocket-fd", "--workload", "http1")
        client = self.hosts["vm2"]["limits"]
        client["memlock_bytes"] = 2 * 131072 + 32 + 64 + 388
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertFalse(excluded)
        for point, mode in zip(allowed, ("shared-fd", "fd"), strict=True):
            record = point.archive()
            self.assertEqual(record["api_version"], "v3")
            self.assertNotIn("ring_max_msg", record)
            for role in ("client", "server"):
                spec = adapter(point).endpoint(point, role, "192.0.2.1:50051")
                self.assertEqual(spec.supervisor_args, ("--mana-provider", "provider"))
                args = dict(zip(spec.arguments[::2], spec.arguments[1::2], strict=True))
                self.assertEqual((args["--transport"], args["--mode"], args["--completion-mode"]),
                                 ("rrsocket", "rh1", mode))
                for key in ("ring_capacity", "rrsocket_send_depth", "rrsocket_recv_window"):
                    self.assertEqual(args["--" + key.replace("_", "-")], str(record[key]))
                self.assertNotIn("--ring-queue-depth", args)
        client["memlock_bytes"] -= 1
        self.assertIn("memlock bytes", preflight.partition(points, self.hosts, False)[1][0].reason)

    def test_libfabric_read_ring_counts_registered_notification_sample_and_write_slots(self):
        info = dict(tx=384, rx=384, threading="FI_THREAD_SAFE", max_msg_size=65536, cq_data_size=4,
                    order=["FI_ORDER_SAS", "FI_ORDER_WAW", "FI_ORDER_WAS", "FI_ORDER_SAW"],
                    caps=["FI_RMA", "FI_READ", "FI_WRITE", "FI_REMOTE_READ", "FI_REMOTE_WRITE"],
                    protocol="FI_PROTO_RDMA_CM_IB_RC", max_order_waw_size=65536, posted=True,
                    mr_mode=["FI_MR_VIRT_ADDR", "FI_MR_LOCAL"])
        for host in self.hosts.values():
            host["limits"]["devices"]["nic"].update(fabric=info, max_mr=850)
        _, points = plan("--profile", "smoke", "--flavor", "fabric-read-busy", "--connections", "1,170,171")
        points = [replace(p, server="nic", client="nic") for p in points]
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, points[:2])
        self.assertIn("max_mr: need 855, limit 850", excluded[0].reason)
        client = self.hosts["vm2"]["limits"]
        record = points[0].archive()
        self.assertEqual((record["ring_protocol"], record["ring_recv_window"], record["ring_refresh_low"],
                          record["ring_cq_entries"]), ("LFR2", 256, 64, 516))
        with patch.dict(client["devices"]["nic"], max_cqe=515):
            self.assertIn("max_cqe: need 516", preflight.partition(points[:1], self.hosts, False)[1][0].reason)
        client["memlock_bytes"] = 65536 + 12 + 257 + 8 + 4096
        self.assertEqual(preflight.partition(points[:1], self.hosts, False), (points[:1], []))
        client["memlock_bytes"] -= 1
        self.assertIn("memlock", preflight.partition(points[:1], self.hosts, False)[1][0].reason)
        info["mr_mode"].remove("FI_MR_LOCAL")
        self.assertEqual(preflight.partition(points[:1], self.hosts, False), (points[:1], []))

    def test_libfabric_send_recv_admits_asymmetric_queues_and_counts_every_slot(self):
        _, (point,) = plan("--profile", "smoke", "--flavor", "fabric-send-busy", "--payload", "64",
                          "--in-flight", "128", "--connections", "2")
        point = replace(point, server="nic", client="nic")
        record = point.archive()
        self.assertEqual((record["send_slots"], record["server_recv_slots"], record["client_recv_slots"],
                          record["slot_bytes"], record["server_cq_entries"], record["client_cq_entries"]),
                         (129, 258, 259, 64, 387, 388))
        for host, recv in zip(self.hosts.values(), (258, 259)):
            info = dict(tx=129, rx=recv, order=["FI_ORDER_SAS"], max_msg_size=65536, threading="FI_THREAD_SAFE",
                        mr_mode=["FI_MR_LOCAL"], caps=[], cq_data_size=0, max_order_waw_size=0,
                        protocol="FI_PROTO_RDMA_CM_IB_RC", posted=False)
            limits = host["limits"]
            caps = limits["devices"]["nic"]
            caps.update(fabric=info, max_cqe=129 + recv, max_mr=2 * (129 + recv))
            limits["memlock_bytes"] = caps["max_mr"] * 64
        self.assertEqual(preflight.partition([point], self.hosts, False), ([point], []))
        for target, key, expected in [(info, "tx", "transmit depth"), (info, "rx", "receive depth"),
                                      (caps, "max_cqe", "max_cqe"), (caps, "max_mr", "max_mr"),
                                      (limits, "memlock_bytes", "memlock bytes")]:
            with self.subTest(key=key), patch.dict(target, {key: target[key] - 1}):
                _, (skip,) = preflight.partition([point], self.hosts, False)
                self.assertEqual(skip.role, "client")
                self.assertIn(expected, skip.reason)
        grpc = replace(point, load=replace(point.load, workload="grpc"), mode="rh2")
        self.assertIn("memlock bytes", preflight.partition([grpc], self.hosts, False)[1][0].reason)
        with patch.dict(caps, max_mr=1550):
            self.assertEqual(preflight.partition([point], self.hosts["vm2"], True), ([point], []))
            caps["max_mr"] -= 1
            self.assertIn("max_mr: need 1550", preflight.partition([point], self.hosts["vm2"], True)[1][0].reason)

    def test_client_headroom_and_registered_memory_are_per_endpoint(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma-send,tcp", "--in-flight", "4")
        client = self.hosts["vm2"]["limits"]
        client["devices"]["nic"]["max_qp_wr"] = 10
        allowed, (skip,) = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, [points[1]])
        self.assertEqual(skip.role, "client")
        self.assertIn("max_qp_wr: need 11", skip.reason)
        client["devices"]["nic"]["max_qp_wr"] = 11
        client["memlock_bytes"] = 16 * 64
        self.assertEqual(preflight.partition(points, self.hosts, False), (points, []))
        client["memlock_bytes"] -= 1
        self.assertIn("memlock", preflight.partition(points, self.hosts, False)[1][0].reason)

    def test_local_device_is_shared_by_both_processes(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma-read-fd", "--connections", "128,129")
        allowed, (skip,) = preflight.partition(points, self.hosts["vm1"], True)
        self.assertEqual(allowed, points[:1])
        self.assertIn("max_qp: need 258", skip.reason)

    def test_mana_deployment_is_resolved_per_backend_and_must_match(self):
        settings, points = plan("--profile", "smoke", "--flavor", "tcp,rdma-read,rsocket")
        self.assertEqual(preflight.partition(points, self.hosts, False), (points, []))
        for host in self.hosts.values():
            host.update(rdma={"nic": dict(driver="mana")}, ibverbs_providers="61.0-2ubuntu3")
        allowed, (skip,) = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, points[:2])
        self.assertIn("just deploy", skip.reason)
        info = dict(file="libmana-2e9811b6-rdmav59.so", sha256="provider", rsocket_sha256="library")
        self.hosts["vm1"]["mana"] = info
        with self.assertRaisesRegex(ValueError, "differ between hosts"):
            preflight.partition(points, self.hosts, False)
        self.hosts["vm2"]["mana"] = dict(info, rsocket_sha256="other")
        with self.assertRaisesRegex(ValueError, "differ between hosts"):
            preflight.partition(points, self.hosts, False)
        self.hosts["vm2"]["mana"] = info
        eligible, excluded = preflight.partition(points, self.hosts, False)
        self.assertFalse(excluded)
        self.assertEqual([p.archive().get("mana_provider") for p in eligible], [None, info["file"], info["file"]])
        self.assertNotIn("mana_rearm_fix", settings.archive())
        self.assertTrue(report.private_mana(dict(settings=settings.archive(), points=[p.archive() for p in eligible])))

    def test_mana_backport_only_removes_the_fd_exclusion(self):
        _, points = plan("--profile", "smoke", "--flavor", "fabric-send,fabric-send-busy")
        points = [replace(p, server="nic", client="nic") for p in points]
        for host in self.hosts.values():
            host.update(rdma={"nic": dict(driver="mana")}, ibverbs_providers="61.0-2ubuntu3",
                        mana=dict(file="libmana-rdmav59.so"))
            host["limits"]["devices"]["nic"]["fabric"] = dict(
                tx=384, rx=384, order=["FI_ORDER_SAS"], max_msg_size=65536,
                threading="FI_THREAD_SAFE", mr_mode=["FI_MR_LOCAL"], caps=[], cq_data_size=0,
                max_order_waw_size=0, protocol="FI_PROTO_RDMA_CM_IB_RC", posted=False)
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, points[1:])
        self.assertEqual([e.kind for e in excluded], ["compatibility"])
        for host in self.hosts.values():
            host["mana"] = dict(file="libmana-2e9811b6-rdmav59.so", sha256="provider", rsocket_sha256="library")
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertFalse(excluded)
        self.assertEqual([p.mana.provider_sha256 for p in allowed], ["provider", "provider"])

    def test_fabric_device_precedence_and_provider_check_are_role_specific(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma-read,fabric-read")
        for host in self.hosts.values():
            host.update(libfabric_device="inventory", rdma={
                "inventory": {"driver": "mana"}, "explicit": {"driver": "mlx5"}})
        allowed, (skip,) = preflight.partition(points, self.hosts, False, client_device="explicit")
        self.assertEqual(allowed, points[:1])
        self.assertEqual((skip.point.server, skip.point.client), ("inventory", "explicit"))
        self.assertEqual((skip.role, skip.kind), ("server", "device"))
        for host in self.hosts.values():
            host["mana"] = dict(file="libmana-2e9811b6-rdmav59.so", sha256="provider", rsocket_sha256="library")
        with self.assertRaisesRegex(ValueError, "differ between hosts"):
            preflight.partition(points, self.hosts, False, client_device="explicit")

    def test_libfabric_domain_and_queue_depth_apply_to_the_selected_host(self):
        info = rdma_probe.fabric_limits("""fi_info:
    caps: [ FI_RMA, FI_READ, FI_WRITE, FI_REMOTE_READ, FI_REMOTE_WRITE ]
    mode: [ FI_RX_CQ_DATA, FI_LOCAL_MR ]
    fi_tx_attr:
        msg_order: [ FI_ORDER_SAS, FI_ORDER_WAW, FI_ORDER_WAS, FI_ORDER_SAW ]
        size: 258
    fi_rx_attr:
        mode: [ ]
        msg_order: [ FI_ORDER_SAS, FI_ORDER_WAW, FI_ORDER_WAS, FI_ORDER_SAW ]
        size: 258
    fi_ep_attr:
        protocol: FI_PROTO_RDMA_CM_IB_RC
        max_msg_size: 65536
        max_order_waw_size: 65536
    fi_domain_attr:
        cq_data_size: 4
        threading: FI_THREAD_SAFE
        mr_mode: [ FI_MR_VIRT_ADDR ]
""")
        self.assertIn("FI_MR_LOCAL", info["mr_mode"])
        _, points = plan("--profile", "smoke", "--flavor", "fabric-read,fabric-send")
        server = self.hosts["vm1"]["limits"]["devices"]["nic"]
        server["fabric"] = info
        self.hosts["vm2"]["limits"]["devices"]["other"] = dict(server, fabric=dict(info, rx=257))
        self.hosts["vm2"]["libfabric_device"] = "other"
        allowed, (skip,) = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, [replace(points[1], server="nic", client="other")])
        self.assertEqual(skip.role, "client")
        self.assertIn("need 258, limit 257", skip.reason)
        info["cq_data_size"] = 2
        self.assertEqual(preflight.partition(points, self.hosts, False)[0], allowed)

    def test_all_excluded_never_launches_and_preserves_report(self):
        self.hosts["vm1"]["limits"]["devices"]["nic"]["max_cqe"] = 512
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(collect, "revision", return_value="test"), \
                patch.object(collect.ssh_runner, "discover", return_value=self.hosts), \
                patch.object(collect.ssh_runner, "launcher") as launch:
            with self.assertRaisesRegex(ValueError, "all requested points excluded"):
                cli.main(["collect", "--output", tmp, "--profile", "smoke",
                          "--flavor", "rdma-read", "--case", "efficiency", "--rate", "10000"])
            launch.assert_not_called()
            directory, = Path(tmp).iterdir()
            archive = json.loads((directory / "plan.json").read_text())
            self.assertEqual(archive["points"], [])
            self.assertEqual(archive["exclusions"][0]["point"]["connections"], 16)
            self.assertIn("echo / efficiency", (directory / "report.md").read_text())
            self.assertIn("need 2080, limit 512", (directory / "report.md").read_text())
            self.assertEqual(len((directory / "summary.csv").read_text().splitlines()), 1)


class TrialTests(unittest.TestCase):
    def test_reordered_partial_schedule_resumes_by_point_and_repeat(self):
        settings, points = plan("--profile", "smoke", "--flavor", "tcp", "--connections", "1,2", "--repeats", "2")
        trials = list(repeated(points, settings.repeats))
        calls = []

        def measure(point, work):
            calls.append(point.load.connections)
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=64, duration_secs=3, errors=0,
                total_requests=len(calls) * 3, throughput_rps=len(calls), cpu_us_per_op=1,
                peak_rss_kb=1024, latency_us=dict(p50=1, p99=2)))

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            results = root / "results"
            results.mkdir()
            run_trials([trials[3], trials[0]], root, measure, save_logs=False)
            collect.run(points, settings, root, measure)
            self.assertEqual(calls, [2, 1, 1, 2])
            self.assertEqual([json.loads(path.read_text())["throughput_rps"] for path in sorted(results.iterdir())],
                             [2, 3, 4, 1])
            saved = results / "00001-2.json"
            collect.save(saved, dict(json.loads(saved.read_text()), errors=1))
            with self.assertRaisesRegex(ValueError, "errors"):
                run_trials(reversed(trials), root, self.fail, save_logs=False)


class AbTests(unittest.TestCase):
    def test_invalid_rxe_attempt_does_not_occupy_pair_slot(self):
        _, (point,) = plan("--profile", "smoke", "--local", "--flavor", "rdma-read")
        record = dict(point.archive(), arm="A", pair=1, pair_order="AB", point_index=0)
        counters = dict(rcvd_rnr_err=0, completer_retry_err=0, out_of_seq_request=0)

        def measure(work):
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=64, duration_secs=3, errors=0,
                total_requests=30, throughput_rps=10, cpu_us_per_op=1, peak_rss_kb=1024,
                latency_us=dict(p50=1, p99=2, max=3)))
            return counters

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "results").mkdir()
            path = root / "results/A-00000-1.json"
            counters["rcvd_rnr_err"] = -1
            with self.assertRaisesRegex(RuntimeError, "invalid RXE counters"):
                writer.capture(path, record, measure, save_logs=True)
            self.assertFalse(path.exists())
            self.assertEqual(len(list((root / "failures").glob("*/bench-client.json"))), 1)
            counters["rcvd_rnr_err"] = 0
            writer.capture(path, record, measure, save_logs=True)
            self.assertEqual(reader.read_sample(path, record)["rxe"], counters)
            collect.save(path, dict(json.loads(path.read_text()), rxe={}))
            with self.assertRaisesRegex(ValueError, "invalid RXE counters"):
                reader.read_sample(path, record)

    def test_options_checked_before_discovery(self):
        with patch.object(local, "discover", side_effect=AssertionError("unexpected host access")):
            for options, message in [
                ([], "--bin-a"),
                (["--compare-echo-diagnostics", "--repeats", "3"], "even"),
                (["--compare-echo-diagnostics", "--workload", "echo,grpc"], "echo-only"),
                (["--compare-echo-diagnostics", "--flavor", "dpdk"], "requires two hosts"),
            ]:
                with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                    cli.main(["ab", *options])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli.main(["ab", "--compare-echo-diagnostics", "--in-flight", "1,4", "--dry-run"])
            self.assertIn("2 points, 4 pairs per point (alternating AB/BA), 16 samples", output.getvalue())

    def test_partial_pair_resume_and_validated_offline_comparison(self):
        calls = []
        rates = {"A": iter([100, 200]), "B": iter([150, 100])}

        def launcher(binaries, hosts, rust_log):
            arm = binaries.name

            def measure(point, work):
                calls.append((arm, point.load.diagnostics))
                if len(calls) == 2:
                    raise RuntimeError("interrupted")
                rate = next(rates[arm])
                data = dict(point.archive(), result_version=1, payload_bytes=64, duration_secs=3, errors=0,
                            total_requests=rate * 3, throughput_rps=rate, cpu_us_per_op=1, peak_rss_kb=10,
                            latency_us=dict(p50=1, p99=2))
                if point.load.diagnostics:
                    conn = dict(completed=rate * 3, peak_outstanding=1, max_reply_gap_us=20, gaps_100ms=0)
                    data.update(echo_diagnostics=dict(connections=[conn], jain_fairness=1))
                collect.save(work / "bench-client.json", data)

            return measure

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(collect, "revision", return_value="test"), \
                patch.object(local, "discover", return_value={}), patch.object(local, "launcher", launcher):
            root = Path(tmp)
            for arm in "AB":
                (root / arm).mkdir()
                for role in ("client", "server"):
                    path = root / arm / f"rdma-bench-{role}"
                    path.write_text(arm)
                    path.chmod(0o700)
            args = ["ab", "--bin-a", str(root / "A"), "--bin-b", str(root / "B"),
                    "--compare-echo-diagnostics", "--repeats", "2"]
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                cli.main([*args, "--output", str(root / "out")])
            archive, = (root / "out").iterdir()
            self.assertEqual(len(list((archive / "failures").iterdir())), 1)
            resume = [*args, "--resume", str(archive)]
            candidate = root / "B/rdma-bench-server"
            candidate.write_text("changed")
            with self.assertRaisesRegex(ValueError, "binaries"):
                cli.main(resume)
            candidate.write_text("B")
            cli.main(resume)
            self.assertEqual(calls, [("A", None), ("B", "echo"), ("B", "echo"), ("B", "echo"), ("A", None)])
            first = archive / "results/A-00000-1.json"
            saved = json.loads(first.read_text())
            first.unlink()
            with self.assertRaisesRegex(ValueError, "order"):
                cli.main(resume)
            collect.save(first, saved)
            candidate.unlink()
            (archive / "summary.csv").write_text("ignored")
            cli.main(["report", str(archive)])
            with (archive / "pairs.csv").open() as stream:
                self.assertEqual([row["order"] for row in csv.DictReader(stream)], ["AB", "BA"])
            with (archive / "summary.csv").open() as stream:
                row, = csv.DictReader(stream)
            self.assertAlmostEqual(float(row["throughput_rps_change_pct"]), -100 / 6)
            self.assertEqual(float(row["paired_median_pct"]), 0)
            self.assertEqual((row["b_wins"], row["b_max_reply_gap_us"]), ("1", "20"))
            self.assertNotIn("a_max_reply_gap_us", row)
            with self.assertRaisesRegex(ValueError, "without --baseline"):
                cli.main(["report", str(archive), "--baseline", str(archive)])
            collect.save(first, dict(saved, arm="B"))
            with self.assertRaisesRegex(ValueError, "expected arm=A"):
                cli.main(["report", str(archive)])


class PeakTests(unittest.TestCase):
    def test_grpc_discovery_uses_payload_specific_grids_and_tls_modes(self):
        for size, counts, depths in [(64, (1, 4, 16, 32, 64), (1, 4, 16, 32, 64)),
                                     (65536, (1, 4, 8, 16, 32), (1, 2, 4, 8))]:
            args = cli.parser().parse_args(["peak", "--workload", "grpc", "--payload", str(size)])
            settings, points = peak.plan(args)
            records, _ = peak.preview(settings, [p.archive() for p in points])
            self.assertEqual({(p["flavor"], p["threads"], p["connections"], p["in_flight"]) for p in records},
                             {(f, w, c, d) for f in peak.DEFAULTS for w in (1, 2) for c in counts for d in depths})
            for point in points:
                self.assertEqual((point.load.workload, point.load.payload, point.load.target_rps), ("grpc", size, None))
                self.assertEqual(point.mode, "rh2" if adapter(point).uses_rdma else "tcp")

        args = cli.parser().parse_args(["peak", "--workload", "grpc", "--local", "--connections", "3,1,3"])
        settings, points = peak.plan(args)
        self.assertEqual(settings.connections, (1, 3))
        self.assertEqual(settings.in_flight, (1, 4, 16, 32, 64))
        self.assertFalse(any(adapter(p).privileged for p in points))

    def test_grpc_peak_reports_confirmed_payload_rate_and_replays(self):
        rates = iter([10000, 100, 200, 300])

        def measure(point, work):
            rate = next(rates)
            load = point.load
            self.assertEqual((point.mode, load.workload, load.target_rps), ("tcp", "grpc", None))
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=load.payload, duration_secs=load.duration,
                total_requests=rate * load.duration, throughput_rps=rate, errors=0, cpu_us_per_op=10,
                peak_rss_kb=1024, latency_us=dict(p50=2, p99=3)))

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(collect, "revision", return_value="test"), \
                patch.object(collect.ssh_runner, "discover", return_value={"vm1": {}, "vm2": {}}), \
                patch.object(collect.ssh_runner, "launcher", return_value=measure):
            args = ["peak", "--flavor", "tcp", "--threads", "1", "--connections", "1",
                    "--in-flight", "4", "--payload", "65536"]
            cli.main([*args, "--workload", "grpc", "--output", tmp])
            root, = Path(tmp).iterdir()
            with (root / "summary.csv").open() as stream:
                winner, = csv.DictReader(stream)
            self.assertEqual((winner["workload"], winner["throughput_rps"], winner["samples"]), ("grpc", "200", "3"))
            self.assertAlmostEqual(float(winner["payload_gbps"]), 0.1048576)
            self.assertAlmostEqual(float(winner["cpu_s_per_gib"]), 0.16384)
            with (root / "candidates.csv").open() as stream:
                discovery, confirmed = csv.DictReader(stream)
            self.assertAlmostEqual(float(discovery["payload_gbps"]), 5.24288)
            self.assertEqual(confirmed, winner)
            text = (root / "report.md").read_text()
            self.assertIn("Peak gRPC payload bandwidth", text)
            self.assertIn("RPC/s", text)
            self.assertIn("0.104858", text)
            cli.main(["report", str(root)])
            self.assertEqual((root / "report.md").read_text(), text)
            with self.assertRaisesRegex(ValueError, "plan"):
                cli.main([*args, "--resume", str(root)])
            cli.main([*args, "--workload", "grpc", "--resume", str(root)])

    def test_peak_requires_one_unpaced_echo_or_grpc_workload(self):
        with contextlib.redirect_stderr(io.StringIO()), patch.object(collect, "prepare") as prepare:
            for options in (["--workload", "http1"], ["--workload", "echo,grpc"],
                            ["--workload", "grpc", "--rate", "5000"], ["--payload", "64,65536"]):
                with self.subTest(options=options), self.assertRaises(SystemExit):
                    cli.main(["peak", "--preflight", *options])
            prepare.assert_not_called()

    def test_default_discovery_prefers_busy_paths_and_filters_hardware(self):
        args = cli.parser().parse_args(["peak"])
        settings, points = peak.plan(args)
        records, summary = peak.preview(settings, [p.archive() for p in points])
        self.assertEqual(len(records), 720)
        self.assertIn("up to 32 refinement samples", summary)
        self.assertIn("up to 48 fresh confirmation samples", summary)
        self.assertEqual({p["flavor"] for p in records}, {
            "tcp", "rdma-read-busy", "rdma-read-fd", "fabric-read-busy", "fabric-read",
            "rsocket-busy", "dpdk", "xdp"})
        self.assertTrue(all(p["payload"] == 64 and "target_rps" not in p for p in records))
        hosts = {"vm1": {"cores": 1}, "vm2": {"cores": 2}}
        eligible, excluded = preflight.partition([p for p in points if p.flavor.name == "tcp"], hosts, False)
        self.assertEqual({p.load.threads for p in eligible}, {1})
        self.assertEqual({item.point.load.threads for item in excluded}, {2})

    def test_refinement_and_fresh_confirmations_rank_each_flavor_independently(self):
        calls = []
        rates = {("tcp", 4): iter([20, 5000, 10]), ("tcp", 2): iter([80, 90, 100]),
                 ("rsocket-busy", 1): iter([200, 190, 210]), ("rsocket-busy", 2): iter([20, 30, 40])}

        def measure(point, work):
            load, flavor = point.load, point.flavor.name
            calls.append((flavor, load.threads, load.connections, load.in_flight, load.duration))
            if load.duration == 1:
                # TCP's initial winner is a spike; its midpoint wins confirmation.
                rate = ({1: 10, 2: 900, 4: 1000} if flavor == "tcp" else {1: 600, 2: 500, 4: 20})[load.connections]
                if load.threads != (2 if flavor == "tcp" else 1):
                    rate = 1
            else:
                rate = next(rates[flavor, load.connections])
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=64, duration_secs=load.duration,
                total_requests=rate * load.duration, throughput_rps=rate, errors=0, cpu_us_per_op=10,
                peak_rss_kb=1024, latency_us=dict(p50=2, p99=rate)))

        caps = dict(max_qp=2, max_cq=1024, max_cqe=2048, max_qp_wr=2048,
                    max_mr=8192, max_mr_size=2**32, max_qp_init_rd_atom=16, max_qp_rd_atom=64)
        host = dict(limits=dict(device="nic", devices={"nic": caps}, memlock_bytes=-1))
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(collect, "revision", return_value="test"), \
                patch.object(collect.ssh_runner, "discover", return_value={"vm1": host, "vm2": host}), \
                patch.object(collect.ssh_runner, "launcher", return_value=measure):
            args = ["peak", "--flavor", "tcp,rsocket-busy", "--connections", "1,4", "--in-flight", "1"]
            cli.main([*args, "--output", tmp])
            root, = Path(tmp).iterdir()
            self.assertEqual(len(calls), 6 + 2 + 12)
            self.assertNotIn(("rsocket-busy", 1, 4, 1, 1), calls)
            self.assertEqual(calls[6:8], [("tcp", 2, 2, 1, 1), ("rsocket-busy", 1, 2, 1, 1)])
            with (root / "summary.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([(r["flavor"], r["threads"], r["connections"], r["throughput_rps"]) for r in rows],
                             [("rsocket-busy", "1", "1", "200"), ("tcp", "2", "2", "90")])
            original = (root / "report.md").read_text()
            cli.main(["report", str(root)])
            self.assertEqual((root / "report.md").read_text(), original)
            cli.main([*args, "--resume", str(root)])
            self.assertEqual(len(calls), 20)
            collect.save(root / "confirmation.json", [])
            with self.assertRaisesRegex(ValueError, "selection"):
                cli.main(["report", str(root)])

    def test_failed_probe_stops_and_can_resume_without_repeating_success(self):
        calls = []

        def measure(point, work):
            calls.append(point.load.in_flight)
            if len(calls) == 2:
                raise RuntimeError("endpoint failed")
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=64, duration_secs=point.load.duration,
                total_requests=100, throughput_rps=100, errors=0, cpu_us_per_op=10,
                peak_rss_kb=1024, latency_us=dict(p50=2, p99=3)))

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(collect, "revision", return_value="test"), \
                patch.object(collect.ssh_runner, "discover", return_value={"vm1": {}, "vm2": {}}), \
                patch.object(collect.ssh_runner, "launcher", return_value=measure):
            args = ["peak", "--flavor", "tcp", "--threads", "1", "--connections", "1", "--in-flight", "1,4"]
            with self.assertRaisesRegex(RuntimeError, "endpoint failed"):
                cli.main([*args, "--output", tmp])
            root, = Path(tmp).iterdir()
            self.assertEqual(len(list((root / "failures").iterdir())), 1)
            self.assertFalse((root / "summary.csv").exists())
            with self.assertRaisesRegex(ValueError, "plan"):
                cli.main([*args, "--resume", str(root), "--payload", "128"])
            cli.main([*args, "--resume", str(root)])
            self.assertEqual(calls, [1, 4, 4, 2, 1, 1, 1, 2, 2, 2])


class BaselineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def archive(self, name, measurements, *options):
        root = self.root / name
        (root / "results").mkdir(parents=True)
        settings, points = plan("--profile", "smoke", "--local", "--flavor", "tcp",
                                "--connections", ",".join(map(str, measurements)),
                                "--repeats", str(len(next(iter(measurements.values())))), *options)
        collect.save(root / "plan.json", dict(settings=settings.archive(), points=[p.archive() for p in points], revisions={"net-bench": name}))
        collect.save(root / "environment.json", dict(server_cpus=[1], client_cpus=[2], sha256={
            "rdma-bench-client": name, "rdma-bench-server": name}))
        rates = {count: iter(values) for count, values in measurements.items()}

        def measure(point, work):
            rate = next(rates[point.load.connections])
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=64, duration_secs=3, errors=0, total_requests=rate * 3,
                throughput_rps=rate, latency_us=dict(p50=1, p99=rate, p999=rate),
                cpu_seconds=0.003, cpu_us_per_op=1000 / rate, peak_rss_kb=1024))

        with contextlib.redirect_stdout(io.StringIO()):
            collect.run(points, settings, root, measure)
        return root

    def compare(self, current, baseline):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["report", str(current), "--baseline", str(baseline)])
        with (current / "comparison.csv").open() as stream:
            return list(csv.DictReader(stream))

    def test_reordered_loads_use_validated_medians_and_allow_binary_changes(self):
        baseline = self.archive("before", {1: [90, 100, 500], 2: [400, 200, 300]})
        current = self.archive("after", {2: [200], 1: [125]})
        for root in (current, baseline):
            (root / "summary.csv").write_text("not a data source")
        second, first = self.compare(current, baseline)
        self.assertEqual(second["baseline_throughput_rps"], "300")
        self.assertEqual(float(first["throughput_rps_change_pct"]), 25)
        self.assertAlmostEqual(float(first["cpu_us_per_op_change_pct"]), -20)
        self.assertEqual(float(first["p99_us_change_pct"]), 25)
        self.assertIn("10.000 -> 8.000 (-20.0%)", (current / "comparison.md").read_text())
        self.assertFalse((baseline / "comparison.md").exists())
        for root in (current, baseline):
            self.assertEqual((root / "summary.csv").read_text(), "not a data source")

    def test_named_case_reports_and_matches_equivalent_sweep(self):
        baseline = self.archive("sweep", {1: [100]})
        current = self.archive("named", {1: [125]})
        settings, (point,) = grid.plan(cli.parser().parse_args(
            ["collect", "--local", "--profile", "smoke", "--flavor", "tcp"]))
        collect.save(current / "plan.json", dict(settings=settings.archive(), points=[point.archive()], revisions={}))
        sample = current / "results" / "00000-1.json"
        collect.save(sample, {**json.loads(sample.read_text()), **point.archive()})
        with contextlib.redirect_stdout(io.StringIO()):
            report.generate(current)
        with (current / "summary.csv").open() as stream:
            self.assertEqual(next(csv.DictReader(stream))["case"], "latency")
        self.assertIn("## echo / latency / 64 B", (current / "report.md").read_text())
        row, = self.compare(current, baseline)
        self.assertEqual(row["case"], "latency")
        self.assertEqual(float(row["throughput_rps_change_pct"]), 25)

    def test_incompatible_environment_load_or_invalid_baseline_rejected(self):
        baseline = self.archive("before", {1: [100]})
        current = self.archive("after", {1: [100]})
        path = baseline / "environment.json"
        env = json.loads(path.read_text())
        for changed in (dict(env, client_cpus=[3]), dict(env, sha256={**env["sha256"], "libfabric.so.1": "other"})):
            collect.save(path, changed)
            with self.assertRaisesRegex(ValueError, "environment"):
                self.compare(current, baseline)
        collect.save(path, env)
        with self.assertRaisesRegex(ValueError, "eligible loads"):
            self.compare(self.archive("longer", {1: [100]}, "--warmup", "2"), baseline)
        result = baseline / "results/00000-1.json"
        collect.save(result, dict(json.loads(result.read_text()), errors=1))
        with self.assertRaisesRegex(ValueError, "errors"):
            self.compare(current, baseline)
        self.assertFalse((current / "comparison.csv").exists())

    def test_equivalent_legacy_and_deployed_mana_providers_compare_by_hash(self):
        baseline = self.archive("explicit", {1: [100]})
        current = self.archive("automatic", {1: [110]})
        settings, (point,) = plan("--profile", "smoke", "--flavor", "rsocket")
        info = dict(file="libmana-2e9811b6-rdmav59.so", sha256="provider", rsocket_sha256="library")
        env = {vm: dict(mana=info, sha256={f"rdma-bench-{role}": "binary"})
               for vm, role in (("vm1", "server"), ("vm2", "client"))}
        for root in (baseline, current):
            cfg, record = settings.archive(), point.archive()
            if root == baseline:
                cfg["mana_rearm_fix"] = True
            else:
                record["mana_provider"] = info["file"]
            collect.save(root / "environment.json", env)
            collect.save(root / "plan.json", dict(schema_version=2, settings=cfg, points=[record], revisions={}))
            sample = root / "results/00000-1.json"
            collect.save(sample, {**json.loads(sample.read_text()), **record})
        self.assertEqual(len(self.compare(current, baseline)), 1)
        info["rsocket_sha256"] = "different"
        collect.save(current / "environment.json", env)
        with self.assertRaisesRegex(ValueError, "environment"):
            self.compare(current, baseline)

    def test_excluded_binary_drift_is_ignored_but_required_hashes_and_libraries_are_checked(self):
        baseline = self.archive("before", {1: [100]})
        current = self.archive("after", {1: [100]})
        for root in (baseline, current):
            path = root / "plan.json"
            config = json.loads(path.read_text())
            config["settings"]["runner"] = "ssh"
            collect.save(path, config)
            env = {vm: {"sha256": {f"rdma-bench-{role}": "native", f"libfabric-bench-{role}": root.name,
                                   "libfabric.so.1": "runtime"}}
                   for vm, role in (("vm1", "server"), ("vm2", "client"))}
            collect.save(root / "environment.json", env)
        self.assertEqual(len(self.compare(current, baseline)), 1)
        env["vm2"]["sha256"]["libfabric.so.1"] = "changed"
        collect.save(current / "environment.json", env)
        with self.assertRaisesRegex(ValueError, "environment"):
            self.compare(current, baseline)
        del env["vm2"]["sha256"]["rdma-bench-client"]
        collect.save(current / "environment.json", env)
        with self.assertRaisesRegex(ValueError, "missing hash for rdma-bench-client"):
            self.compare(current, baseline)

    def test_local_comparison_requires_matching_recorded_log_filters(self):
        with patch.dict(os.environ, RUST_LOG="warn"):
            baseline = self.archive("before", {1: [100]})
        with patch.dict(os.environ, RUST_LOG="trace"):
            current = self.archive("after", {1: [100]})
        with self.assertRaisesRegex(ValueError, "logging"):
            self.compare(current, baseline)
        path = baseline / "plan.json"
        config = json.loads(path.read_text())
        del config["settings"]["rust_log"]
        collect.save(path, config)
        with self.assertRaisesRegex(ValueError, "no recorded RUST_LOG"):
            self.compare(current, baseline)

    def test_legacy_kernel_clients_are_not_native_baselines(self):
        for backend in ("dpdk", "xdp"):
            before = self.archive(backend + "-old", {1: [100]})
            after = self.archive(backend + "-new", {1: [110]})
            settings, (point,) = plan("--profile", "smoke", "--flavor", backend)
            for root, client in ((before, "rdma"), (after, backend)):
                config = dict(settings=settings.archive(), points=[point.archive()], revisions={})
                if root == after:
                    config["schema_version"] = 2
                collect.save(root / "plan.json", config)
                path = root / "results/00000-1.json"
                collect.save(path, {**json.loads(path.read_text()), **point.archive()})
                collect.save(root / "environment.json", {
                    "vm1": {"sha256": {f"{backend}-bench-server": "server"}},
                    "vm2": {"sha256": {f"{client}-bench-client": "client"}}})
                with contextlib.redirect_stdout(io.StringIO()):
                    report.generate(root)
                text = (root / "report.md").read_text()
                self.assertEqual("kernel TCP client" in text, root == before)
            with self.assertRaisesRegex(ValueError, "eligible loads"):
                self.compare(after, before)

    def test_two_stage_only_compares_the_confirmation_intersection(self):
        baseline = self.archive("before", {1: [300, 300], 2: [200, 200], 3: [100, 100]})
        current = self.archive("after", {1: [100, 100], 2: [200, 200], 3: [300, 300]})
        for root, selected in ((baseline, [0, 1]), (current, [1, 2])):
            data = json.loads((root / "plan.json").read_text())
            data["settings"]["sampling"] = "two-stage"
            collect.save(root / "plan.json", data)
            collect.save(root / "shortlist.json", selected)
        row, = self.compare(current, baseline)
        self.assertEqual(row["connections"], "2")
        self.assertIn("1 of 3 eligible loads", (current / "comparison.md").read_text())

    def test_unsustained_rate_retains_latency_but_not_matched_cpu_change(self):
        baseline = self.archive("before", {1: [100]}, "--rate", "100")
        current = self.archive("after", {1: [80]}, "--rate", "100")
        row, = self.compare(current, baseline)
        self.assertEqual(row["cpu_us_per_op_change_pct"], "")
        self.assertEqual(row["cpu_us_per_op"], "")
        self.assertAlmostEqual(float(row["p99_us_change_pct"]), -20)


class ArchiveTests(unittest.TestCase):
    def test_azure_placement_is_stable_but_rtt_is_an_observation(self):
        placement = dict(region="uksouth", topology="same-zone", server_zone="1", client_zone="1",
                         ppg_alignment="Aligned")

        def hosts(rtt):
            return dict(azure=placement, vm1=dict(sku="server-size", sha256={"rdma-bench-server": "a"}),
                        vm2=dict(sku="client-size", sha256={"rdma-bench-client": "b"},
                                 network_rtt_us={"rdma": rtt, "data": 87}))

        def measure(point, work):
            collect.save(work / "bench-client.json", dict(
                point.archive(), result_version=1, payload_bytes=64, duration_secs=3, total_requests=30,
                throughput_rps=10, errors=0, cpu_us_per_op=1, peak_rss_kb=1024, latency_us=dict(p50=1, p99=2)))

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log, \
                patch.object(collect, "revision", return_value="test"), \
                patch.object(collect.ssh_runner, "discover", side_effect=[hosts(r) for r in (40, 41, 42, 43, 44)]), \
                patch.object(collect.ssh_runner, "launcher", return_value=measure):
            args = ["sweep", "--profile", "smoke", "--flavor", "tcp", "--output", tmp]
            cli.main([*args, "--preflight"])
            self.assertIn("rdma 40 us", log.getvalue())
            cli.main(args)
            root, = Path(tmp).iterdir()
            self.assertEqual(reader.read_environment(root)["azure"], placement)
            cli.main([*args, "--resume", str(root)])
            cli.main(["report", str(root)])
            text = (root / "report.md").read_text()
            self.assertIn("same-zone, shared PPG: Aligned", text)
            self.assertIn("rdma 41 us", text)
            cli.main(args)
            current, = (path for path in Path(tmp).iterdir() if path != root)
            cli.main(["report", str(current), "--baseline", str(root)])
            self.assertIn("rdma 43 us", (current / "comparison.md").read_text())
            placement.update(server_zone="2", client_zone="2")
            with self.assertRaisesRegex(ValueError, "environment changed"):
                cli.main([*args, "--resume", str(root)])

    def test_echo_diagnostics_validate_connections_and_aggregate_across_repeats(self):
        settings, (point,) = plan("--profile", "smoke", "--flavor", "tcp", "--echo-diagnostics",
                                  "--connections", "2", "--in-flight", "4", "--repeats", "2")
        record = point.archive()
        sample = dict(record, result_version=1, payload_bytes=64, duration_secs=3, total_requests=12,
                      throughput_rps=4, errors=0, cpu_us_per_op=1, peak_rss_kb=1024, latency_us=dict(p50=1, p99=2))
        fast = dict(completed=9, peak_outstanding=4, max_reply_gap_us=100, gaps_100ms=0)
        slow = dict(completed=3, peak_outstanding=2, max_reply_gap_us=140000, gaps_100ms=2)
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings.archive(), points=[record], revisions={}))
            path = root / "results/00000-1.json"
            for stats in (None, dict(connections=[fast], jain_fairness=1),
                          dict(connections=[fast, slow], jain_fairness=1),
                          dict(connections=[fast, dict(slow, completed=2)], jain_fairness=0.8),
                          dict(connections=[fast, dict(slow, peak_outstanding=5)], jain_fairness=0.8),
                          dict(connections=[fast, dict(slow, gaps_100ms=0)], jain_fairness=0.8)):
                collect.save(path, dict(sample, echo_diagnostics=stats))
                with self.subTest(stats=stats), self.assertRaises(ValueError):
                    report.read_sample(path, record, archived=False)
            collect.save(path, dict(sample, echo_diagnostics=dict(connections=[fast, slow], jain_fairness=0.8)))
            balanced = [dict(fast, completed=6), dict(slow, completed=6, max_reply_gap_us=100000, gaps_100ms=1)]
            collect.save(root / "results/00000-2.json",
                         dict(sample, echo_diagnostics=dict(connections=balanced, jain_fairness=1.0)))
            cli.main(["report", tmp])
            with (root / "summary.csv").open() as stream:
                row, = csv.DictReader(stream)
            self.assertEqual((row["max_reply_gap_us"], row["gaps_100ms"], row["min_peak_outstanding"],
                              row["jain_fairness"]), ("140000", "3", "2", "0.9"))
            self.assertIn("| 140000 | 3 | 2 | 0.900000 |", (root / "report.md").read_text())

    def test_prefixed_sample_preserves_counters_and_logs_on_resume(self):
        settings, (point,) = plan("--profile", "smoke", "--local", "--flavor", "rdma-read", "--repeats", "1")
        counters = dict(rcvd_rnr_err=2, completer_retry_err=0, out_of_seq_request=0)

        def measure(p, work):
            (work / "client.log").write_text("complete\n")
            collect.save(work / "bench-client.json", dict(
                p.archive(), result_version=1, payload_bytes=p.load.payload, duration_secs=p.load.duration,
                total_requests=30, throughput_rps=10, errors=0, cpu_us_per_op=1, peak_rss_kb=1024,
                latency_us=dict(p50=1, p99=2, max=3)))
            return counters

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.run([point], settings, root, measure, prefix="confirmation-")
            collect.run([point], settings, root, self.fail, prefix="confirmation-")
            result = report.read_sample(root / "results/confirmation-00000-1.json", point.archive())
            self.assertEqual(result["rxe"], counters)
            self.assertEqual((root / "logs/confirmation-00000-1/client.log").read_text(), "complete\n")

    def test_new_results_require_version_and_backend_but_old_archives_remain_readable(self):
        _, (point,) = plan("--profile", "smoke", "--flavor", "tcp")
        record = point.archive()
        data = dict(record, payload_bytes=64, duration_secs=3, errors=0, total_requests=30,
                    throughput_rps=10, cpu_us_per_op=1, peak_rss_kb=1024, latency_us=dict(p50=1, p99=2))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            collect.save(path, data)
            self.assertEqual(report.read_sample(path, record), data)
            with self.assertRaisesRegex(ValueError, "result_version"):
                report.read_sample(path, record, archived=False)
            for version in (True, 2):
                collect.save(path, dict(data, result_version=version))
                with self.assertRaisesRegex(ValueError, "result_version"):
                    report.read_sample(path, record)
            del data["backend"]
            collect.save(path, dict(data, result_version=1))
            with self.assertRaisesRegex(ValueError, "backend"):
                report.read_sample(path, record, archived=False)

    def test_rxe_changes_match_native_mode_and_load_and_total_the_counters(self):
        settings, points = plan("--local", "--profile", "smoke", "--repeats", "3",
                                "--flavor", "fabric-read-busy,rdma-read,rdma-read-busy,"
                                "fabric-send,tcp", "--connections", "1,2")
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings.archive(), points=[p.archive() for p in points], revisions={}))
            for index, point in enumerate(points):
                base = (125, 200, 100, 50, 80, 125, 200, 250, 50, 80)[index]
                for n, offset in enumerate((0, -10, 1000), 1):
                    data = dict(point.archive(), payload_bytes=64, duration_secs=3, errors=0, total_requests=30,
                                throughput_rps=base + offset, latency_us=dict(p50=2, p99=3, max=10 + n),
                                cpu_us_per_op=4, peak_rss_kb=2048)
                    if point.flavor.backend != "tcp":
                        data["rxe"] = dict(rcvd_rnr_err=n, completer_retry_err=1, out_of_seq_request=0)
                    collect.save(root / "results" / f"{index:05d}-{n}.json", data)
            report.generate(root)
            with (root / "summary.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([r["throughput_vs_native_pct"] for r in rows],
                             ["25.0", "", "", "", "", "-50.0", "", "", "", ""])
            self.assertEqual(rows[4]["rcvd_rnr_err"], "")
            self.assertIn("| +25.0% | 13 | 6 | 3 | 0 |", (root / "report.md").read_text())
            path = root / "results/00000-1.json"
            data = json.loads(path.read_text())
            del data["rxe"]["rcvd_rnr_err"]
            collect.save(path, data)
            with self.assertRaisesRegex(ValueError, "RXE counters"):
                report.generate(root)

    def test_regeneration_groups_matched_loads_and_rejects_mislabeled_results(self):
        settings, points = plan("--profile", "smoke", "--flavor", "fabric-read,fabric-read-busy",
                                "--payload", "64,8192", "--repeats", "3")
        settings = replace(settings, split_networks=True)
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            directory = Path(tmp)
            (directory / "results").mkdir()
            collect.save(directory / "plan.json", dict(settings=settings.archive(), points=[p.archive() for p in points], revisions={}))
            for index, point in enumerate(points):
                for n, rate in enumerate((300, 10, 20), 1):
                    data = dict(point.archive(), payload_bytes=point.load.payload, duration_secs=point.load.duration,
                                total_requests=30, throughput_rps=rate + index, errors=0,
                                latency_us=dict(p50=2, p99=3), cpu_us_per_op=4, peak_rss_kb=2048)
                    path = directory / "results" / f"{index:05d}-{n}.json"
                    collect.save(path, data)
            report.generate(directory)
            with (directory / "summary.csv").open() as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["throughput_rps"] for r in rows], ["20", "21", "22", "23"])
            markdown = (directory / "report.md").read_text()
            self.assertIn("different addresses", markdown)
            self.assertNotIn("separate data NIC", markdown)
            self.assertEqual(markdown.count("## echo"), 2)
            self.assertEqual(markdown.count("| fabric-read-busy |"), 2)
            cli.main(["report", tmp])
            self.assertEqual((directory / "report.md").read_text(), markdown)
            collect.save(path, {**json.loads(path.read_text()), "threading": "local"})
            with self.assertRaisesRegex(ValueError, "threading"):
                report.generate(directory)

    def test_failed_or_wrong_binary_never_becomes_a_sample(self):
        settings, (point,) = plan("--profile", "smoke", "--flavor", "fabric-read")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "results").mkdir()

            def measure(p, work):
                collect.save(work / "bench-client.json", dict(p.archive(), result_version=1, threading="local", errors=0,
                             payload_bytes=p.load.payload, duration_secs=p.load.duration))

            with self.assertRaisesRegex(RuntimeError, "threading"):
                collect.run([point], settings, root, measure)
            self.assertFalse(list((root / "results").iterdir()))
            self.assertEqual(len(list(root.glob("failures/*/bench-client.json"))), 1)
