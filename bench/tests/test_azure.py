from contextlib import ExitStack, nullcontext, redirect_stderr
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dpdk_handoff
import host_probe
import nic_probe
import xdp_handoff
from infra.azure import inventory


class AzureInventoryTests(unittest.TestCase):
    def setUp(self):
        self.group = "/subscriptions/test/resourceGroups/pair"
        self.machines = [dict(name=f"test-vm-{i}", region="uksouth", zones=None, ppg=None) for i in (1, 0)]
        self.nics = {}
        for i in range(2):
            self.nics[f"test-nic-{i}"] = dict(
                enableGuestRdma=True, enableAcceleratedNetworking=True,
                virtualMachine={"id": f"{self.group}/providers/Microsoft.Compute/virtualMachines/test-vm-{i}"},
                ipConfigurations=[{"properties": {
                    "privateIPAddress": f"10.0.1.{5 - i}", "publicIPAddress": {"id": f"pip-{i}"}
                }}])

    def query(self, *args):
        if args[0] == "group":
            return self.group
        if args[0] == "vm":
            return self.machines
        if args[0] == "rest":
            url = args[args.index("--url") + 1]
            name = url.split("?")[0].split("/")[-1]
            return {"properties": self.nics[name]}
        public = args[args.index("--ids") + 1]
        return {"pip-0": "192.0.2.20", "pip-1": "192.0.2.10"}[public]

    def resolve(self, profile="rdma"):
        with patch.object(inventory, "az", side_effect=self.query):
            return inventory.inventory("pair", "test", "login", Path("/keys/test"), profile)["vms"]["hosts"]

    def test_regional_and_cross_zone_placement_follow_vm_names(self):
        with patch.object(inventory, "az", side_effect=self.query):
            self.assertEqual(inventory.placement("pair", "test"), dict(
                region="uksouth", topology="regional", server_zone=None, client_zone=None, ppg_alignment=None))
            self.machines[0]["zones"] = ["2"]
            with self.assertRaisesRegex(ValueError, "two zonal"):
                inventory.placement("pair", "test")
            self.machines[1]["zones"] = ["3"]
            pair = inventory.inventory("pair", "test", "login", Path("/keys/test"))
            self.assertEqual(pair["vms"]["vars"]["azure_placement"], dict(
                region="uksouth", topology="cross-zone", server_zone="3", client_zone="2", ppg_alignment=None))

    def test_same_zone_requires_one_aligned_group(self):
        for vm in self.machines:
            vm["zones"] = ["1"]
        with patch.object(inventory, "az", side_effect=self.query):
            with self.assertRaisesRegex(ValueError, "share one PPG"):
                inventory.placement("pair", "test")
            self.machines[0]["ppg"] = "/id/a"
            self.machines[1]["ppg"] = "/id/b"
            with self.assertRaisesRegex(ValueError, "share one PPG"):
                inventory.placement("pair", "test")
        self.machines[1]["ppg"] = "/ID/A"
        for status in (None, {"code": "Unknown"}, {"code": "NotAligned"}):
            with patch.object(inventory, "az", side_effect=[self.machines, {"colocationStatus": status}]), \
                    self.assertRaisesRegex(ValueError, "not confirmed aligned"):
                inventory.placement("pair", "test")
        for zone, topology in ((["1"], "same-zone"), (None, "regional")):
            for vm in self.machines:
                vm["zones"] = zone
            with patch.object(inventory, "az", side_effect=[
                    self.machines, {"colocationStatus": {"code": "ColocationStatus/Aligned"}}]) as query:
                pair = inventory.placement("pair", "test")
                self.assertEqual((pair["topology"], pair["ppg_alignment"]), (topology, "Aligned"))
                self.assertIn("--include-colocation-status", query.call_args.args)

    def dual_nics(self, rdma=False):
        for i in range(2):
            primary = self.nics[f"test-nic-{i}"]
            primary.update(primary=True, enableGuestRdma=rdma)
            self.nics[f"test-data-nic-{i}"] = dict(
                primary=False, virtualMachine=primary["virtualMachine"],
                enableAcceleratedNetworking=True, enableGuestRdma=False,
                macAddress=f"00-0D-3A-01-02-0{i}",
                ipConfigurations=[{"properties": {"privateIPAddress": f"10.0.2.{4 + i}"}}])

    def test_combined_keeps_rdma_on_port_one_and_dpdk_on_private_secondary(self):
        self.dual_nics()
        server = self.resolve("dpdk")["vm1"]
        self.assertEqual(server, dict(vm_name="test-vm-0", ansible_host="192.0.2.20",
                                      management_ip="10.0.1.5", data_ip="10.0.2.4",
                                      data_mac="00:0d:3a:01:02:00"))
        with self.assertRaisesRegex(ValueError, "enableGuestRdma"):
            self.resolve("combined")
        self.dual_nics(rdma=True)
        self.assertEqual(self.resolve("combined")["vm1"], dict(server, rdma_ip="10.0.1.5"))
        with patch.dict(self.nics["test-data-nic-0"], enableGuestRdma=True):
            self.assertEqual(self.resolve("combined")["vm1"], dict(server, rdma_ip="10.0.1.5"))

    def test_rejects_unsafe_data_nics(self):
        self.dual_nics()
        nic = self.nics["test-data-nic-1"]
        for change in (dict(primary=True), dict(virtualMachine=None), dict(enableAcceleratedNetworking=False),
                       dict(macAddress=None), dict(macAddress="00-0D-3A-01-02-00")):
            with self.subTest(change=change), patch.dict(nic, change), self.assertRaises(ValueError):
                self.resolve("dpdk")
        config = nic["ipConfigurations"][0]["properties"]
        for change in (dict(publicIPAddress={"id": "pip-1"}), dict(privateIPAddress="10.0.1.5")):
            with patch.dict(config, change), self.assertRaises(ValueError):
                self.resolve("dpdk")

    def test_roles_follow_attachments_not_address_order(self):
        self.assertEqual(self.resolve(), {
            "vm1": dict(vm_name="test-vm-0", ansible_host="192.0.2.20", rdma_ip="10.0.1.5"),
            "vm2": dict(vm_name="test-vm-1", ansible_host="192.0.2.10", rdma_ip="10.0.1.4"),
        })

    def test_rejects_detached_swapped_or_disabled_client_nic(self):
        client = self.nics["test-nic-1"]
        for change in (dict(virtualMachine=None), dict(virtualMachine=self.nics["test-nic-0"]["virtualMachine"]),
                       dict(enableGuestRdma=False), dict(enableAcceleratedNetworking=False)):
            with patch.dict(client, change), self.assertRaisesRegex(ValueError, "test-nic-1"):
                self.resolve()

    def test_rejects_ambiguous_missing_or_duplicate_addresses(self):
        configs = self.nics["test-nic-1"]["ipConfigurations"]
        with patch.dict(self.nics["test-nic-1"], ipConfigurations=configs * 2), \
                self.assertRaisesRegex(ValueError, "one IP configuration"):
            self.resolve()
        for change in (dict(publicIPAddress=None), dict(privateIPAddress=None),
                       dict(privateIPAddress="10.0.1.5"), dict(publicIPAddress={"id": "pip-0"})):
            with patch.dict(configs[0]["properties"], change), self.assertRaises(ValueError):
                self.resolve()


