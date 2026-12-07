"""Basic Job Test."""

import unittest
from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.choices import ApprovalWorkflowStateChoices, JobResultStatusChoices
from nautobot.apps.testing import TransactionTestCase, create_job_result_and_run_job
from nautobot.dcim.models import Device
from nautobot.extras.models import ApprovalWorkflowDefinition, JobLogEntry, JobResult, Status

from nautobot_golden_config import jobs
from nautobot_golden_config.models import ConfigPlan, GoldenConfigSetting
from nautobot_golden_config.tests.conftest import (
    create_device,
    create_orphan_device,
    dgs_gc_settings_and_job_repo_objects,
    enable_config_plan_approval,
)
from nautobot_golden_config.utilities import constant


def device_pks(queryset):
    """Return the pks of the devices in `queryset`, which is how Nautobot hands a `MultiObjectVar` to a job."""
    return list(queryset.values_list("pk", flat=True))


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch.object(jobs, "ensure_git_repository")
class GCReposBackupTestCase(TransactionTestCase):
    """Test the repos to sync and commit are working for backup job."""

    databases = ("default", "job_logs")

    def setUp(self) -> None:
        """Setup test data."""
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", True)
    def test_backup_job_repos_one_setting(self, mock_ensure_git_repository):
        """Test backup job repo-types are backup only."""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=device_pks(Device.objects.filter(name=self.device.name)),
            debug=True,
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: backup_repository")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Backup Configurations job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", True)
    def test_backup_job_repos_two_setting(self, mock_ensure_git_repository):
        """Test backup job repo-types are backup only."""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: backup_repository")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Backup Configurations job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    def test_backup_job_repos_one_setting_backup_disabled(self, mock_ensure_git_repository):
        """Test backup job repo-types are backup only."""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_BACKUP)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=device_pks(Device.objects.filter(name=self.device.name)),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: ")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="run")
        self.assertEqual(log_entries.last().message, "Backups are disabled in application settings.")

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    def test_backup_job_repos_two_setting_backup_disabled(self, mock_ensure_git_repository):
        """Test backup job repo-types are backup only."""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_BACKUP)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs", name="BackupJob", device=device_pks(Device.objects.all()), debug=True
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: ")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="run")
        self.assertEqual(log_entries.last().message, "Backups are disabled in application settings.")


@patch("nautobot_golden_config.nornir_plays.config_intended.run_template", MagicMock(return_value="foo"))
@patch.object(jobs, "ensure_git_repository")
class GCReposIntendedTestCase(TransactionTestCase):
    """Test the repos to sync and commit are working for intended job."""

    databases = ("default", "job_logs")

    def setUp(self) -> None:
        """Setup test data."""
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    def test_intended_job_repos_one_setting(self, mock_ensure_git_repository):
        """Test intended job one GC setting enabled_intended enabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="IntendedJob",
            device=device_pks(Device.objects.filter(name=self.device.name)),
            debug=True,
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: intended_repository, jinja_repository")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Generate Intended Configurations job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    def test_intended_job_repos_two_setting(self, mock_ensure_git_repository):
        """Test intended job two GC setting enabled_intended enabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="IntendedJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: intended_repository, jinja_repository")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Generate Intended Configurations job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_intended_job_repos_one_setting_intended_disabled(self, mock_ensure_git_repository):
        """Test intended job one GC setting enabled_intended disabled"""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_INTENDED)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="IntendedJob",
            device=device_pks(Device.objects.filter(name=self.device.name)),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: ")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="run")
        self.assertEqual(log_entries.last().message, "Intended Generation is disabled in application settings.")

    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_intended_job_repos_two_setting_intended_disabled(self, mock_ensure_git_repository):
        """Test intended job two GC setting enabled_intended disabled"""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_INTENDED)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="IntendedJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: ")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="run")
        self.assertEqual(log_entries.last().message, "Intended Generation is disabled in application settings.")


