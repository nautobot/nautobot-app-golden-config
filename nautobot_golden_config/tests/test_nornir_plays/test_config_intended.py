"""Unit tests for the YANG branch of the nornir intended play."""

import json
import os
import tempfile
from unittest.mock import MagicMock, patch

from django.utils.timezone import now
from nautobot.apps.testing import TestCase
from nornir_nautobot.exceptions import NornirNautobotException

from nautobot_golden_config.models import GoldenConfig
from nautobot_golden_config.nornir_plays.config_intended import run_template
from nautobot_golden_config.tests.conftest import create_device
from nautobot_golden_config.utilities.helper import get_django_env
from nautobot_golden_config.utilities.yang import YangPath, get_yang_file_path

VLAN = YangPath("/restconf/data/sonic-vlan:sonic-vlan", "sonic-vlan", "sonic-vlan")
PORT = YangPath("/restconf/data/sonic-port:sonic-port", "sonic-port", "sonic-port")
VLAN_SNIPPET = (
    "sonic-vlan:sonic-vlan:\n  VLAN:\n    VLAN_LIST:\n{% for vid in vlans %}\n      - name: Vlan{{ vid }}\n{% endfor %}"
)
VLAN_DOC = {"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [{"name": "Vlan10"}, {"name": "Vlan20"}]}}}


# `run_template` closes every DB connection on return when Nornir runs threaded, which would end the test transaction.
@patch.dict("nautobot_golden_config.utilities.db_management.RUNNER_SETTINGS", {"plugin": "serial"})
@patch("nautobot_golden_config.nornir_plays.config_intended.dispatch_params", lambda method, *_: {"method": method})
@patch("nautobot_golden_config.nornir_plays.config_intended.graph_ql_query", lambda *_: (200, {"vlans": [10, 20]}))
class RunTemplateYangTestCase(TestCase):
    """Test `run_template` for platforms with YANG rules."""

    @classmethod
    def setUpTestData(cls):
        """Create a device; its platform's network driver is `cisco_ios`."""
        cls.device = create_device()

    def setUp(self):
        self.jinja_repo = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.intended_repo = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.jinja_repo.cleanup)
        self.addCleanup(self.intended_repo.cleanup)
        self.settings = MagicMock(
            jinja_path_template="{{ obj.platform.network_driver }}.j2", intended_path_template="{{ obj.name }}.cfg"
        )
        self.settings.jinja_repository.filesystem_path = self.jinja_repo.name
        self.settings.intended_repository.filesystem_path = self.intended_repo.name
        self.write_snippet(VLAN, VLAN_SNIPPET)
        self.write_snippet(PORT, "sonic-port:sonic-port: {}")
        self.logger = MagicMock()
        self.task = MagicMock()
        self.task.host.data = {"obj": self.device}
        self.task.host.defaults.data = {"now": now()}
        self.task.run.return_value = [MagicMock(), MagicMock(result={"config": "hostname foobaz"})]

    def write_snippet(self, yang_path, content):
        """Write a Jinja snippet for `yang_path` in the Jinja repo."""
        snippet = get_yang_file_path(self.jinja_repo.name, "cisco_ios", yang_path, ".j2")
        os.makedirs(os.path.dirname(snippet), exist_ok=True)
        with open(snippet, "w", encoding="utf8") as filehandler:
            filehandler.write(content)

    def read_intended(self, yang_path):
        """Return the intended document written for `yang_path`."""
        with open(get_yang_file_path(self.intended_repo.name, "foobaz", yang_path, ".json"), encoding="utf8") as fh:
            return json.load(fh)

    def render(self, file_rule_drivers=frozenset(), yang_validator=None):
        """Run `run_template` for the device with a `sonic-vlan` and a `sonic-port` rule."""
        run_template(
            self.task,
            self.logger,
            {self.device.id: self.settings},
            MagicMock(),
            get_django_env(),
            yang_rules={"cisco_ios": [(MagicMock(), VLAN), (MagicMock(), PORT)]},
            file_rule_drivers=file_rule_drivers,
            yang_validator=yang_validator,
        )

    def test_yang_only_platform_renders_each_path_without_the_device_template(self):
        self.render()
        self.task.run.assert_not_called()
        self.assertEqual(self.read_intended(VLAN), VLAN_DOC)
        self.assertEqual(self.read_intended(PORT), {"sonic-port:sonic-port": {}})
        golden_config = GoldenConfig.objects.get(device=self.device)
        self.assertEqual(
            json.loads(golden_config.intended_config), {VLAN.path: VLAN_DOC, PORT.path: {"sonic-port:sonic-port": {}}}
        )
        self.assertIsNotNone(golden_config.intended_last_success_date)

    def test_mixed_platform_renders_the_device_template_and_each_path(self):
        self.render(file_rule_drivers={"cisco_ios"})
        self.assertEqual(self.task.run.call_args.kwargs["method"], "generate_config")
        self.assertEqual(self.read_intended(VLAN), VLAN_DOC)
        self.assertEqual(GoldenConfig.objects.get(device=self.device).intended_config, "hostname foobaz")

    def test_broken_snippet_logs_its_error_keeps_other_files_and_fails_the_device(self):
        self.write_snippet(PORT, "- not a mapping")
        with self.assertRaisesRegex(NornirNautobotException, "`E3042:` Unable to generate 1 of 2"):
            self.render()
        self.assertEqual(self.read_intended(VLAN), VLAN_DOC)
        self.assertIn(f"E3042: Rendered YANG document for `{PORT.path}`", self.logger.error.call_args.args[0])
        self.assertIsNone(GoldenConfig.objects.get(device=self.device).intended_last_success_date)

    def test_validator_checks_every_document(self):
        validator = MagicMock()
        self.render(yang_validator=validator)
        self.assertEqual([call.args[0] for call in validator.validate.call_args_list], [VLAN, PORT])