class HostProbeTests(unittest.TestCase):
    def test_cpu_quota_honors_ancestor_limit_and_rounds_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "parent/child").mkdir(parents=True)
            (root / "membership").write_text("0::/parent/child\n")
            (root / "cpu.max").write_text("max 100000\n")
            (root / "parent/cpu.max").write_text("350000 100000\n")
            (root / "parent/child/cpu.max").write_text("600000 100000\n")
            self.assertEqual(host_probe.cpu_quota(root, root / "membership"), 3)

    def test_icmp_baseline_uses_median_and_rejects_missing_replies(self):
        output = "".join(f"icmp_seq={i} ttl=64 time={ms} ms\n"
                         for i, ms in enumerate(["0.141", "0.033", "0.051", "0.040", "3.210"], 1))
        with patch.object(subprocess, "check_output", side_effect=[output, output.split("\n", 1)[1]]):
            self.assertEqual(host_probe.network_rtt_us("10.0.1.4"), 51)
            with self.assertRaisesRegex(ValueError, "five timed ICMP replies"):
                host_probe.network_rtt_us("10.0.1.4")

    def test_combined_probe_distinguishes_physical_cores_and_logical_affinity(self):
        cpus = {1, 2, 3, 4}
        physical, nodes = host_probe.topology(cpus, "# CPU,Core,Socket,Node\n"
                                              "0,0,0,0\n1,0,0,0\n2,1,0,0\n3,1,0,0\n4,0,1,1\n5,0,2,2")
        self.assertEqual((physical, nodes), ([1, 2, 4], 2))
        path = dict(vf="ens1d1", rss={"rss-indirection-table": [0, 1]})
        with patch.object(subprocess, "check_output", return_value="25.11.3\n"), \
                patch.object(host_probe.os.path, "ismount", return_value=True), \
                patch.object(Path, "read_text", return_value="1024\n"):
            facts = host_probe.data_nics(["xdp", "dpdk"], path, cpus, physical, "512")
        self.assertEqual(facts["xdp"], dict(path, cpus=[1, 2, 3, 4]))
        self.assertEqual(facts["dpdk"], dict(vf="ens1d1", cpus=[1, 2, 4], version="25.11.3",
                                             required_pages=512, free_pages=1024))

    def test_only_affected_mana_packages_require_private_libraries(self):
        with patch.object(subprocess, "check_output", return_value="61.0-2ubuntu3") as query:
            self.assertFalse(host_probe.needs_mana_libraries(host_probe.mana_packages({"rxe0": {"driver": "rdma_rxe"}})))
            self.assertFalse(host_probe.needs_mana_libraries(dict(ibverbs_providers="other")))
            query.assert_not_called()
            packages = dict(ibverbs_providers="61.0-2ubuntu3", libibverbs="61.0-2ubuntu3")
            self.assertTrue(host_probe.needs_mana_libraries(packages))
            with self.assertRaisesRegex(ValueError, "matching Ubuntu"):
                host_probe.needs_mana_libraries(dict(packages, libibverbs="other"))

    def test_only_verified_deployment_activates_mana_libraries(self):
        devices = {"nic": {"driver": "mana"}}
        packages = dict(ibverbs_providers="61.0-2ubuntu3", libibverbs="61.0-2ubuntu3")
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.dict(host_probe.os.environ, RDMAV_DRIVERS="", IBV_DRIVERS=""), \
                patch.object(host_probe, "mana_packages", return_value=packages.copy()), \
                patch.object(subprocess, "check_output", return_value="61.0-2ubuntu3"):
            directory = Path(tmp) / "bin"
            library = directory / "mana-rsocket/librdmacm.so.1"
            library.parent.mkdir(parents=True)
            library.write_bytes(b"patched")
            provider = directory / host_probe.MANA_PROVIDER
            provider.write_bytes(b"backport")
            info = dict(file=provider.name, sha256=host_probe.digest(provider),
                        rsocket_sha256=host_probe.digest(library))
            self.assertNotEqual(host_probe.mana_provider(devices, "client").get("mana"), info)
            manifest = directory / "mana-libraries.json"
            for key in ("sha256", "rsocket_sha256"):
                manifest.write_text(json.dumps({**info, key: "changed"}))
                with self.assertRaisesRegex(ValueError, "deployment manifest"):
                    host_probe.mana_provider(devices, "client")
            manifest.write_text(json.dumps(info))
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "nic", "")), \
                    patch.object(subprocess, "check_output", side_effect=[
                        "61.0-2ubuntu3", f"librdmacm.so.1 => {library} (0x123)", "rsocket"]):
                self.assertEqual(host_probe.mana_provider(devices, "client")["mana"], info)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "nic", "")), \
                    patch.object(subprocess, "check_output", side_effect=[
                        "61.0-2ubuntu3", f"librdmacm.so.1 => {library} (0x123)", "rrsocket"]), \
                    self.assertRaisesRegex(ValueError, "lacks rsocket support"):
                host_probe.mana_provider(devices, "client")
            library.unlink()
            with self.assertRaisesRegex(ValueError, "Incomplete MANA"):
                host_probe.mana_provider(devices, "client")


