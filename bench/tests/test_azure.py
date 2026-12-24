from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dpdk_probe
from infra.azure import inventory


class AzureInventoryTests(unittest.TestCase):
    def setUp(self):
        self.group = "/subscriptions/test/resourceGroups/pair"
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
        if args[0] == "rest":
            url = args[args.index("--url") + 1]
            name = url.split("?")[0].split("/")[-1]
            return {"properties": self.nics[name]}
        public = args[args.index("--ids") + 1]
        return {"pip-0": "192.0.2.20", "pip-1": "192.0.2.10"}[public]

    def resolve(self, profile="rdma"):
        with patch.object(inventory, "az", side_effect=self.query):
            return inventory.inventory("pair", "test", "login", Path("/keys/test"), profile)["vms"]["hosts"]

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


class DpdkProbeTests(unittest.TestCase):
    def handoff(self, default="eth0"):
        stack = ExitStack()
        self.addCleanup(stack.close)
        lock = stack.enter_context(tempfile.TemporaryFile())
        stack.enter_context(patch.object(dpdk_probe, "open", return_value=lock, create=True))
        device = dict(interface="eth1", vf="ens1d1", pmd="mana", pci="7870:00:00.0")
        stack.enter_context(patch.object(dpdk_probe, "probe", return_value=device))
        stack.enter_context(patch.object(dpdk_probe, "netvsc_channel", return_value=nullcontext("test-guid")))
        stack.enter_context(patch.object(Path, "read_text", return_value="0x1003"))
        stack.enter_context(patch.object(Path, "exists", return_value=True))
        stack.enter_context(patch.object(dpdk_probe.subprocess, "run"))
        stack.enter_context(patch.object(dpdk_probe.subprocess, "check_output", side_effect=[
            '[{"dev":"' + default + '"}]', '[{"dev":"eth1","prefsrc":"10.0.2.4"}]']))
        link = stack.enter_context(patch.object(dpdk_probe, "link"))
        args = ["--bind", "10.0.2.4:50051", "--mac", "00:0d:3a:01:02:03", "--pci", device["pci"]]
        return dpdk_probe.mana_handoff("10.0.1.4", "10.0.2.5", args), link

    def test_mana_never_releases_the_default_route(self):
        handoff, link = self.handoff(default="eth1")
        with self.assertRaisesRegex(ValueError, "default-route"), handoff:
            self.fail("started DPDK on the default route")
        link.assert_not_called()

    def test_mana_restores_both_links_on_failed_server_start(self):
        handoff, link = self.handoff()
        with self.assertRaisesRegex(OSError, "startup"), handoff:
            raise OSError("startup failed")
        self.assertEqual(link.call_args_list, [call("eth1", "down"), call("ens1d1", "down"),
                                               call("eth1", "up"), call("ens1d1", "up")])

    def test_xdp_restores_address_and_channels_even_on_failed_start(self):
        device = dict(interface="eth1", vf="ens1d1", queues=2)
        address = dict(local="10.0.2.4", metric=200, broadcast="10.0.2.255")
        args = ["--interface", "ens1d1", "--bind", "10.0.2.4:50051"]
        with patch.object(dpdk_probe, "dedicated_mana", return_value=nullcontext(device)), \
                patch.object(dpdk_probe, "probe", return_value=device), \
                patch.object(dpdk_probe, "xdp_state", return_value=(address, {"rss-indirection-table": [0, 1]})), \
                patch.object(dpdk_probe, "dpdk_device", return_value=dict(vf="ens1d1", queues=1)), \
                patch.object(dpdk_probe, "xdp_rss", return_value={"rss-indirection-table": [0, 0]}), \
                patch.object(dpdk_probe.subprocess, "check_output", return_value="[]"), \
                patch.object(dpdk_probe.subprocess, "run") as run:
            with self.assertRaisesRegex(OSError, "startup"), \
                    dpdk_probe.xdp_handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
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
        with patch.object(dpdk_probe, "dedicated_mana", side_effect=lambda *args: nullcontext(device)), \
                patch.object(dpdk_probe, "probe", return_value=device), \
                patch.object(dpdk_probe, "xdp_state", return_value=(address, rss)), \
                patch.object(dpdk_probe.subprocess, "check_output", return_value="[]"), \
                patch.object(dpdk_probe.subprocess, "run") as run:
            with patch.dict(rss, {"rss-hash-key": list(range(1, 41))}), self.assertRaisesRegex(ValueError, "changed"):
                with dpdk_probe.xdp_handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                    self.fail("accepted stale VF RSS")
            run.assert_not_called()
            with self.assertRaisesRegex(OSError, "startup"), \
                    dpdk_probe.xdp_handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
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
        with patch.object(dpdk_probe, "dedicated_mana", side_effect=lambda *args: nullcontext(device)), \
                patch.object(dpdk_probe, "probe", return_value=device), \
                patch.object(dpdk_probe, "dpdk_device", return_value=dict(vf="ens1d1", queues=4)), \
                patch.object(dpdk_probe, "xdp_state", return_value=({}, original)), \
                patch.object(dpdk_probe, "xdp_rss", side_effect=[reduced, original]), \
                patch.object(dpdk_probe.subprocess, "check_output", return_value="[]"), \
                patch.object(dpdk_probe.subprocess, "run") as run:
            with dpdk_probe.xdp_handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args) as effective:
                self.assertEqual(effective, reduced)
            restore = [["ethtool", "-L", "ens1d1", "combined", "8"], ["ethtool", "-X", "ens1d1", "default"]]
            commands = [c.args[0] for c in run.call_args_list]
            self.assertEqual(commands[:2], [["ethtool", "-X", "ens1d1", "equal", "4"],
                                             ["ethtool", "-L", "ens1d1", "combined", "4"]])
            self.assertEqual(commands[-2:], restore)
            run.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "invalid RSS"), \
                    dpdk_probe.xdp_handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                self.fail("accepted stale eight-channel table after reduction")
            self.assertEqual([c.args[0] for c in run.call_args_list], commands[:2] + restore)

    def test_xdp_refuses_existing_program_before_touching_the_vf(self):
        device = dict(interface="eth1", vf="ens1d1", queues=2)
        args = ["--interface", "ens1d1", "--bind", "10.0.2.4:50051"]
        with patch.object(dpdk_probe, "dedicated_mana", return_value=nullcontext(device)), \
                patch.object(dpdk_probe.subprocess, "check_output", side_effect=[
                    '[{"mtu":1500,"flags":["UP"]}]', '[{"xdp":{"prog_id":123}}]']), \
                patch.object(dpdk_probe.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "XDP program"), \
                    dpdk_probe.xdp_handoff("10.0.1.4", "10.0.2.5", "mac", "pci", args):
                self.fail("started XDP over an existing attachment")
            run.assert_not_called()

    def test_requires_distinct_interfaces_and_data_route(self):
        management_ip, data_ip = "10.0.1.4", "10.0.2.5"
        mac = "00:0d:3a:01:02:03"
        management = dict(ifname="eth0", address="00:0d:3a:04:05:06", addr_info=[dict(local=management_ip)])
        data = dict(ifname="eth2", address=mac, addr_info=[dict(local=data_ip)])
        route = dict(dev="eth2", prefsrc=data_ip)
        args = ([management, data], route, management_ip, data_ip, mac)
        self.assertEqual(dpdk_probe.data_interface(*args), "eth2")
        for obj, change in ((route, dict(dev="eth0")), (route, dict(prefsrc=management_ip)),
                            (data, dict(address=management["address"])), (data, dict(address="wrong")),
                            (data, dict(ifname="eth0"))):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(ValueError):
                dpdk_probe.data_interface(*args)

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
            self.assertEqual(dpdk_probe.dpdk_device(nic),
                             dict(vf="vf0", pci=pci.name, driver="mana", pmd="mana", queues=1))
            (vf / "address").write_text("00:0d:3a:01:02:04\n")
            with self.assertRaisesRegex(ValueError, "VF MAC"):
                dpdk_probe.dpdk_device(nic)
            (nic / "lower_vf1").symlink_to(root)
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                dpdk_probe.dpdk_device(nic)

    def test_mana_client_rejects_peer_drift_before_release(self):
        args = ["--bind", "10.0.2.5", "--connect", "10.0.2.6:50051"]
        with self.assertRaisesRegex(ValueError, "verified peer"), \
                dpdk_probe.mana_handoff("10.0.1.4", "10.0.2.4", args):
            self.fail("released client NIC for a different peer")
