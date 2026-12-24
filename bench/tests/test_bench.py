import contextlib
import csv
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
import local
import preflight
import probe
import report


def plan(*args):
    return grid.plan(cli.parser().parse_args(["collect", *args]))


class FlavorTests(unittest.TestCase):
    def test_adaptive_sizing_changes_only_native_rings_and_obeys_the_size_limit(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma,rdma-credit,fabric",
                         "--payload", "8192", "--in-flight", "32", "--native-ring-sizing", "adaptive")
        self.assertEqual([(p["ring_max_msg"], p["ring_queue_depth"]) for p in points],
                         [(8192, 64), (8192, 7), (4096, 43)])
        with self.assertRaisesRegex(ValueError, "16384"):
            plan("--flavor", "rdma", "--workload", "grpc", "--payload", "16384", "--native-ring-sizing", "adaptive")
        with self.assertRaisesRegex(ValueError, "requires a native"):
            plan("--flavor", "fabric", "--native-ring-sizing", "adaptive")

    def test_profiles_compare_only_primary_flavors_at_matching_loads(self):
        for profile, count in (("smoke", 4), ("standard", 48), ("full", 96)):
            settings, points = plan("--profile", profile, "--threads", "4")
            self.assertEqual(len(points), count)
            self.assertEqual({p["threads"] for p in points}, {4})
            loads = {}
            for p in points:
                load = (p["payload"], p["connections"], p["in_flight"])
                loads.setdefault(load, []).append(p["flavor"])
            for flavors in loads.values():
                self.assertEqual(flavors, ["tcp", "rdma", "fabric", "rsocket"])
            if profile == "standard":
                self.assertEqual(settings["repeats"] * len(points), 144)

    def test_experiments_are_opt_in_and_deduplicated(self):
        _, points = plan("--profile", "smoke", "--flavor", "fabric,fabric-local,rdma-credit,fabric",
                         "--connections", "4,4")
        shared, owner, credit = points
        self.assertEqual(grid.endpoint_args(shared)[-2:], ["--threading", "shared"])
        self.assertEqual(grid.endpoint_args(owner)[-2:], ["--threading", "local"])
        self.assertNotIn("--threading", grid.endpoint_args(credit))
        self.assertEqual(credit["ring_queue_depth"], 7)

    def test_libfabric_echo_matrix_maps_to_endpoint_options(self):
        for base, transport, ring in (("fabric", "read-ring", (4096, 43)),
                                      ("fabric-send", "send-recv", None),
                                      ("fabric-credit", "credit-ring", (65536, 8))):
            for suffix, model in (("", "shared"), ("-local", "local")):
                for mode, completion in (("", "fd"), ("-busy", "busy-poll")):
                    name = base + suffix + mode
                    with self.subTest(flavor=name):
                        options = ["--profile", "smoke", "--flavor", name]
                        settings, (point,) = plan(*options)
                        self.assertEqual(settings["runner"], "ssh")
                        args = grid.endpoint_args(point)
                        flags = dict(zip(args[::2], args[1::2], strict=True))
                        self.assertEqual(flags["--transport"], transport)
                        self.assertEqual(flags["--completion-mode"], completion)
                        self.assertEqual(flags["--threading"], model)
                        self.assertEqual((flags.get("--ring-max-msg"), flags.get("--ring-queue-depth")),
                                         tuple(map(str, ring)) if ring else (None, None))
                        if model == "local":
                            with self.assertRaisesRegex(ValueError, f"{name} requires --threads 1"):
                                plan(*options, "--threads", "2")
                        else:
                            _, (shared,) = plan(*options, "--local", "--threads", "2")
                            self.assertEqual(shared["threading"], "shared")
                        with self.assertRaisesRegex(ValueError, "does not support grpc"):
                            plan(*options, "--workload", "grpc")

    def test_busy_streams_use_native_echo_only(self):
        names = "rdma-send-busy,rdma-credit-busy,rsocket-busy"
        _, points = plan("--profile", "smoke", "--flavor", names)
        for point, transport in zip(points, ("send-recv", "credit-ring", "rsocket"), strict=True):
            args = grid.endpoint_args(point)
            self.assertEqual(grid.binary_family(point), "rdma")
            self.assertEqual(args[args.index("--mode") + 1], "stream-echo")
            self.assertEqual(args[args.index("--transport") + 1], transport)
            self.assertEqual(args[args.index("--completion-mode") + 1], "busy-poll")
            self.assertEqual("api_version" in point, transport != "rsocket")
            for workload in ("grpc", "http1"):
                with self.assertRaisesRegex(ValueError, "does not support"):
                    plan("--workload", workload, "--flavor", point["flavor"])

    def test_default_tls_comparisons_and_http_depth(self):
        _, points = plan("--workload", "grpc,http1", "--connections", "1", "--payload", "64")
        self.assertEqual([(p["mode"], p["in_flight"]) for p in points],
                         [("tcp", 1), ("rh2", 1), ("tcp", 4), ("rh2", 4), ("tcp1", 1), ("rh1", 1)])

    def test_reject_incompatible_combinations_before_host_access(self):
        with patch.object(collect, "execute") as execute:
            for options in (["--workload", "grpc", "--flavor", "fabric"],
                            ["--workload", "http1", "--flavor", "dpdk"],
                            ["--flavor", "dpdk-both", "--threads", "3"],
                            ["--flavor", "dpdk-both", "--local"],
                            ["--flavor", "xdp", "--local"],
                            ["--flavor", "xdp", "--threads", "2", "--xdp-cores", "1"],
                            ["--flavor", "xdp-both", "--threads", "2", "--xdp-cores", "0,0"],
                            ["--flavor", "tcp", "--xdp-cores", "0"],
                            ["--flavor", "xdp", "--workload", "http1"],
                            ["--local", "--flavor", "dpdk-interrupt"],
                            ["--mana-rearm-fix", "--flavor", "tcp,dpdk"],
                            ["--workload", "http1", "--flavor", "rdma-busy"],
                            ["--workload", "http1", "--in-flight", "4"],
                            ["--flavor", "fabric-local", "--threads", "2"]):
                with self.assertRaises(ValueError):
                    cli.main(["collect", *options])
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["collect", "--dry-run"])
            execute.assert_not_called()

    def test_tcp_only_uses_no_rdma_discovery(self):
        with patch.object(local, "query") as query, patch("os.sched_getaffinity", return_value={1, 2}), \
                patch.object(Path, "read_text", side_effect=["1", "2"]):
            env = local.environment(None, 1, False)
            self.assertEqual(env["ip"], "127.0.0.1")
            query.assert_not_called()

    def test_mana_fix_requires_explicit_remote_rdma_collection(self):
            with patch.object(collect, "execute") as execute:
                for options in (["--local", "--flavor", "fabric"], ["--flavor", "tcp"]):
                    with self.assertRaisesRegex(ValueError, "SSH RDMA flavor"):
                        cli.main(["collect", "--mana-rearm-fix", *options])
                execute.assert_not_called()
                cli.main(["collect", "--flavor", "fabric"])
                self.assertNotIn("mana_rearm_fix", execute.call_args.args[1])
                cli.main(["collect", "--flavor", "fabric", "--mana-rearm-fix"])
                self.assertTrue(execute.call_args.args[1]["mana_rearm_fix"])