class NicProbeTests(unittest.TestCase):
    def handoff(self, default="eth0", *, compact=False):
        stack = ExitStack()
        self.addCleanup(stack.close)
        lock = stack.enter_context(tempfile.TemporaryFile())
        stack.enter_context(patch.object(nic_probe, "open", return_value=lock, create=True))
        device = dict(interface="eth1", vf="ens1d1", pmd="mana", pci="7870:00:00.0")
        stack.enter_context(patch.object(nic_probe, "probe", return_value=device))
        stack.enter_context(patch.object(dpdk_handoff, "netvsc_channel", return_value=nullcontext("test-guid")))
        stack.enter_context(patch.object(Path, "read_text", return_value="0x1003"))
        stack.enter_context(patch.object(Path, "exists", return_value=True))
        stack.enter_context(patch.object(subprocess, "run"))
        stack.enter_context(patch.object(subprocess, "check_output", side_effect=[
            '[{"dev":"' + default + '"}]', '[{"dev":"eth1","prefsrc":"10.0.2.4"}]']))
        link = stack.enter_context(patch.object(dpdk_handoff, "link"))
        args = ["--bind", "10.0.2.4:50051", "--mac", "00:0d:3a:01:02:03", "--pci", device["pci"]]
        return dpdk_handoff.handoff("10.0.1.4", "10.0.2.5", args, compact), link

    def test_dpdk_compacts_once_before_handoff_and_warns_below_threshold(self):
        handoff, link = self.handoff(compact=True)
        blocks = ("Node 0, zone DMA 0 0 0 0 0 0 0 0 0 0 2\n"
                  "Node 0, zone DMA32 0 0 0 0 0 0 0 0 0 10 1\n"
                  "Node 0, zone Normal 0 0 0 0 0 0 0 0 0 81 0\n")
        with patch.object(dpdk_handoff, "BUDDYINFO") as info, patch.object(dpdk_handoff, "COMPACT_MEMORY") as trigger, \
                patch.object(dpdk_handoff.os, "sysconf", return_value=4096), redirect_stderr(io.StringIO()) as log:
            info.read_text.side_effect = [blocks, blocks.replace("10 1", "31 2")]
            trigger.write_text.side_effect = lambda value: link.assert_not_called()
            with handoff as channel:
                self.assertEqual(channel, "test-guid")
                trigger.write_text.assert_called_once_with("1\n")
                self.assertIn("WARNING: still below 4", log.getvalue())
                self.assertIn("'DMA32': 2", log.getvalue())
        self.assertEqual(link.call_args_list[-2:], [call("eth1", "up"), call("ens1d1", "up")])

    def test_dpdk_compaction_counts_split_blocks_and_skips_at_threshold(self):
        with patch.object(dpdk_handoff, "BUDDYINFO") as info, patch.object(dpdk_handoff, "COMPACT_MEMORY") as trigger, \
                patch.object(dpdk_handoff.os, "sysconf", return_value=4096), redirect_stderr(io.StringIO()) as log:
            info.read_text.return_value = ("Node 0, zone DMA32 0 0 0 0 0 0 0 0 0 0 1 0\n"
                                           "Node 0, zone Normal 0 0 0 0 0 0 0 0 0 0 0 1\n"
                                           "Node 1, zone Normal 0 0 0 0 0 0 0 0 0 0 1 0\n")
            dpdk_handoff.compact_if_low()
            trigger.write_text.assert_not_called()
            self.assertIn("skipped", log.getvalue())

    def test_dpdk_compaction_errors_leave_nic_untouched(self):
        handoff, link = self.handoff(compact=True)
        with patch.object(dpdk_handoff, "BUDDYINFO") as info, patch.object(dpdk_handoff, "COMPACT_MEMORY") as trigger, \
                patch.object(dpdk_handoff.os, "sysconf", return_value=4096):
            info.read_text.return_value = "Node 0, zone Normal 0 0"
            with self.assertRaisesRegex(ValueError, "buddyinfo"):
                dpdk_handoff.compact_if_low()
            trigger.write_text.assert_not_called()
            info.read_text.return_value = "Node 0, zone Normal 0 0 0 0 0 0 0 0 0 5 0"
            trigger.write_text.side_effect = PermissionError("compaction denied")
            with self.assertRaisesRegex(PermissionError, "compaction denied"), handoff:
                self.fail("started despite failed compaction")
            link.assert_not_called()

    def test_mana_never_releases_the_default_route(self):
        handoff, link = self.handoff(default="eth1", compact=True)
        with patch.object(dpdk_handoff, "compact_if_low") as compact, \
                self.assertRaisesRegex(ValueError, "default-route"), handoff:
            self.fail("started DPDK on the default route")
        compact.assert_not_called()
        link.assert_not_called()

    def test_mana_restores_both_links_on_failed_server_start(self):
        handoff, link = self.handoff()
        with self.assertRaisesRegex(OSError, "startup"), handoff:
            raise OSError("startup failed")
        self.assertEqual(link.call_args_list, [call("eth1", "down"), call("ens1d1", "down"),
                                               call("eth1", "up"), call("ens1d1", "up")])

    def test_dpdk_ownership_prevents_xdp_handoff(self):
        dpdk, _ = self.handoff()
        args = ["--interface", "ens1d1", "--bind", "10.0.2.4:50051"]
        with tempfile.TemporaryDirectory() as tmp:
            def open_lock(path, mode):
                return (Path(tmp) / Path(path).name).open(mode)

            with patch.object(nic_probe, "open", side_effect=open_lock), dpdk, \
                    self.assertRaises(BlockingIOError), \
                    xdp_handoff.handoff("10.0.1.4", "10.0.2.5", "mac", "7870:00:00.0", args):
                self.fail("XDP acquired the data NIC while DPDK owned it")

    def test_xdp_restores_address_and_channels_even_on_failed_start(self):
        device = dict(interface="eth1", vf="ens1d1", queues=2)
        address = dict(local="10.0.2.4", metric=200, broadcast="10.0.2.255")
        args = ["--interface", "ens1d1", "--bind", "10.0.2.4:50051"]
        with patch.object(nic_probe, "dedicated_mana", return_value=nullcontext(device)), \
                patch.object(nic_probe, "probe", return_value=device), \
                patch.object(nic_probe, "xdp_state", return_value=(address, {"rss-indirection-table": [0, 1]})), \
                patch.object(nic_probe, "accelerated_device", return_value=dict(vf="ens1d1", queues=1)), \
                patch.object(nic_probe, "xdp_rss", return_value={"rss-indirection-table": [0, 0]}), \
                patch.object(subprocess, "check_output", return_value="[]"), \
                patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(OSError, "startup"), \
                    xdp_handoff.handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                raise OSError("startup failed")
        self.assertEqual([c.args[0] for c in run.call_args_list], [
            ["ethtool", "-X", "ens1d1", "equal", "1"],
            ["ethtool", "-L", "ens1d1", "combined", "1"],
            ["ip", "addr", "del", "10.0.2.4/24", "dev", "eth1"],
            ["ip", "addr", "replace", "10.0.2.4/24", "dev", "eth1", "broadcast", "10.0.2.255", "metric", "200"],
            ["ethtool", "-L", "ens1d1", "combined", "2"],
            ["ethtool", "-X", "ens1d1", "default"],
        ])

    def test_two_queue_xdp_rechecks_rss_and_never_reprograms_channels(self):
        device = dict(interface="eth1", vf="ens1d1", queues=2)
        address = dict(local="10.0.2.4", metric=200)
        rss = {"ifname": "ens1d1", "rss-hash-key": list(range(40)), "rss-hash-function": "toeplitz",
               "rss-indirection-table": [0, 1] * 32,
               "rss-input-transformation": {"symmetric-xor": False, "symmetric-or-xor": False}}
        args = ["--interface", "ens1d1", "--bind", "10.0.2.4:50051", "--queues", "2", "--mana-rss", json.dumps(rss)]
        with patch.object(nic_probe, "dedicated_mana", side_effect=lambda *args: nullcontext(device)), \
                patch.object(nic_probe, "probe", return_value=device), \
                patch.object(nic_probe, "xdp_state", return_value=(address, rss)), \
                patch.object(subprocess, "check_output", return_value="[]"), \
                patch.object(subprocess, "run") as run:
            with patch.dict(rss, {"rss-hash-key": list(range(1, 41))}), self.assertRaisesRegex(ValueError, "changed"):
                with xdp_handoff.handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                    self.fail("accepted stale VF RSS")
            run.assert_not_called()
            with self.assertRaisesRegex(OSError, "startup"), \
                    xdp_handoff.handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                raise OSError("startup failed")
        self.assertEqual([c.args[0] for c in run.call_args_list], [
            ["ip", "addr", "del", "10.0.2.4/24", "dev", "eth1"],
            ["ip", "addr", "replace", "10.0.2.4/24", "dev", "eth1", "metric", "200"],
        ])

    def test_xdp_reduction_uses_effective_rss_and_restores_on_bad_readback(self):
        device = dict(interface="eth1", vf="ens1d1", queues=8)
        original = {"ifname": "ens1d1", "rss-hash-key": list(range(40)), "rss-hash-function": "toeplitz",
                    "rss-indirection-table": list(range(8)) * 8,
                    "rss-input-transformation": {"symmetric-xor": False, "symmetric-or-xor": False}}
        reduced = {**original, "rss-indirection-table": list(range(4)) * 16}
        args = ["--interface", "ens1d1", "--bind", "10.0.2.4", "--queues", "4", "--mana-rss", json.dumps(original)]
        with patch.object(nic_probe, "dedicated_mana", side_effect=lambda *args: nullcontext(device)), \
                patch.object(nic_probe, "probe", return_value=device), \
                patch.object(nic_probe, "accelerated_device", return_value=dict(vf="ens1d1", queues=4)), \
                patch.object(nic_probe, "xdp_state", return_value=({"local": "10.0.2.4"}, original)), \
                patch.object(nic_probe, "xdp_rss", side_effect=[reduced, original]), \
                patch.object(subprocess, "check_output", return_value="[]"), \
                patch.object(subprocess, "run") as run:
            with xdp_handoff.handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args) as effective:
                self.assertEqual(effective, reduced)
            restore = [["ethtool", "-L", "ens1d1", "combined", "8"], ["ethtool", "-X", "ens1d1", "default"]]
            commands = [c.args[0] for c in run.call_args_list]
            self.assertEqual(commands[:2], [["ethtool", "-X", "ens1d1", "equal", "4"],
                                             ["ethtool", "-L", "ens1d1", "combined", "4"]])
            self.assertEqual(commands[-2:], restore)
            run.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "invalid RSS"), \
                    xdp_handoff.handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                self.fail("accepted stale eight-channel table after reduction")
            self.assertEqual([c.args[0] for c in run.call_args_list], commands[:2] + restore)

    def test_xdp_refuses_existing_program_before_touching_the_vf(self):
        device = dict(interface="eth1", vf="ens1d1", queues=2)
        args = ["--interface", "ens1d1", "--bind", "10.0.2.4:50051"]
        with patch.object(nic_probe, "dedicated_mana", return_value=nullcontext(device)), \
                patch.object(subprocess, "check_output", side_effect=[
                    '[{"mtu":1500,"flags":["UP"]}]', '[{"xdp":{"prog_id":123}}]']), \
                patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "XDP program"), \
                    xdp_handoff.handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                self.fail("started XDP over an existing attachment")
            run.assert_not_called()

    def test_requires_distinct_interfaces_and_data_route(self):
        management_ip, data_ip = "10.0.1.4", "10.0.2.5"
        mac = "00:0d:3a:01:02:03"
        management = dict(ifname="eth0", address="00:0d:3a:04:05:06", addr_info=[dict(local=management_ip)])
        data = dict(ifname="eth2", address=mac, addr_info=[dict(local=data_ip)])
        route = dict(dev="eth2", prefsrc=data_ip)
        args = ([management, data], route, management_ip, data_ip, mac)
        self.assertEqual(nic_probe.data_interface(*args), "eth2")
        for obj, change in ((route, dict(dev="eth0")), (route, dict(prefsrc=management_ip)),
                            (data, dict(address=management["address"])), (data, dict(address="wrong")),
                            (data, dict(ifname="eth0"))):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(ValueError):
                nic_probe.data_interface(*args)

    def test_resolves_netvsc_lower_device_and_rejects_ambiguous_vfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nic, vf, pci = root / "eth2", root / "vf0", root / "c001:00:02.0"
            for path in (nic, vf, pci, root / "mana"):
                path.mkdir()
            for path in (nic, vf):
                (path / "address").write_text("00:0d:3a:01:02:03\n")
            (nic / "lower_vf0").symlink_to(vf)
            (vf / "device").symlink_to(pci)
            (pci / "driver").symlink_to(root / "mana")
            for queue in ("rx-0", "tx-0", "rx-1"):
                (vf / "queues" / queue).mkdir(parents=True)
            self.assertEqual(nic_probe.accelerated_device(nic),
                             dict(vf="vf0", pci=pci.name, driver="mana", pmd="mana", queues=1))
            (vf / "address").write_text("00:0d:3a:01:02:04\n")
            with self.assertRaisesRegex(ValueError, "VF MAC"):
                nic_probe.accelerated_device(nic)
            (nic / "lower_vf1").symlink_to(root)
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                nic_probe.accelerated_device(nic)

    def test_mana_client_rejects_peer_drift_before_release(self):
        args = ["--bind", "10.0.2.5", "--connect", "10.0.2.6:50051"]
        for handoff in (dpdk_handoff.handoff("10.0.1.4", "10.0.2.4", args),
                        xdp_handoff.handoff("10.0.1.4", "10.0.2.4", "mac", "pci", args)):
            with self.assertRaisesRegex(ValueError, "verified peer"), handoff:
                self.fail("released client NIC for a different peer")
