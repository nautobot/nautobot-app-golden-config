"""Unit tests for the YANG branch of the nornir backup play."""

import json
import os
import tempfile
from unittest.mock import MagicMock, patch

from django.utils.timezone import now
from nautobot.apps.testing import TestCase
from nornir_nautobot.exceptions import NornirNautobotException

from nautobot_golden_config.models import GoldenConfig
from nautobot_golden_config.nornir_plays.config_backup import run_backup
from nautobot_golden_config.tests.conftest import create_device
from nautobot_golden_config.utilities.yang import YangPath

VLAN = YangPath("/restconf/data/sonic-vlan:sonic-vlan", "sonic-vlan", "sonic-vlan")
PORT = YangPath("/restconf/data/sonic-port:sonic-port", "sonic-port", "sonic-port")
VLAN_DOC = {"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [{"name": "Vlan10"}]}}}
PORT_DOC = {"sonic-port:sonic-port": {}}


# `run_backup` closes every DB connection on return when Nornir runs threaded, which would end the test transaction.
@patch.dict("nautobot_golden_config.utilities.db_management.RUNNER_SETTINGS", {"plugin": "serial"})
@patch("nautobot_golden_config.nornir_plays.config_backup.dispatch_params", lambda method, *_: {"method": method})
class RunBackupYangTestCase(TestCase):
    """Test `run_backup` for platforms with YANG rules."""

    @classmethod
    def setUpTestData(cls):
        """Create a device; its platform's network driver is `cisco_ios`."""
        cls.device = create_device()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.tmp.cleanup)
        self.settings = MagicMock(backup_path_template="{{ obj.name }}.cfg", backup_test_connectivity=False)
        self.settings.backup_repository.filesystem_path = self.tmp.name
        self.logger = MagicMock()
        self.yang_result = {"config": {VLAN.path: VLAN_DOC, PORT.path: PORT_DOC}, "failed": {}}
        self.task = MagicMock()
        self.task.host.data = {"obj": self.device}
        self.task.host.defaults.data = {"now": now()}
        self.task.run.side_effect = self.fake_run

    def fake_run(self, **kwargs):
        """Stand in for the dispatcher: return `get_config` or `get_yang_config` results by method."""
        result = {"get_config": {"config": "hostname foobaz"}, "get_yang_config": self.yang_result}[kwargs["method"]]
        return [MagicMock(), MagicMock(result=result)]

    def methods_called(self):
        """Return the dispatcher methods run, in order."""
        return [call.kwargs["method"] for call in self.task.run.call_args_list]

    def backup(self, file_rule_drivers=frozenset()):
        """Run `run_backup` for the device with a `sonic-vlan` and a `sonic-port` rule."""
        return run_backup(
            self.task,
            self.logger,
            {self.device.id: self.settings},
            {},
            {},
            yang_rules={"cisco_ios": [(MagicMock(), VLAN), (MagicMock(), PORT)]},
            file_rule_drivers=file_rule_drivers,
        )

    def read_backup(self, yang_path):
        """Return the backup document written for `yang_path`."""
        path = os.path.join(self.tmp.name, "foobaz", yang_path.container, f"{yang_path.module}.json")
        with open(path, encoding="utf8") as filehandler:
            return json.load(filehandler)

    def test_yang_only_platform_backs_up_each_path_without_get_config(self):
        self.backup()
        self.assertEqual(self.methods_called(), ["get_yang_config"])
        self.assertEqual(self.task.run.call_args.kwargs["paths"], [VLAN.path, PORT.path])
        self.assertEqual(self.read_backup(VLAN), VLAN_DOC)
        self.assertEqual(self.read_backup(PORT), PORT_DOC)
        golden_config = GoldenConfig.objects.get(device=self.device)
        self.assertEqual(json.loads(golden_config.backup_config), {VLAN.path: VLAN_DOC, PORT.path: PORT_DOC})
        self.assertIsNotNone(golden_config.backup_last_success_date)

    def test_mixed_platform_runs_get_config_and_get_yang_config(self):
        self.backup(file_rule_drivers={"cisco_ios"})
        self.assertEqual(self.methods_called(), ["get_config", "get_yang_config"])
        self.assertEqual(self.read_backup(VLAN), VLAN_DOC)
        self.assertEqual(GoldenConfig.objects.get(device=self.device).backup_config, "hostname foobaz")

    def test_failed_path_logs_e3040_keeps_other_files_and_fails_the_device(self):
        self.yang_result = {"config": {VLAN.path: VLAN_DOC}, "failed": {PORT.path: "HTTP 404 Not Found"}}
        with self.assertRaisesRegex(NornirNautobotException, "E3040"):
            self.backup()
        self.assertEqual(self.read_backup(VLAN), VLAN_DOC)
        self.assertIn(f"E3040: Unable to back up YANG path `{PORT.path}`", self.logger.error.call_args.args[0])
        self.assertIsNone(GoldenConfig.objects.get(device=self.device).backup_last_success_date)

    def test_result_that_breaks_the_contract_logs_e3046(self):
        self.yang_result = {"config": {VLAN.path: VLAN_DOC}}
        with self.assertRaisesRegex(NornirNautobotException, "E3046"):
            self.backup()
        self.assertIn("E3046", self.logger.error.call_args.args[0])