class SingleRunTests(unittest.TestCase):
    def test_single_load_uses_smoke_defaults_and_preserves_runner_selection(self):
        with patch.object(collect, "execute") as execute:
            for options, runner in (([], "ansible"), (["--runner", "ssh"], "ssh"), (["--local"], "local")):
                cli.main(["run", *options, "--rate", "1000", "--rust-log", "debug", "--save-logs"])
                _, settings, (point,) = execute.call_args.args
                self.assertEqual(settings["runner"], runner)
                self.assertEqual(settings["rust_log"], "debug")
                self.assertTrue(settings["save_logs"])
                self.assertEqual(settings["repeats"], 1)
                self.assertEqual([point], plan("--profile", "smoke", "--flavor", "rdma", "--rate", "1000")[1])
            cli.main(["collect"])
            self.assertEqual(execute.call_args.args[1]["runner"], "ssh")

    def test_single_load_rejects_sweeps_before_preflight(self):
        with patch.object(collect, "prepare") as prepare:
            for key, values in (("flavor", "tcp,rdma"), ("workload", "echo,http1"),
                                ("connections", "1,4"), ("rate", "100,200")):
                with self.assertRaisesRegex(ValueError, "use collect"):
                    cli.main(["run", "--preflight", "--" + key, values])
            prepare.assert_not_called()


