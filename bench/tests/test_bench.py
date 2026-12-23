import contextlib
import csv
import io
import json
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
import report


def plan(*args):
    return grid.plan(cli.parser().parse_args(["collect", *args]))


class FlavorTests(unittest.TestCase):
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

    def test_fabric_send_busy_is_a_separate_non_ring_experiment(self):
        _, points = plan("--profile", "smoke", "--flavor", "fabric-send,fabric-send-busy")
        fd, busy = (grid.endpoint_args(p) for p in points)
        self.assertEqual(fd[fd.index("--completion-mode") + 1], "fd")
        self.assertEqual(busy[busy.index("--completion-mode") + 1], "busy-poll")
        self.assertEqual(busy[busy.index("--transport") + 1], "send-recv")
        self.assertNotIn("--ring-queue-depth", busy)
        with self.assertRaisesRegex(ValueError, "does not support grpc"):
            plan("--workload", "grpc", "--flavor", "fabric-send-busy")

    def test_default_tls_comparisons_and_http_depth(self):
        _, points = plan("--workload", "grpc,http1", "--connections", "1", "--payload", "64")
        self.assertEqual([(p["mode"], p["in_flight"]) for p in points],
                         [("tcp", 1), ("rh2", 1), ("tcp", 4), ("rh2", 4), ("tcp1", 1), ("rh1", 1)])

    def test_reject_incompatible_combinations_before_host_access(self):
        with patch.object(collect, "execute") as execute:
            for options in (["--workload", "grpc", "--flavor", "fabric"],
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


class ArchiveTests(unittest.TestCase):
    def test_regeneration_groups_matched_loads_and_rejects_mislabeled_results(self):
        settings, points = plan("--profile", "smoke", "--flavor", "fabric,fabric-local",
                                "--payload", "64,8192", "--repeats", "3")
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
