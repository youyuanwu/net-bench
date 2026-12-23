from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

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

    def resolve(self):
        with patch.object(inventory, "az", side_effect=self.query):
            return inventory.inventory("pair", "test", "login", Path("/keys/test"))["vms"]["hosts"]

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