class OfferedRateTests(unittest.TestCase):
    def test_schedule_must_have_an_issue_time_in_the_half_open_measurement_window(self):
        with patch.object(collect, "prepare") as prepare:
            for rates in ("1", "16,4"):
                with self.assertRaisesRegex(ValueError, "schedules no requests"):
                    cli.main(["collect", "--preflight", "--profile", "smoke", "--flavor", "rdma",
                              "--connections", "1,16", "--rate", rates])
            prepare.assert_not_called()
        for warmup, rate in (("0", "1"), ("1", "5"), ("4", "4")):
            _, points = plan("--profile", "smoke", "--flavor", "tcp", "--workload", "echo,http1",
                             "--connections", "16", "--rate", rate, "--warmup", warmup)
            self.assertEqual(len(points), 2)

    def test_rates_are_aggregate_and_client_only(self):
        _, points = plan("--profile", "smoke", "--workload", "echo,http1", "--flavor", "tcp,rdma",
                         "--connections", "4", "--rate", "500,1000,500")
        self.assertEqual(len(points), 8)
        self.assertEqual([(p["workload"], p["in_flight"], p["target_rps"]) for p in points[::2]],
                         [("echo", 64, 500), ("echo", 64, 1000), ("http1", 1, 500), ("http1", 1, 1000)])
        for p in points:
            self.assertNotIn("--target-rps", grid.endpoint_args(p))
            self.assertEqual(grid.client_args(p)[-2:], ["--target-rps", str(p["target_rps"])])
        _, (fabric,) = plan("--profile", "smoke", "--flavor", "fabric", "--rate", "50", "--in-flight", "4")
        self.assertEqual(fabric["in_flight"], 4)
        self.assertIn("target=50", report.exclusion(dict(point=fabric, role="client",
                                                        kind="capacity", reason="test")))

    def test_invalid_combinations_fail_before_discovery(self):
        with patch.object(collect, "prepare") as prepare:
            for flags in (["--workload", "echo,grpc"], ["--sampling", "two-stage"]):
                with self.assertRaisesRegex(ValueError, "--rate"):
                    cli.main(["collect", "--rate", "100", "--preflight", *flags])
            prepare.assert_not_called()

    def test_target_and_open_loop_metrics_are_required_before_archiving(self):
        _, (point,) = plan("--profile", "smoke", "--flavor", "tcp", "--rate", "100")
        data = dict(point, payload_bytes=64, duration_secs=3, errors=0, total_requests=300,
                    throughput_rps=100, cpu_seconds=0.3, cpu_us_per_op=1000, peak_rss_kb=1024,
                    latency_us=dict(p50=1, p99=2, p999=3))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            for changes, key in [({"target_rps": 99}, "target_rps"), ({"cpu_seconds": -1}, "cpu_seconds"),
                                 ({"latency_us": dict(p50=1, p99=2)}, "p999")]:
                collect.save(path, {**data, **changes})
                with self.assertRaisesRegex(ValueError, key):
                    report.read_sample(path, point, archived=False)

    def test_matched_cost_uses_only_in_range_repeats_including_boundaries(self):
        for rate, status in [(0.949, "unsustained"), (0.95, "matched"),
                             (1.05, "matched"), (1.051, "above target")]:
            self.assertEqual(report.rate_status(rate, 1), status)

        settings, (point,) = plan("--profile", "smoke", "--flavor", "tcp", "--rate", "100", "--repeats", "3")
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings, points=[point], revisions={}))

            def render(rates):
                for n, rate in enumerate(rates, 1):
                    collect.save(root / "results" / f"00000-{n}.json", dict(
                        point, payload_bytes=64, duration_secs=3, errors=0, total_requests=rate * 3,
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
            settings["repeats"] = 2
            collect.save(root / "plan.json", dict(settings=settings, points=[point], revisions={}))
            row, text = render([90, 110])
            self.assertEqual(row["rate_status"], "mixed misses")
            self.assertIn("| n/a | n/a |", text)

    def test_loaded_latency_keeps_missed_rate_costs_separate(self):
        settings, points = plan("--profile", "smoke", "--flavor", "tcp", "--rate", "100,200")
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings, points=points, revisions={}))
            for index, point in enumerate(points):
                collect.save(root / "results" / f"{index:05d}-1.json", dict(
                    point, payload_bytes=64, duration_secs=3, errors=0, total_requests=330,
                    throughput_rps=110, cpu_seconds=0.3, cpu_us_per_op=10, peak_rss_kb=1024,
                    latency_us=dict(p50=1, p99=2, p999=3)))
            report.generate(root)
            text = (root / "report.md").read_text()
            self.assertIn("100 | 110.00 | above target", text)
            self.assertIn("200 | 110.00 | unsustained", text)
            self.assertEqual(text.count("| 3.0 | 10.000 | 0.100 |"), 2)


class FdComparisonTests(unittest.TestCase):
    def test_pairs_all_native_workloads_and_deduplicates_transport_filters(self):
        options = ("--comparison", "fd-compare", "--profile", "smoke")
        _, points = plan(*options, "--workload", "echo,grpc,http1", "--connections", "1,2")
        self.assertEqual(len(points), 36)
        self.assertEqual({p["transport"] for p in points}, {"read-ring", "send-recv", "credit-ring"})
        for fd, shared in zip(points[::2], points[1::2]):
            self.assertEqual(fd["completion_mode"], "fd")
            self.assertEqual(dict(fd, completion_mode="shared-fd", flavor=fd["flavor"] + "-shared-fd"), shared)
        _, filtered = plan(*options, "--flavor", "rdma-send-shared-fd,rdma-send")
        self.assertEqual([p["flavor"] for p in filtered], ["rdma-send", "rdma-send-shared-fd"])
        for flags in (["--sampling", "two-stage"], ["--rate", "100"], ["--flavor", "rdma-busy"],
                      ["--flavor", "fabric"], ["--flavor", "tcp"], ["--flavor", "rsocket"]):
            with self.assertRaisesRegex(ValueError, "fd-compare"):
                plan(*options, *flags)

    def test_interleaved_repeats_and_deltas_compare_medians_not_individual_ratios(self):
        settings, points = plan("--comparison", "fd-compare", "--profile", "smoke",
                                "--flavor", "rdma-credit", "--repeats", "3")
        calls = []

        def measure(point, work):
            rate, cost = [(100, 4), (120, 1), (50, 2), (150, 3), (110, 8), (300, 5)][len(calls)]
            calls.append(point["completion_mode"])
            collect.save(work / "bench-client.json", dict(
                point, payload_bytes=64, duration_secs=3, total_requests=rate * 3, throughput_rps=rate,
                errors=0, latency_us=dict(p50=1, p99=2), cpu_us_per_op=cost, peak_rss_kb=1024))

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings, points=points, revisions={}))
            collect.run(points, settings, root, measure)
            self.assertEqual(calls, ["fd", "shared-fd"] * 3)
            collect.run(points, settings, root, self.fail)
            report.generate(root)
            self.assertIn("| +50.0% | -25.0% |", (root / "report.md").read_text())
            with (root / "summary.csv").open() as stream:
                fd, shared = csv.DictReader(stream)
            self.assertEqual(fd["throughput_vs_fd_pct"], "")
            self.assertEqual(float(shared["throughput_vs_fd_pct"]), 50)
            self.assertEqual(float(shared["cpu_us_per_op_vs_fd_pct"]), -25)
            collect.save(root / "plan.json", dict(settings=settings, points=points[:1], revisions={}))
            with self.assertRaisesRegex(ValueError, "complete FD/SharedFd"):
                report.generate(root)

    def test_mismatched_queue_settings_and_zero_cost_baseline(self):
        _, points = plan("--profile", "smoke", "--comparison", "fd-compare", "--flavor", "rdma")
        rows = [dict(throughput_rps=100, cpu_us_per_op=0), dict(throughput_rps=90, cpu_us_per_op=2)]
        report.fd_metrics(points, rows)
        self.assertIsNone(rows[1]["cpu_us_per_op_vs_fd_pct"])
        points[1]["ring_queue_depth"] -= 1
        with self.assertRaisesRegex(ValueError, "matching FD/SharedFd"):
            report.fd_metrics(points, rows)