@patch("nautobot_golden_config.nornir_plays.config_compliance.run_compliance", MagicMock(return_value="foo"))
@patch.object(jobs, "ensure_git_repository")
class GCReposComplianceTestCase(TransactionTestCase):
    """Test the repos to sync and commit are working for compliance job."""

    databases = ("default", "job_logs")

    def setUp(self) -> None:
        """Setup test data."""
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    def test_compliance_job_repos_one_setting(self, mock_ensure_git_repository):
        """Test compliance job one GC setting enabled_compliance enabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=device_pks(Device.objects.filter(name=self.device.name)),
            debug=True,
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message, "Repository types to sync: backup_repository, intended_repository"
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Perform Configuration Compliance job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    def test_compliance_job_repos_two_setting(self, mock_ensure_git_repository):
        """Test compliance job two GC setting enabled_compliance enabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message, "Repository types to sync: backup_repository, intended_repository"
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Perform Configuration Compliance job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_COMPLIANCE", False)
    def test_compliance_job_repos_one_setting_compliance_disabled(self, mock_ensure_git_repository):
        """Test compliance job one GC setting enabled_compliance disabled"""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_COMPLIANCE)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=device_pks(Device.objects.filter(name=self.device.name)),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: ")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="run")
        self.assertEqual(log_entries.last().message, "Compliance is disabled in application settings.")

    @patch("nautobot_golden_config.utilities.constant.ENABLE_COMPLIANCE", False)
    def test_compliance_job_repos_two_setting_compliance_disabled(self, mock_ensure_git_repository):
        """Test compliance job two GC setting enabled_compliance disabled"""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_COMPLIANCE)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(log_entries.first().message, "Repository types to sync: ")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="run")
        self.assertEqual(log_entries.last().message, "Compliance is disabled in application settings.")

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    def test_compliance_job_repos_backup_disabled(self, mock_ensure_git_repository):
        """Test compliance job one GC setting enabled_backup disabled"""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_BACKUP)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message, "Repository types to sync: backup_repository, intended_repository"
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Perform Configuration Compliance job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_compliance_job_repos_intended_disabled(self, mock_ensure_git_repository):
        """Test compliance job one GC setting enabled_intended disabled"""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_INTENDED)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message, "Repository types to sync: backup_repository, intended_repository"
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Perform Configuration Compliance job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_compliance_job_repos_both_disabled(self, mock_ensure_git_repository):
        """Test compliance job one GC setting both disabled"""
        mock_ensure_git_repository.return_value = True
        self.assertFalse(constant.ENABLE_BACKUP)
        self.assertFalse(constant.ENABLE_INTENDED)
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message, "Repository types to sync: backup_repository, intended_repository"
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(log_entries.first().message, "Finished the Perform Configuration Compliance job execution.")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertEqual(log_entries.count(), 0)


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_intended.run_template", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_compliance.run_compliance", MagicMock(return_value="foo"))
@patch.object(jobs, "ensure_git_repository")
class GCReposRunAllSingleTestCase(TransactionTestCase):
    """Test the repos to sync and commit are working for run all single job."""

    databases = ("default", "job_logs")

    def setUp(self) -> None:
        """Setup test data."""
        self.device = create_device(name="foobaz")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    def test_run_all_job_single_repos(self, mock_ensure_git_repository):
        """Test run all job single on one GC setting enabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs", name="AllGoldenConfig", device=self.device.id, debug=True
        )
        self.assertTrue(constant.ENABLE_BACKUP)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Single Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    def test_run_all_job_single_repos_backup_disabled(self, mock_ensure_git_repository):
        """Test run all job single on one GC backup_disabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs", name="AllGoldenConfig", device=self.device.id, debug=True
        )
        self.assertFalse(constant.ENABLE_BACKUP)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Single Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_run_all_job_single_repos_intended_disabled(self, mock_ensure_git_repository):
        """Test run all job single on one GC intended_disabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs", name="AllGoldenConfig", device=self.device.id, debug=True
        )
        self.assertFalse(constant.ENABLE_INTENDED)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Single Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_run_all_job_single_repos_both_disabled(self, mock_ensure_git_repository):
        """Test run all job single on one GC both_disabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs", name="AllGoldenConfig", device=self.device.id, debug=True
        )
        self.assertFalse(constant.ENABLE_BACKUP)
        self.assertFalse(constant.ENABLE_INTENDED)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 1")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Single Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertEqual(log_entries.count(), 0)


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_intended.run_template", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_compliance.run_compliance", MagicMock(return_value="foo"))
@patch.object(jobs, "ensure_git_repository")
class GCReposRunAllMultipleTestCase(TransactionTestCase):
    """Test the repos to sync and commit are working for run all multiple job."""

    databases = ("default", "job_logs")

    def setUp(self) -> None:
        """Setup test data."""
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    def test_run_all_job_multiple_repos(self, mock_ensure_git_repository):
        """Test run all job multiple on one GC setting enabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllDevicesGoldenConfig",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        self.assertTrue(constant.ENABLE_BACKUP)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Multiple Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    def test_run_all_job_multiple_repos_backup_disabled(self, mock_ensure_git_repository):
        """Test run all job multiple on one GC backup_disabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllDevicesGoldenConfig",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        self.assertFalse(constant.ENABLE_BACKUP)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Multiple Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_run_all_job_multiple_repos_intended_disabled(self, mock_ensure_git_repository):
        """Test run all job multiple on one GC intended_disabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllDevicesGoldenConfig",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        self.assertFalse(constant.ENABLE_INTENDED)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Multiple Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertTrue(log_entries.exists())

    @patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", False)
    @patch("nautobot_golden_config.utilities.constant.ENABLE_INTENDED", False)
    def test_run_all_job_multiple_repos_both_disabled(self, mock_ensure_git_repository):
        """Test run all job multiple on one GC both_disabled"""
        mock_ensure_git_repository.return_value = True
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllDevicesGoldenConfig",
            device=device_pks(Device.objects.all()),
            debug=True,
        )
        self.assertFalse(constant.ENABLE_BACKUP)
        self.assertFalse(constant.ENABLE_INTENDED)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Syncs")
        self.assertEqual(
            log_entries.first().message,
            "Repository types to sync: backup_repository, intended_repository, jinja_repository",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="Get Job Filter")
        self.assertEqual(log_entries.count(), 2)
        self.assertEqual(log_entries.last().message, "In scope device count for this job: 2")

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC After Run")
        self.assertEqual(
            log_entries.first().message,
            "Finished the Execute All Golden Configuration Jobs - Multiple Device job execution.",
        )

        log_entries = JobLogEntry.objects.filter(job_result=job_result, grouping="GC Repo Commit and Push")
        self.assertEqual(log_entries.count(), 0)


class GCRepoPushEmptyCommitTestCase(unittest.TestCase):
    """Test gc_repo_push() does not push when there is nothing to commit (issue #848)."""

    def _build_job_and_repos(self):
        """Build a mock job and a single-repo current_repos mapping."""
        job = MagicMock()
        job.Meta.name = "Backup Configurations"
        repo_obj = MagicMock()
        current_repos = {"repo-id": {"repo_obj": repo_obj, "to_commit": True}}
        return job, repo_obj, current_repos

    def test_gc_repo_push_skips_push_when_nothing_committed(self):
        """When commit_with_added returns False, push() must not be called."""
        job, repo_obj, current_repos = self._build_job_and_repos()
        repo_obj.commit_with_added.return_value = False

        jobs.gc_repo_push(job=job, current_repos=current_repos, commit_message="msg")

        repo_obj.commit_with_added.assert_called_once_with("msg")
        repo_obj.push.assert_not_called()

    def test_gc_repo_push_pushes_when_commit_made(self):
        """When commit_with_added returns True, push() is called."""
        job, repo_obj, current_repos = self._build_job_and_repos()
        repo_obj.commit_with_added.return_value = True

        jobs.gc_repo_push(job=job, current_repos=current_repos, commit_message="msg")

        repo_obj.commit_with_added.assert_called_once_with("msg")
        repo_obj.push.assert_called_once_with()


class DeployConfigPlansApprovalTestCase(TransactionTestCase):
    """Test that the deploy job fails for a config plan that is not approved."""

    databases = ("default", "job_logs")

    def test_deploy_job_fails_for_unapproved_plan_without_fail_on_task_failure(self):
        device = create_device()
        enable_config_plan_approval()
        plan_result = JobResult.objects.create(name="Test Plan Result", status=Status.objects.get(name="Completed"))
        plan = ConfigPlan.objects.create(
            plan_type="manual",
            device=device,
            config_set="hostname test",
            plan_result=plan_result,
            status=Status.objects.get(name="Not Deployed"),
        )

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="DeployConfigPlans",
            config_plan=[plan.pk],
            fail_job_on_task_failure=False,
        )

        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        log_entries = JobLogEntry.objects.filter(job_result=job_result, message__contains="E3025")
        self.assertTrue(log_entries.exists())


