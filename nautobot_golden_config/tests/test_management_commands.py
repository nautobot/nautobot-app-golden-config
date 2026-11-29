"""Unit tests for the nautobot_golden_config management commands."""

import os
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from nautobot.apps.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, Platform
from nautobot.extras.models import ConfigContext, GitRepository

from nautobot_golden_config.models import ComplianceRule, ConfigRemove, GoldenConfigSetting, RemediationSetting
from nautobot_golden_config.utilities.utils import default_framework

GIT_ENV = {
    "LAB_GIT_URL": "https://github.com/example/golden-config-lab.git",
    "LAB_GIT_USERNAME": "example",
    "LAB_GIT_TOKEN": "example-token",
}


class SetupLocalDevEnvironmentTestCase(TestCase):
    """Test the `setup_local_dev_environment` management command."""

    @staticmethod
    def _run_command(*args):
        output = StringIO()
        with mock.patch.dict(os.environ, GIT_ENV):
            call_command("setup_local_dev_environment", *args, stdout=output, stderr=output)
        return output.getvalue()

    def test_missing_git_environment_variables_fail_early(self):
        """The command refuses to run without the Git repository settings."""
        environment = {key: value for key, value in os.environ.items() if key not in GIT_ENV}
        with mock.patch.dict(os.environ, environment, clear=True):
            with self.assertRaises(CommandError) as context:
                call_command("setup_local_dev_environment")
        self.assertIn("LAB_GIT_URL", str(context.exception))
        self.assertFalse(GitRepository.objects.filter(name="lab").exists())

    def test_invalid_device_count_fails(self):
        """A device count below 1 is rejected."""
        with self.assertRaises(CommandError):
            self._run_command("--device-count=0")

    def test_failed_step_is_reported_and_rolled_back(self):
        """A failure names the step that failed and leaves no partial lab data behind."""
        command = "nautobot_golden_config.management.commands.setup_local_dev_environment.Command"
        with mock.patch(f"{command}._create_git_repository", side_effect=ValueError("boom")):
            with self.assertRaises(CommandError) as context:
                self._run_command("--device-count=1")
        self.assertIn('The step "Git Repository" failed: ValueError: boom', str(context.exception))
        self.assertFalse(Device.objects.filter(name="srl1").exists())

    def test_creates_nokia_lab_objects(self):
        """The command creates the SR Linux devices and the Golden Config objects that point at GitHub."""
        self._run_command("--device-count=2")

        platform = Platform.objects.get(name="srlinux")
        self.assertEqual(platform.network_driver, "nokia_srl")
        self.assertEqual(set(Device.objects.filter(platform=platform).values_list("name", flat=True)), {"srl1", "srl2"})

        git_repository = GitRepository.objects.get(name="lab")
        self.assertEqual(git_repository.remote_url, GIT_ENV["LAB_GIT_URL"])
        self.assertEqual(git_repository.branch, "main")
        with mock.patch.dict(os.environ, GIT_ENV):
            self.assertEqual(
                git_repository.secrets_group.get_secret_value(
                    SecretsGroupAccessTypeChoices.TYPE_HTTP, SecretsGroupSecretTypeChoices.TYPE_TOKEN
                ),
                GIT_ENV["LAB_GIT_TOKEN"],
            )
            self.assertEqual(
                git_repository.secrets_group.get_secret_value(
                    SecretsGroupAccessTypeChoices.TYPE_HTTP, SecretsGroupSecretTypeChoices.TYPE_USERNAME
                ),
                GIT_ENV["LAB_GIT_USERNAME"],
            )

        settings = GoldenConfigSetting.objects.get(slug="lab-settings")
        self.assertEqual(settings.backup_repository, git_repository)
        self.assertEqual(settings.intended_repository, git_repository)
        self.assertEqual(settings.jinja_repository, git_repository)

        rules = ComplianceRule.objects.filter(platform=platform)
        self.assertEqual(rules.count(), 3)
        self.assertTrue(all(rule.config_remediation for rule in rules))
        self.assertTrue(all(rule.match_config.startswith("set / system") for rule in rules))
        self.assertTrue(RemediationSetting.objects.filter(platform=platform).exists())
        self.assertEqual(ConfigRemove.objects.filter(platform=platform).count(), 2)

        config_context = ConfigContext.objects.get(name="Lab SR Linux config command")
        self.assertEqual(config_context.data, {"config_command": "info flat"})
        self.assertIn(platform, config_context.platforms.all())

        self.assertEqual(platform.network_driver_mappings["netutils_parser"], "linux")
        self.assertEqual(platform.network_driver_mappings["hier_config"], "nokia_srl")
        self.assertEqual(default_framework()["nokia_srl"], "netmiko")

    def test_rerun_does_not_duplicate_objects(self):
        """Running the command twice leaves one copy of every object."""
        self._run_command("--device-count=1")
        self._run_command("--device-count=1")

        self.assertEqual(Device.objects.filter(name="srl1").count(), 1)
        self.assertEqual(GitRepository.objects.filter(name="lab").count(), 1)
        self.assertEqual(GoldenConfigSetting.objects.filter(slug="lab-settings").count(), 1)
        self.assertEqual(ComplianceRule.objects.filter(platform__name="srlinux").count(), 3)