class TwoStageTests(unittest.TestCase):
    def test_stable_ties_and_separate_workloads_without_tcp(self):
        _, points = plan("--profile", "smoke", "--sampling", "two-stage", "--repeats", "3",
                         "--workload", "grpc,http1", "--flavor", "rdma", "--connections", "1,2,4")
        self.assertEqual(grid.shortlist(points, [10, 10, 10, 1, 3, 2]), [0, 1, 4, 5])
        self.assertEqual(grid.sample_limit(points, 3), 14)
        with self.assertRaisesRegex(ValueError, "repeats"):
            plan("--profile", "smoke", "--sampling", "two-stage")

    def test_preview_accounts_for_deduplicated_controls(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            cli.main(["collect", "--dry-run", "--profile", "full", "--sampling", "two-stage"])
        self.assertIn("96 discovery points, up to 152 samples", output.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            cli.main(["collect", "--dry-run", "--profile", "full"])
        self.assertIn("96 points, 288 samples", output.getvalue())

    def test_confirm_matching_tcp_resume_and_rank_only_confirmed_medians(self):
        settings, points = plan("--profile", "smoke", "--sampling", "two-stage", "--repeats", "3",
                                "--connections", "1,2,4,8,16", "--flavor", "tcp,rdma")
        # TCP peaks at 1 and 2 connections. RDMA's discovery outlier at 4
        # falls behind both the confirmed 8-connection load and an unconfirmed one.
        rates = [100, 1, 90, 2, 20, 900, 30, 120, 40, 85]
        calls = []

        def measure(point, work):
            i = points.index(point)
            calls.append(i)
            if len(calls) == 12:
                raise RuntimeError("interrupted")
            rate = rates[i] if len(calls) <= len(points) else {5: 10, 7: 60}.get(i, rates[i])
            collect.save(work / "bench-client.json", dict(
                point, payload_bytes=64, duration_secs=3, total_requests=rate * 3, throughput_rps=rate,
                errors=0, latency_us=dict(p50=1, p99=2), cpu_us_per_op=3, peak_rss_kb=1024))

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings, points=points, revisions={}))
            with self.assertRaisesRegex(RuntimeError, "00002-2: interrupted"):
                collect.run(points, settings, root, measure)
            self.assertEqual(calls, [*range(10), 0, 2])
            selected = [0, 2, 4, 5, 6, 7]
            self.assertEqual(json.loads((root / "shortlist.json").read_text()), selected)
            collect.run(points, settings, root, measure)
            self.assertEqual(calls[12:], selected[1:] + selected)
            collect.run(points, settings, root, self.fail)
            report.generate(root)
            with (root / "summary.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([i for i, r in enumerate(rows) if r["stage"] == "confirmed"], selected)
            self.assertEqual(sum(int(r["samples"]) for r in rows), 22)
            text = (root / "report.md").read_text()
            self.assertIn("| echo | 64 | rdma | 8 | 1 | 60.0 | 3.000 | 2.0 | 2.00x |", text)
            self.assertNotIn("900.0", text)
            self.assertNotIn("85.0", text)
            collect.save(root / "shortlist.json", selected[:-1])
            with self.assertRaisesRegex(ValueError, "shortlist"):
                report.generate(root)
            with self.assertRaisesRegex(ValueError, "shortlist"):
                collect.run(points, settings, root, self.fail)


class PreflightTests(unittest.TestCase):
    def test_multi_queue_xdp_checks_each_native_role_and_keeps_controls(self):
        args = cli.parser().parse_args(["collect", "--profile", "smoke", "--flavor", "tcp,xdp,xdp-both",
                                        "--threads", "4", "--xdp-cores", "3,2,1,0", "--connections", "480,481"])
        settings, points = grid.plan(args)
        rss = {"ifname": "ens1d1", "rss-hash-key": list(range(40)), "rss-hash-function": "toeplitz",
               "rss-indirection-table": [0, 1, 2, 3] * 16,
               "rss-input-transformation": {"symmetric-xor": False, "symmetric-or-xor": False}}
        server = dict(vf="ens1d1", pci="7870:00:00.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", management_ip="10.0.1.4", peer="10.0.2.5", pmd="mana",
                      queues=4, cpus=[0, 1, 2, 3], rss=rss)
        client = dict(server, ip=server["peer"], peer=server["ip"], queues=8,
                      rss={**rss, "rss-hash-key": list(range(1, 41)), "rss-indirection-table": list(range(8)) * 16})
        hosts = {"vm1": dict(cores=4, xdp=server), "vm2": dict(cores=4, xdp=client)}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts):
            _, eligible, excluded = collect.prepare(args, settings, points)
        self.assertEqual([p["flavor"] for p in eligible], ["tcp", "xdp", "xdp-both", "tcp"])
        self.assertEqual([e["kind"] for e in excluded], ["capacity", "capacity"])
        tcp, kernel, native, _ = eligible
        self.assertNotIn("xdp_cores", tcp)
        self.assertNotIn("client_xdp_rss", kernel)
        self.assertEqual(native["xdp_cores"], "3,2,1,0")
        for role, device in (("server", server), ("client", client)):
            cmd = collect.ssh_runner.endpoint_args(native, role, "10.0.2.4:50051", None, "info")
            self.assertEqual(cmd[cmd.index("--queues") + 1], "4")
            self.assertEqual(cmd[cmd.index("--cores") + 1], "3,2,1,0")
            self.assertEqual(json.loads(cmd[cmd.index("--mana-rss") + 1]), device["rss"])
        with patch.dict(hosts["vm1"], cores=3):
            _, skipped = preflight.partition(eligible, hosts, False)
            self.assertEqual([s["kind"] for s in skipped], ["capacity", "capacity"])
        for change in (dict(queues=2), dict(queues=4), dict(cpus=[0]),
                       dict(rss={**client["rss"], "rss-indirection-table": list(range(8)) * 3}),
                       dict(rss={**client["rss"], "rss-indirection-table": list(range(4))}),
                       dict(rss={**client["rss"], "rss-hash-function": "xor"}),
                       dict(rss={**client["rss"], "rss-hash-key": [0] * 39}),
                       dict(rss={**client["rss"], "rss-input-transformation": {"symmetric-xor": True}})):
            with self.subTest(change=change), patch.dict(client, change):
                allowed, (skip,) = preflight.partition(eligible, hosts, False)
                self.assertEqual(skip["role"], "client")
                self.assertEqual([p["flavor"] for p in allowed], ["tcp", "xdp", "tcp"])

    def test_xdp_roles_and_socket_budget_preserve_tcp_controls(self):
        args = cli.parser().parse_args(["collect", "--profile", "smoke", "--flavor", "tcp,xdp,xdp-both",
                                        "--connections", "120,121"])
        settings, points = grid.plan(args)
        server = dict(vf="ens1d1", pci="7870:00:00.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", management_ip="10.0.1.4", peer="10.0.2.5", pmd="mana")
        client = dict(server, vf="ens2d1", ip=server["peer"], peer=server["ip"], management_ip="10.0.1.5")
        hosts = {"vm1": {"xdp": server}, "vm2": {"xdp": client}}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts) as discover:
            _, eligible, excluded = collect.prepare(args, settings, points)
        discover.assert_called_once_with(args.inventory, ["rdma", "xdp"], ["rdma", "xdp"], False, False)
        self.assertEqual([p["flavor"] for p in eligible], ["tcp", "xdp", "xdp-both", "tcp"])
        self.assertEqual([s["kind"] for s in excluded], ["capacity", "capacity"])
        self.assertNotIn("client_xdp_vf", eligible[1])
        self.assertEqual(eligible[2]["client_xdp_vf"], client["vf"])
        with patch.dict(client, pmd="mlx5"):
            allowed, (skip,) = preflight.partition(eligible, hosts, False)
            self.assertEqual(skip["role"], "client")
            self.assertEqual([p["flavor"] for p in allowed], ["tcp", "xdp", "tcp"])

    def test_dpdk_only_probes_data_nics_and_excludes_insufficient_server_capacity(self):
        args = cli.parser().parse_args(["collect", "--profile", "smoke", "--threads", "2",
                                        "--flavor", "tcp,dpdk,dpdk-interrupt,dpdk-adaptive"])
        settings, points = grid.plan(args)
        device = dict(interface="eth1", pci="c001:00:02.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", cpus=[1, 4], queues=2, required_pages=512, free_pages=512,
                      management_ip="10.0.1.4", peer="10.0.2.5", pmd="mlx5")
        hosts = {"vm1": {"dpdk": device}, "vm2": {}}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts) as discover:
            _, eligible, excluded = collect.prepare(args, settings, points)
            discover.assert_called_once_with(args.inventory, ["dpdk", "rdma"], ["rdma"], False, False)
        self.assertFalse(excluded)
        tcp, *dpdk = eligible
        self.assertEqual([p["poll_mode"] for p in dpdk], ["busy", "interrupt", "adaptive"])
        for point in dpdk:
            self.assertEqual(point["dpdk_cores"], "1,4")
            self.assertEqual(grid.endpoint_args(point), grid.endpoint_args(tcp))
        for change in (dict(queues=1), dict(cpus=[1]), dict(free_pages=511)):
            with self.subTest(change=change), patch.dict(device, change):
                allowed, skips = preflight.partition(points, hosts, False)
                self.assertEqual(allowed, [tcp])
                self.assertEqual([s["role"] for s in skips], ["server"] * 3)

    def test_dpdk_both_checks_client_resources_without_excluding_kernel_client(self):
        args = cli.parser().parse_args(["collect", "--profile", "smoke", "--flavor", "dpdk,dpdk-both"])
        settings, points = grid.plan(args)
        server = dict(interface="eth1", pci="0000:00:02.0", ip="10.0.2.4", mac="00:0d:3a:01:02:03",
                      gateway="10.0.2.1", cpus=[1], queues=1, required_pages=512, free_pages=512,
                      management_ip="10.0.1.4", peer="10.0.2.5", pmd="mana")
        client = dict(server, ip=server["peer"], peer=server["ip"], mac="00:0d:3a:01:02:04",
                      management_ip="10.0.1.5", cpus=[3], free_pages=0)
        hosts = {"vm1": {"dpdk": server}, "vm2": {"dpdk": client}}
        with patch.object(collect.ssh_runner, "discover", return_value=hosts) as discover:
            _, (control,), (excluded,) = collect.prepare(args, settings, points)
        discover.assert_called_once_with(args.inventory, ["dpdk"], ["dpdk", "rdma"], False, False)
        self.assertEqual(control["flavor"], "dpdk")
        self.assertNotIn("client_dpdk_ip", control)
        self.assertEqual(excluded["role"], "client")
        self.assertIn("hugepages", excluded["reason"])
        self.assertEqual(excluded["point"]["client_dpdk_cores"], "3")

    def test_mana_only_allows_busy_queues_and_keeps_tcp_controls(self):
        device = dict(interface="eth1", pmd="mana", version="25.11.3", cpus=[0, 1], queues=2,
                      required_pages=1024, free_pages=1024)
        client = device.copy()
        hosts = {"vm1": {"dpdk": device}, "vm2": {"dpdk": client}}
        _, points = plan("--profile", "smoke", "--flavor", "tcp,dpdk,dpdk-interrupt,dpdk-adaptive")
        eligible, excluded = preflight.partition(points, hosts, False)
        self.assertEqual([p["flavor"] for p in eligible], ["tcp", "dpdk"])
        self.assertEqual([s["point"]["flavor"] for s in excluded], ["dpdk-interrupt", "dpdk-adaptive"])
        for item in excluded:
            self.assertIn("RX interrupts", item["reason"])
        _, points = plan("--profile", "smoke", "--flavor", "tcp,dpdk,dpdk-both", "--threads", "2")
        self.assertEqual(preflight.partition(points, hosts, False), (points, []))
        for change in (dict(pmd="mlx5"), dict(version="25.11.2"), dict(queues=1)):
            with self.subTest(change=change), patch.dict(client, change):
                eligible, (skip,) = preflight.partition(points, hosts, False)
                self.assertEqual(eligible, points[:2])
                self.assertEqual(skip["role"], "client")
        with patch.dict(device, version="25.11.2"):
            eligible, skipped = preflight.partition(points, hosts, False)
            self.assertEqual(eligible, points[:1])
            self.assertEqual([s["role"] for s in skipped], ["server", "server"])

    def test_mana_queue_counts_follow_endpoint_capacity(self):
        server = dict(interface="eth1", pmd="mana", version="25.11.3", cpus=list(range(8)), queues=8,
                      required_pages=1024, free_pages=1024)
        client = server.copy()
        hosts = {"vm1": {"dpdk": server}, "vm2": {"dpdk": client}}
        for threads in ("4", "8"):
            _, points = plan("--profile", "smoke", "--flavor", "dpdk,dpdk-both", "--threads", threads)
            self.assertEqual(preflight.partition(points, hosts, False), (points, []))
            with patch.dict(client, queues=2):
                eligible, (skip,) = preflight.partition(points, hosts, False)
                self.assertEqual(eligible, points[:1])
                self.assertEqual(skip["role"], "client")
                self.assertIn(f"queues: need {threads}, limit 2", skip["reason"])
        _, points = plan("--profile", "smoke", "--flavor", "dpdk", "--threads", "3")
        eligible, (skip,) = preflight.partition(points, hosts, False)
        self.assertFalse(eligible)
        self.assertIn("power of two", skip["reason"])
        with patch.dict(server, pmd="mlx5"):
            self.assertEqual(preflight.partition(points, hosts, False), (points, []))

    def setUp(self):
        self.hosts = {}
        for name in ("vm1", "vm2"):
            caps = dict(max_qp=256, max_cq=1024, max_cqe=2048, max_qp_wr=2048,
                        max_mr=8192, max_mr_size=2**32, max_qp_init_rd_atom=16, max_qp_rd_atom=64)
            self.hosts[name] = dict(limits=dict(device="nic", devices={"nic": caps}, memlock_bytes=-1))

    def test_bound_server_address_selects_active_network_device_not_first_adapter(self):
        address = "192.0.2.1"
        devices = [{"ifname": "rdma0", "state": "ACTIVE"},
                   {"ifname": "roce0", "netdev": "eth0", "state": "ACTIVE"}]
        limits = self.hosts["vm1"]["limits"]["devices"]["nic"]
        outputs = [json.dumps(devices), json.dumps([dict(type="local", dev="lo", dst=address)]),
                   json.dumps([dict(ifname="eth0", addr_info=[dict(local=address)])]),
                   "\n".join(f"{k}: {v}" for k, v in limits.items())]
        with patch.object(probe.subprocess, "check_output", side_effect=outputs) as query:
            result = probe.discover(address, False)
        self.assertEqual(result["device"], "roce0")
        self.assertEqual(result["devices"], {"roce0": limits})
        self.assertEqual(query.call_args.args[0][-1], "roce0")

    def test_shared_cq_boundaries_do_not_reject_dedicated_fd(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma,rdma-shared-fd,rdma-busy",
                         "--connections", "22,23,45,46")
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertEqual([(e["point"]["flavor"], e["point"]["connections"]) for e in excluded],
                         [("rdma-busy", 23), ("rdma-busy", 45),
                          ("rdma-shared-fd", 46), ("rdma-busy", 46)])
        self.assertEqual(len(allowed), 8)
        self.assertIn("need 2070, limit 2048", excluded[2]["reason"])

    def test_fd_comparison_excludes_only_the_incomplete_pair(self):
        args = cli.parser().parse_args(["collect", "--comparison", "fd-compare", "--profile", "smoke",
                                        "--connections", "46"])
        settings, points = grid.plan(args)
        with patch.object(collect.ssh_runner, "discover", return_value=self.hosts):
            _, allowed, excluded = collect.prepare(args, settings, points)
        self.assertEqual(allowed, points[2:])
        self.assertEqual([item["point"] for item in excluded], points[:2])
        self.assertEqual([item["kind"] for item in excluded], ["pair", "capacity"])
        self.assertIn("matching rdma-shared-fd excluded", excluded[0]["reason"])

    def test_adaptive_http1_uses_effective_pipeline_for_paired_cq_admission(self):
        args = ("--profile", "smoke", "--workload", "http1", "--connections", "64",
                "--comparison", "fd-compare", "--flavor", "rdma", "--payload", "64,8192")
        _, defaults = plan(*args)
        self.assertFalse(preflight.partition(defaults, self.hosts, False, paired=True)[0])
        _, adaptive = plan(*args, "--native-ring-sizing", "adaptive")
        self.assertEqual(preflight.partition(adaptive, self.hosts, False, paired=True), (adaptive, []))
        for point in adaptive:
            args = grid.endpoint_args(point)
            self.assertEqual(args[args.index("--ring-max-msg") + 1], "4096" if point["payload"] == 64 else "9216")
            self.assertEqual(args[args.index("--ring-queue-depth") + 1], "16")

    def test_libfabric_read_ring_counts_registered_notification_sample_and_write_slots(self):
        info = dict(tx=128, rx=128, threading="FI_THREAD_SAFE", max_msg_size=65536, cq_data_size=4,
                    order=["FI_ORDER_SAS", "FI_ORDER_WAW", "FI_ORDER_WAS", "FI_ORDER_SAW"],
                    caps=["FI_RMA", "FI_READ", "FI_WRITE", "FI_REMOTE_READ", "FI_REMOTE_WRITE"],
                    protocol="FI_PROTO_RDMA_CM_IB_RC", max_order_waw_size=65536, posted=True,
                    mr_mode=["FI_MR_VIRT_ADDR", "FI_MR_LOCAL"])
        for host in self.hosts.values():
            host["limits"]["devices"]["nic"]["fabric"] = info
        _, points = plan("--profile", "smoke", "--flavor", "fabric-busy", "--connections", "1,170,171,192")
        for point in points:
            point.update(server_device="nic", client_device="nic")
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, points[:2])
        self.assertIn("max_mr: need 9216, limit 8192", excluded[-1]["reason"])
        client = self.hosts["vm2"]["limits"]
        client["memlock_bytes"] = 65536 + 8 + 44 + 4 + 4096
        self.assertEqual(preflight.partition(points[:1], self.hosts, False), (points[:1], []))
        client["memlock_bytes"] -= 1
        self.assertIn("memlock", preflight.partition(points[:1], self.hosts, False)[1][0]["reason"])
        info["mr_mode"].remove("FI_MR_LOCAL")
        self.assertEqual(preflight.partition(points[:1], self.hosts, False), (points[:1], []))

    def test_client_headroom_and_registered_memory_are_per_endpoint(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma-send,tcp", "--in-flight", "4")
        client = self.hosts["vm2"]["limits"]
        client["devices"]["nic"]["max_qp_wr"] = 10
        allowed, (skip,) = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, [points[1]])
        self.assertEqual(skip["role"], "client")
        self.assertIn("max_qp_wr: need 11", skip["reason"])
        client["devices"]["nic"]["max_qp_wr"] = 11
        client["memlock_bytes"] = 16 * 64
        self.assertEqual(preflight.partition(points, self.hosts, False), (points, []))
        client["memlock_bytes"] -= 1
        self.assertIn("memlock", preflight.partition(points, self.hosts, False)[1][0]["reason"])

    def test_local_device_is_shared_by_both_processes(self):
        _, points = plan("--profile", "smoke", "--flavor", "rdma", "--connections", "128,129")
        allowed, (skip,) = preflight.partition(points, self.hosts["vm1"], True)
        self.assertEqual(allowed, points[:1])
        self.assertIn("max_qp: need 258", skip["reason"])

    def test_mana_backport_only_removes_the_fd_exclusion(self):
        _, points = plan("--profile", "smoke", "--flavor", "rsocket,fabric-send,fabric-send-busy")
        for point in points[1:]:
            point.update(server_device="nic", client_device="nic")
        for host in self.hosts.values():
            host.update(rdma={"nic": dict(driver="mana")}, ibverbs_providers="61.0-2ubuntu3",
                        mana=dict(file="libmana-rdmav59.so"))
            host["limits"]["devices"]["nic"]["fabric"] = dict(
                tx=384, rx=384, order=["FI_ORDER_SAS"], max_msg_size=65536,
                threading="FI_THREAD_SAFE", mr_mode=["FI_MR_LOCAL"])
        allowed, excluded = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, points[2:])
        self.assertEqual([e["kind"] for e in excluded], ["compatibility", "compatibility"])
        for host in self.hosts.values():
            host["mana"]["file"] = "libmana-2e9811b6-rdmav59.so"
        allowed, (skip,) = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, points[1:])
        self.assertIn("rsocket", skip["reason"])

    def test_libfabric_domain_and_queue_depth_apply_to_the_selected_host(self):
        info = probe.fabric_limits("""fi_info:
    caps: [ FI_RMA, FI_READ, FI_WRITE, FI_REMOTE_READ, FI_REMOTE_WRITE ]
    mode: [ FI_RX_CQ_DATA, FI_LOCAL_MR ]
    fi_tx_attr:
        msg_order: [ FI_ORDER_SAS, FI_ORDER_WAW, FI_ORDER_WAS, FI_ORDER_SAW ]
        size: 45
    fi_rx_attr:
        mode: [ ]
        msg_order: [ FI_ORDER_SAS, FI_ORDER_WAW, FI_ORDER_WAS, FI_ORDER_SAW ]
        size: 45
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
        _, points = plan("--profile", "smoke", "--flavor", "fabric,fabric-credit")
        for point in points:
            point.update(server_device="nic", client_device="other")
        server = self.hosts["vm1"]["limits"]["devices"]["nic"]
        server["fabric"] = info
        self.hosts["vm2"]["limits"]["devices"]["other"] = dict(server, fabric=dict(info, rx=44))
        allowed, (skip,) = preflight.partition(points, self.hosts, False)
        self.assertEqual(allowed, points[1:])
        self.assertEqual(skip["role"], "client")
        self.assertIn("need 45, limit 44", skip["reason"])
        info["cq_data_size"] = 2
        self.assertEqual(preflight.partition(points, self.hosts, False)[0], [])

    def test_all_excluded_never_launches_and_preserves_report(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(collect, "revision", return_value="test"), \
                patch.object(collect.ssh_runner, "discover", return_value=self.hosts), \
                patch.object(collect.ssh_runner, "launcher") as launch:
            with self.assertRaisesRegex(ValueError, "all requested points excluded"):
                cli.main(["collect", "--output", tmp, "--profile", "smoke",
                          "--flavor", "rdma-shared-fd", "--connections", "64"])
            launch.assert_not_called()
            directory, = Path(tmp).iterdir()
            archive = json.loads((directory / "plan.json").read_text())
            self.assertEqual(archive["points"], [])
            self.assertEqual(archive["exclusions"][0]["point"]["connections"], 64)
            self.assertIn("need 2880, limit 2048", (directory / "report.md").read_text())
            self.assertEqual(len((directory / "summary.csv").read_text().splitlines()), 1)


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
        collect.save(root / "plan.json", dict(settings=settings, points=points, revisions={"net-bench": name}))
        collect.save(root / "environment.json", dict(server_cpus=[1], client_cpus=[2], sha256={
            "rdma-bench-client": name, "rdma-bench-server": name}))
        rates = {count: iter(values) for count, values in measurements.items()}

        def measure(point, work):
            rate = next(rates[point["connections"]])
            collect.save(work / "bench-client.json", dict(
                point, payload_bytes=64, duration_secs=3, errors=0, total_requests=rate * 3,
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

    def test_two_stage_only_compares_the_confirmation_intersection(self):
        baseline = self.archive("before", {1: [300, 300], 2: [200, 200], 3: [100, 100]}, "--sampling", "two-stage")
        current = self.archive("after", {1: [100, 100], 2: [200, 200], 3: [300, 300]}, "--sampling", "two-stage")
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
    def test_rxe_changes_match_native_mode_and_load_and_total_the_counters(self):
        settings, points = plan("--local", "--profile", "smoke", "--repeats", "3",
                                "--flavor", "fabric-credit-local-busy,rdma-credit,rdma-credit-busy,"
                                "fabric-send-local,tcp", "--connections", "1,2")
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            (root / "results").mkdir()
            collect.save(root / "plan.json", dict(settings=settings, points=points, revisions={}))
            for index, point in enumerate(points):
                base = (125, 200, 100, 50, 80, 125, 200, 250, 50, 80)[index]
                for n, offset in enumerate((0, -10, 1000), 1):
                    data = dict(point, payload_bytes=64, duration_secs=3, errors=0, total_requests=30,
                                throughput_rps=base + offset, latency_us=dict(p50=2, p99=3, max=10 + n),
                                cpu_us_per_op=4, peak_rss_kb=2048)
                    if point["backend"] != "tcp":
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
        settings, points = plan("--profile", "smoke", "--flavor", "fabric,fabric-local",
                                "--payload", "64,8192", "--repeats", "3")
        settings["split_networks"] = True
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            directory = Path(tmp)
            (directory / "results").mkdir()
            collect.save(directory / "plan.json", dict(settings=settings, points=points, revisions={}))
            for index, point in enumerate(points):
                for n, rate in enumerate((300, 10, 20), 1):
                    data = dict(point, payload_bytes=point["payload"], duration_secs=point["duration"],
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
            self.assertEqual(markdown.count("| fabric-local |"), 2)
            cli.main(["report", tmp])
            self.assertEqual((directory / "report.md").read_text(), markdown)
            collect.save(path, {**json.loads(path.read_text()), "threading": "shared"})
            with self.assertRaisesRegex(ValueError, "threading"):
                report.generate(directory)

    def test_failed_or_wrong_binary_never_becomes_a_sample(self):
        settings, (point,) = plan("--profile", "smoke", "--flavor", "fabric")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "results").mkdir()

            def measure(p, work):
                collect.save(work / "bench-client.json", dict(p, threading="local", errors=0,
                             payload_bytes=p["payload"], duration_secs=p["duration"]))

            with self.assertRaisesRegex(RuntimeError, "threading"):
                collect.run([point], settings, root, measure)
            self.assertFalse(list((root / "results").iterdir()))
            self.assertEqual(len(list(root.glob("failures/*/bench-client.json"))), 1)