class GenerateConfigPlansApprovalTestCase(TransactionTestCase):
    """Test that Config Plans are only generated for devices whose setting selects an approval workflow."""

    databases = ("default", "job_logs")

    def _generate_manual_plans(self, device):
        return create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="GenerateConfigPlans",
            plan_type="manual",
            commands="hostname test",
            device=[device.pk],
        )

    def test_generation_is_blocked_without_an_approval_workflow(self):
        device = create_device()
        dgs_gc_settings_and_job_repo_objects()

        job_result = self._generate_manual_plans(device)

        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        self.assertTrue(JobLogEntry.objects.filter(job_result=job_result, message__contains="E3036").exists())
        self.assertFalse(ConfigPlan.objects.exists())

    def test_generation_is_blocked_when_the_definition_has_no_stages(self):
        device = create_device()
        setting, _, _ = enable_config_plan_approval()
        empty_definition = ApprovalWorkflowDefinition.objects.create(
            name="No stages", model_content_type=ContentType.objects.get_for_model(ConfigPlan), weight=200
        )
        GoldenConfigSetting.objects.filter(pk=setting.pk).update(config_plan_approval_workflow=empty_definition)

        job_result = self._generate_manual_plans(device)

        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        self.assertTrue(JobLogEntry.objects.filter(job_result=job_result, message__contains="E3035").exists())
        self.assertFalse(ConfigPlan.objects.exists())

    def test_generation_starts_a_workflow_for_each_plan(self):
        device = create_device()
        enable_config_plan_approval()

        job_result = self._generate_manual_plans(device)

        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS)
        plan = ConfigPlan.objects.get(device=device)
        self.assertEqual(plan.approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch.object(jobs, "ensure_git_repository", MagicMock(return_value=True))
@patch("nautobot_golden_config.utilities.constant.ENABLE_BACKUP", True)
class GCJobDebugLoggingTestCase(TransactionTestCase):
    """Test debug log messages are only recorded when the `debug` job input is enabled."""

    databases = ("default", "job_logs")

    def setUp(self) -> None:
        """Setup test data."""
        self.device = create_device(name="foobaz")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    def test_debug_log_entries_follow_debug_input(self):
        """Debug entries are recorded only when `debug` is set, including after a prior debug run."""
        for debug in (True, False):
            with self.subTest(debug=debug):
                job_result = create_job_result_and_run_job(
                    module="nautobot_golden_config.jobs",
                    name="BackupJob",
                    device=device_pks(Device.objects.filter(name=self.device.name)),
                    debug=debug,
                )
                debug_entries = JobLogEntry.objects.filter(job_result=job_result, log_level="debug")
                self.assertEqual(debug_entries.exists(), debug)

    def test_log_level_does_not_leak_to_later_jobs(self):
        """A later job in the same module still records debug entries after a run without `debug`."""
        create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=device_pks(Device.objects.filter(name=self.device.name)),
            debug=False,
        )
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs", name="SyncGoldenConfigWithDynamicGroups"
        )
        self.assertTrue(JobLogEntry.objects.filter(job_result=job_result, log_level="debug").exists())


