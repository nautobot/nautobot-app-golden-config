"""Unit tests for nautobot_golden_config nornir compliance."""

import json
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from django.utils.timezone import now
from nautobot.apps.testing import TestCase
from nornir_nautobot.exceptions import NornirNautobotException

from nautobot_golden_config.choices import ComplianceRuleConfigTypeChoice
from nautobot_golden_config.models import ComplianceFeature, ComplianceRule, ConfigCompliance, GoldenConfig
from nautobot_golden_config.nornir_plays.config_compliance import get_config_element, get_rules, run_compliance
from nautobot_golden_config.tests.conftest import create_device, create_feature_rule_cli
from nautobot_golden_config.utilities.yang import YangPath, get_yang_file_path, write_yang_document


class ConfigComplianceTest(unittest.TestCase):
    """Test Nornir Compliance Task."""

    @patch("nautobot_golden_config.nornir_plays.config_compliance.ComplianceRule", autospec=True)
    def test_get_rules(self, mock_compliance_rule):
        """Test proper return when Features are returned."""
        features = {"config_ordered": "test_ordered", "match_config": "aaa\nsnmp\n"}
        mock_obj = Mock(**features)
        mock_obj.name = "test_name"
        mock_obj.platform = Mock(network_driver="test_driver")
        mock_compliance_rule.objects.all.return_value = [mock_obj]
        features = get_rules()
        mock_compliance_rule.objects.all.assert_called_once()
        self.assertEqual(
            features, {"test_driver": [{"obj": mock_obj, "ordered": "test_ordered", "section": ["aaa", "snmp"]}]}
        )

    def test_get_config_element_match_config_present(self):
        """Test proper return when Config JSON is returned with match_config"""
        mock_config = json.dumps({"key1": "value1", "key2": "value2", "key3": "value3"})
        mock_obj = MagicMock(name="Device")
        mock_obj.platform = Mock(network_driver="test_driver")
        mock_rule = MagicMock(name="ComplianceRule")
        mock_rule["obj"].match_config = "key1"
        mock_rule["obj"].config_ordered = True
        mock_rule["obj"].config_type = ComplianceRuleConfigTypeChoice.TYPE_JSON
        return_config = json.dumps(get_config_element(mock_rule, mock_config, mock_obj, None))
        self.assertEqual(return_config, json.dumps({"key1": "value1"}))

    def test_get_config_element_match_config_absent(self):
        """Test proper return when Config JSON is returned without match_config"""
        mock_config = json.dumps({"key1": "value1", "key2": "value2", "key3": "value3"})
        mock_obj = MagicMock(name="Device")
        mock_obj.platform = Mock(network_driver="test_driver")
        mock_rule = MagicMock(name="ComplianceRule")
        mock_rule["obj"].match_config = ""
        mock_rule["obj"].config_ordered = True
        mock_rule["obj"].config_type = ComplianceRuleConfigTypeChoice.TYPE_JSON
        return_config = json.dumps(get_config_element(mock_rule, mock_config, mock_obj, None))
        self.assertEqual(return_config, mock_config)


# `run_compliance` closes every DB connection on return when Nornir runs threaded, which would end the test transaction.
@patch.dict("nautobot_golden_config.utilities.db_management.RUNNER_SETTINGS", {"plugin": "serial"})
class RunComplianceYangTest(TestCase):
    """Test `run_compliance` for platforms with YANG rules."""

    @classmethod
    def setUpTestData(cls):
        """Create a device with a `sonic-vlan` and a `sonic-port` YANG rule on its platform."""
        cls.device = create_device()
        cls.yang_rules = {}
        for name in ["sonic-vlan", "sonic-port"]:
            feature = ComplianceFeature.objects.create(name=name, slug=name)
            cls.yang_rules[name] = ComplianceRule.objects.create(
                feature=feature,
                platform=cls.device.platform,
                config_type=ComplianceRuleConfigTypeChoice.TYPE_YANG,
                match_config=f"/restconf/data/{name}:{name}",
            )

    def setUp(self):
        self.backup_repo = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.intended_repo = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.backup_repo.cleanup)
        self.addCleanup(self.intended_repo.cleanup)
        self.settings = MagicMock(
            backup_path_template="{{ obj.name }}.cfg", intended_path_template="{{ obj.name }}.cfg"
        )
        self.settings.backup_repository.filesystem_path = self.backup_repo.name
        self.settings.intended_repository.filesystem_path = self.intended_repo.name
        self.logger = MagicMock()
        self.task = MagicMock()
        self.task.host.data = {"obj": self.device}
        self.task.host.defaults.data = {"now": now()}

    def write(self, repo, name, document):
        """Write a per-path document for module and container `name` under `repo`."""
        file_path = get_yang_file_path(repo.name, "foobaz", YangPath(f"/{name}:{name}", name, name), ".json")
        write_yang_document(file_path, document)

    def run_compliance(self):
        """Run `run_compliance` with the rules from `get_rules()`."""
        run_compliance(self.task, self.logger, {self.device.id: self.settings}, get_rules())

    def test_yang_only_device_needs_no_full_files_and_diffs_each_path(self):
        self.write(
            self.backup_repo, "sonic-vlan", {"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [{"name": "Vlan10"}]}}}
        )
        self.write(
            self.intended_repo, "sonic-vlan", {"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [{"name": "Vlan20"}]}}}
        )
        self.write(self.backup_repo, "sonic-port", {})
        self.write(self.intended_repo, "sonic-port", {})
        self.run_compliance()
        self.assertFalse(
            ConfigCompliance.objects.get(device=self.device, rule=self.yang_rules["sonic-vlan"]).compliance
        )
        self.assertTrue(ConfigCompliance.objects.get(device=self.device, rule=self.yang_rules["sonic-port"]).compliance)
        golden_config = GoldenConfig.objects.get(device=self.device)
        self.assertIn("--- backup/sonic-vlan/sonic-vlan.json", golden_config.compliance_config)
        self.assertIn("+++ intended/sonic-vlan/sonic-vlan.json", golden_config.compliance_config)
        self.assertNotIn("sonic-port.json", golden_config.compliance_config)
        self.assertIsNotNone(golden_config.compliance_last_success_date)

    def test_missing_file_logs_e3045_updates_other_rules_and_fails_the_device(self):
        self.write(self.backup_repo, "sonic-vlan", {})
        self.write(self.intended_repo, "sonic-vlan", {})
        self.write(self.backup_repo, "sonic-port", {})
        with self.assertRaisesRegex(NornirNautobotException, "E3045"):
            self.run_compliance()
        self.assertIn(
            "E3045: Unable to locate intended file for YANG path `/restconf/data/sonic-port:sonic-port`",
            self.logger.error.call_args.args[0],
        )
        self.assertTrue(
            ConfigCompliance.objects.filter(device=self.device, rule=self.yang_rules["sonic-vlan"]).exists()
        )
        self.assertFalse(
            ConfigCompliance.objects.filter(device=self.device, rule=self.yang_rules["sonic-port"]).exists()
        )
        self.assertIsNone(GoldenConfig.objects.get(device=self.device).compliance_last_success_date)

    def test_mixed_device_still_needs_full_files(self):
        create_feature_rule_cli(self.device)
        with self.assertRaisesRegex(NornirNautobotException, "E3005"):
            self.run_compliance()