class GCReposSwallowedExceptionTestCase(unittest.TestCase):
    """Test gc_repos() logs unexpected exceptions it does not re-raise (issue #1128)."""

    def _run(self, error, **kwargs):
        """Run a gc_repos wrapped function that raises `error` and return the mock job."""
        job = MagicMock()

        @jobs.gc_repos
        def run(self, *args, **kwargs):  # pylint: disable=unused-argument
            raise error

        with patch.object(jobs, "gc_repo_prep", return_value={}), patch.object(jobs, "gc_repo_push") as push:
            run(job, **kwargs)
        push.assert_called_once()
        return job

    def test_unexpected_exception_is_logged(self):
        """An unexpected exception is logged when it is not re-raised."""
        job = self._run(RuntimeError("time limit"))
        job.logger.error.assert_called_once()
        self.assertIn("E3001", job.logger.error.call_args.args[0])

    def test_task_failure_is_not_logged_again(self):
        """Per-device failures are already logged by the Nornir processor."""
        job = self._run(jobs.BackupFailure())
        job.logger.error.assert_not_called()

    def test_exception_raised_when_fail_job_on_task_failure(self):
        """The exception is still raised when fail_job_on_task_failure is set."""
        with self.assertRaises(jobs.NornirNautobotException):
            self._run(RuntimeError("time limit"), fail_job_on_task_failure=True)

    def test_run_all_jobs_log_unexpected_exception(self):
        """The run-all jobs log an unexpected exception when it is not re-raised."""
        for job_class in (jobs.AllGoldenConfig, jobs.AllDevicesGoldenConfig):
            with self.subTest(job_class=job_class.__name__):
                job = MagicMock()
                with (
                    patch.object(jobs, "gc_repo_prep", return_value={}),
                    patch.object(jobs, "gc_repo_push"),
                    patch.object(jobs, "config_intended", side_effect=RuntimeError("time limit")),
                    patch.object(jobs, "config_backup"),
                    patch.object(jobs, "config_compliance"),
                ):
                    job_class.run(job, fail_job_on_task_failure=False)
                job.logger.error.assert_called_once()
                self.assertIn("E3001", job.logger.error.call_args.args[0])
