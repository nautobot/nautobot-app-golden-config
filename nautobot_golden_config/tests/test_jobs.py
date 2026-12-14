"""Tests for the Golden Config jobs.

Contract under test:
    - Devices are routed by the highest-weighted `GoldenConfigSetting` whose DynamicGroup
      matches them. Ties broken by name.
    - For a feature whose enable flag is `False` on the winning Setting, the device is
      skipped and a single `E3038` warning is emitted naming the winning Setting and weight.
    - If after filtering the per-job queryset is empty, a single `E3039` warning fires.
    - `ensure_git_repository` is called for every repo that needs syncing per the
      `get_repos_for_settings` contract; `gc_repo_push` receives only the repos eligible
      for push (enable-flag-gated, per repo type).
"""

import unittest
from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.choices import ApprovalWorkflowStateChoices, JobResultStatusChoices
from nautobot.apps.testing import TransactionTestCase, create_job_result_and_run_job
from nautobot.dcim.models import Device
from nautobot.extras.models import (
    ApprovalWorkflowDefinition,
    DynamicGroup,
    GitRepository,
    JobLogEntry,
    JobResult,
    Status,
)

from nautobot_golden_config import jobs
from nautobot_golden_config.models import ConfigPlan, GoldenConfigSetting
from nautobot_golden_config.tests.conftest import (
    create_device,
    create_job_result,
    create_orphan_device,
    dgs_gc_settings_and_job_repo_objects,
    enable_config_plan_approval,
)


def _pks(queryset):
    """Return the pks in `queryset`, which is how Nautobot hands a `MultiObjectVar` to a job."""
    return list(queryset.values_list("pk", flat=True))


def _sync_targets(mock_ensure):
    """Return the set of GitRepository instances `ensure_git_repository` was called with."""
    return {call.args[0] for call in mock_ensure.call_args_list}


def _push_targets(mock_push):
    """Return the set of GitRepository instances passed to `gc_repo_push`.

    Pairs with the `get_refreshed_repos` identity-passthrough patch — `current_repos`
    is the list of GitRepository instances rather than wrapped `GitRepo` objects.
    """
    if not mock_push.called:
        return set()
    return set(mock_push.call_args.kwargs.get("current_repos", []))


def _e30xx(job_result, code):
    """Return JobLogEntry messages whose text starts with the given error code on this JobResult.

    Prefix-match (not substring) so a message that references another code in its body —
    e.g. an E3039 summary that points back to the preceding E3038 entries — isn't double-counted.
    """
    return list(
        JobLogEntry.objects.filter(job_result=job_result, message__startswith=code).values_list("message", flat=True)
    )


def _disable_feature(setting_name, **flags):
    """Toggle one or more `enable_*` flags on a Setting by name (saves with `update`)."""
    GoldenConfigSetting.objects.filter(name=setting_name).update(**flags)


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch.object(jobs, "get_refreshed_repos", side_effect=list)
@patch.object(jobs, "gc_repo_push")
@patch.object(jobs, "ensure_git_repository")
class BackupJobContractTestCase(TransactionTestCase):
    """E3038 / E3039 / sync / push contract for `BackupJob`."""

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        self.backup_repo_1 = GitRepository.objects.get(name="test-backup-repo-1")
        self.backup_repo_2 = GitRepository.objects.get(name="test-backup-repo-2")
        super().setUp()

    def test_two_settings_both_enabled(self, mock_ensure, mock_push, *_):
        """Two devices, each in a different Setting; both Settings have backup enabled."""
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.all()),
        )

        self.assertEqual(_sync_targets(mock_ensure), {self.backup_repo_1, self.backup_repo_2})
        self.assertEqual(_push_targets(mock_push), {self.backup_repo_1, self.backup_repo_2})
        self.assertEqual(_e30xx(job_result, "E3038"), [])
        self.assertEqual(_e30xx(job_result, "E3039"), [])

    def test_enabled_setting_without_backup_repository_fails_with_e3018(self, *_):
        """A Setting with backup enabled and no backup repository fails the job with a coded error."""
        GoldenConfigSetting.objects.filter(name="test_name2").update(backup_repository=None)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.all()),
            fail_job_on_task_failure=True,
        )

        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        e3018s = JobLogEntry.objects.filter(job_result=job_result, message__contains="E3018")
        self.assertTrue(e3018s.exists())
        self.assertIn("backup_repository", e3018s.first().message)

    def test_disabled_setting_skips_device_but_still_syncs_repo(self, mock_ensure, mock_push, *_):
        """Setting 2 has backup disabled — device2 is skipped (E3038).

        Both Settings' backup_repos sync per the "Always sync" rule; only Setting 1's
        backup_repo is pushed because Setting 2 has the feature disabled.
        """
        _disable_feature("test_name2", enable_backup=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.all()),
        )

        self.assertEqual(_sync_targets(mock_ensure), {self.backup_repo_1, self.backup_repo_2})
        self.assertEqual(_push_targets(mock_push), {self.backup_repo_1})

        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn(self.device2.name, e3038s[0])
        self.assertIn("test_name2", e3038s[0])
        self.assertIn("weight 1000", e3038s[0])

    def test_all_settings_disabled_still_syncs_emits_e3039_no_push(self, mock_ensure, mock_push, *_):
        """Both Settings disabled — repos still sync (read-side stays fresh); no push; E3039 fires."""
        _disable_feature("test_name", enable_backup=False)
        _disable_feature("test_name2", enable_backup=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.all()),
        )

        self.assertEqual(_sync_targets(mock_ensure), {self.backup_repo_1, self.backup_repo_2})
        self.assertEqual(_push_targets(mock_push), set())

        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 2)
        e3039s = _e30xx(job_result, "E3039")
        self.assertEqual(len(e3039s), 1)
        self.assertIn("backup", e3039s[0].lower())
        self.assertIn("2 in-scope devices", e3039s[0])

    @patch.object(jobs, "get_job_filter")
    def test_no_devices_in_scope_emits_bare_e3039_with_no_e3038(self, mock_get_job_filter, *_):
        """`skipped_count == 0`: no device mapped to any Setting — bare E3039, no E3038."""
        mock_get_job_filter.return_value = Device.objects.none()

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.all()),
        )

        # Belt-and-suspenders: confirm the job actually ran to completion rather than silently
        # blowing up before reaching the E3039 emission site.
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS)

        # No E3038 — nothing was in scope to skip in the first place.
        self.assertEqual(_e30xx(job_result, "E3038"), [])
        e3039s = _e30xx(job_result, "E3039")
        self.assertEqual(len(e3039s), 1)
        self.assertIn("no devices in scope", e3039s[0].lower())


@patch("nautobot_golden_config.nornir_plays.config_intended.run_template", MagicMock(return_value="foo"))
@patch.object(jobs, "get_refreshed_repos", side_effect=list)
@patch.object(jobs, "gc_repo_push")
@patch.object(jobs, "ensure_git_repository")
class IntendedJobContractTestCase(TransactionTestCase):
    """E3038 / E3039 / sync / push contract for `IntendedJob`.

    Intended syncs both `intended_repository` and `jinja_repository` but only pushes
    `intended_repository` when `enable_intended=True`.
    """

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        self.intended_repo_1 = GitRepository.objects.get(name="test-intended-repo-1")
        self.intended_repo_2 = GitRepository.objects.get(name="test-intended-repo-2")
        self.jinja_repo = GitRepository.objects.get(name="test-jinja-repo-1")
        super().setUp()

    def test_two_settings_both_enabled(self, mock_ensure, mock_push, *_):
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="IntendedJob",
            device=_pks(Device.objects.all()),
        )

        # Both Settings share jinja_repo, so the sync set is {intended_1, intended_2, jinja}.
        self.assertEqual(
            _sync_targets(mock_ensure),
            {self.intended_repo_1, self.intended_repo_2, self.jinja_repo},
        )
        # Push contract: jinja is never pushed; both intended repos are pushed.
        self.assertEqual(_push_targets(mock_push), {self.intended_repo_1, self.intended_repo_2})
        self.assertEqual(_e30xx(job_result, "E3038"), [])
        self.assertEqual(_e30xx(job_result, "E3039"), [])

    def test_disabled_setting_skips_device_but_still_syncs_repos(self, mock_ensure, mock_push, *_):
        """Setting 2 has intended disabled — device2 skipped; all three repos still sync."""
        _disable_feature("test_name2", enable_intended=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="IntendedJob",
            device=_pks(Device.objects.all()),
        )

        # Sync covers both Settings' intended_repos plus the shared jinja_repo.
        self.assertEqual(
            _sync_targets(mock_ensure),
            {self.intended_repo_1, self.intended_repo_2, self.jinja_repo},
        )
        # Only the enabled Setting's intended_repo pushes; jinja never pushes.
        self.assertEqual(_push_targets(mock_push), {self.intended_repo_1})

        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn(self.device2.name, e3038s[0])
        self.assertIn("enable_intended=False", e3038s[0])

    def test_all_settings_disabled_still_syncs_emits_e3039_no_push(self, mock_ensure, mock_push, *_):
        _disable_feature("test_name", enable_intended=False)
        _disable_feature("test_name2", enable_intended=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="IntendedJob",
            device=_pks(Device.objects.all()),
        )

        # Repos still sync — both intended_repos plus jinja.
        self.assertEqual(
            _sync_targets(mock_ensure),
            {self.intended_repo_1, self.intended_repo_2, self.jinja_repo},
        )
        self.assertEqual(_push_targets(mock_push), set())
        self.assertEqual(len(_e30xx(job_result, "E3038")), 2)
        e3039s = _e30xx(job_result, "E3039")
        self.assertEqual(len(e3039s), 1)
        self.assertIn("intended", e3039s[0].lower())
        self.assertIn("2 in-scope devices", e3039s[0])


@patch("nautobot_golden_config.nornir_plays.config_compliance.run_compliance", MagicMock(return_value="foo"))
@patch.object(jobs, "get_refreshed_repos", side_effect=list)
@patch.object(jobs, "gc_repo_push")
@patch.object(jobs, "ensure_git_repository")
class ComplianceJobContractTestCase(TransactionTestCase):
    """Compliance syncs both backup + intended repos but never pushes."""

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        self.backup_repo_1 = GitRepository.objects.get(name="test-backup-repo-1")
        self.backup_repo_2 = GitRepository.objects.get(name="test-backup-repo-2")
        self.intended_repo_1 = GitRepository.objects.get(name="test-intended-repo-1")
        self.intended_repo_2 = GitRepository.objects.get(name="test-intended-repo-2")
        super().setUp()

    def test_two_settings_both_enabled_never_pushes(self, mock_ensure, mock_push, *_):
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=_pks(Device.objects.all()),
        )

        self.assertEqual(
            _sync_targets(mock_ensure),
            {self.backup_repo_1, self.backup_repo_2, self.intended_repo_1, self.intended_repo_2},
        )
        # Compliance never pushes — gc_repo_push is still invoked, but with no repos.
        self.assertEqual(_push_targets(mock_push), set())
        self.assertEqual(_e30xx(job_result, "E3038"), [])

    def test_disabled_compliance_skips_device_but_still_syncs_all_repos(self, mock_ensure, _mock_push, *_):
        """Setting 2 has compliance disabled — device2 is skipped (E3038).

        Compliance reads from both backup_repo and intended_repo so per the "Always sync"
        rule both Settings' repos must still sync (even for the disabled Setting).
        """
        _disable_feature("test_name2", enable_compliance=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="ComplianceJob",
            device=_pks(Device.objects.all()),
        )

        self.assertEqual(
            _sync_targets(mock_ensure),
            {self.backup_repo_1, self.backup_repo_2, self.intended_repo_1, self.intended_repo_2},
        )

        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn("compliance", e3038s[0])
        self.assertIn(self.device2.name, e3038s[0])


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_intended.run_template", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_compliance.run_compliance", MagicMock(return_value="foo"))
@patch.object(jobs, "get_refreshed_repos", side_effect=list)
@patch.object(jobs, "gc_repo_push")
@patch.object(jobs, "ensure_git_repository")
class AllGoldenConfigContractTestCase(TransactionTestCase):
    """Single-device "All Jobs": disabled plays emit E3038 naming the device; E3039 is suppressed."""

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    def test_all_features_enabled_runs_all_plays(self, mock_ensure, mock_push, *_):
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllGoldenConfig",
            device=self.device.id,
        )

        # Sync union of backup_repo_1, intended_repo_1, jinja_repo (device only owned by Setting 1).
        synced = _sync_targets(mock_ensure)
        self.assertIn(GitRepository.objects.get(name="test-backup-repo-1"), synced)
        self.assertIn(GitRepository.objects.get(name="test-intended-repo-1"), synced)
        self.assertIn(GitRepository.objects.get(name="test-jinja-repo-1"), synced)

        # Push backup + intended; jinja never pushed.
        pushed = _push_targets(mock_push)
        self.assertEqual(
            pushed,
            {
                GitRepository.objects.get(name="test-backup-repo-1"),
                GitRepository.objects.get(name="test-intended-repo-1"),
            },
        )
        self.assertEqual(_e30xx(job_result, "E3039"), [])

    def test_backup_disabled_logs_only_e3038_for_single_device(self, _mock_ensure, mock_push, *_):
        """Single-device job: the lone device is named by E3038 — E3039 is suppressed as redundant."""
        _disable_feature("test_name", enable_backup=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllGoldenConfig",
            device=self.device.id,
        )

        # E3038 names the skipped device for the backup play; E3039 stays silent for single-device.
        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn("backup", e3038s[0])
        self.assertEqual(_e30xx(job_result, "E3039"), [])

        # Push set excludes backup_repo; intended_repo is still pushed.
        pushed = _push_targets(mock_push)
        self.assertNotIn(GitRepository.objects.get(name="test-backup-repo-1"), pushed)
        self.assertIn(GitRepository.objects.get(name="test-intended-repo-1"), pushed)

    def test_all_features_disabled_single_device_emits_three_e3038s_no_e3039(self, _mock_ensure, mock_push, *_):
        """Single-device job with all features off: 3 E3038s (one per play), no E3039s, no push."""
        _disable_feature(
            "test_name",
            enable_backup=False,
            enable_intended=False,
            enable_compliance=False,
        )

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllGoldenConfig",
            device=self.device.id,
        )

        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 3)
        # Each play must have produced its own E3038 — not just three messages that happen
        # to start with the code. Pin each feature name to its own message.
        joined = "\n".join(e3038s)
        for feature in ("backup", "intended", "compliance"):
            self.assertIn(f"skipped for {feature} job", joined)
        self.assertEqual(_e30xx(job_result, "E3039"), [])
        self.assertEqual(_push_targets(mock_push), set())


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_intended.run_template", MagicMock(return_value="foo"))
@patch("nautobot_golden_config.nornir_plays.config_compliance.run_compliance", MagicMock(return_value="foo"))
@patch.object(jobs, "get_refreshed_repos", side_effect=list)
@patch.object(jobs, "gc_repo_push")
@patch.object(jobs, "ensure_git_repository")
class AllDevicesGoldenConfigContractTestCase(TransactionTestCase):
    """Multi-device "All Jobs" mirrors single-device behavior across both settings."""

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        super().setUp()

    def test_two_settings_both_enabled(self, mock_ensure, mock_push, *_):
        create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllDevicesGoldenConfig",
            device=_pks(Device.objects.all()),
        )

        synced = _sync_targets(mock_ensure)
        self.assertEqual(
            synced,
            {
                GitRepository.objects.get(name="test-backup-repo-1"),
                GitRepository.objects.get(name="test-backup-repo-2"),
                GitRepository.objects.get(name="test-intended-repo-1"),
                GitRepository.objects.get(name="test-intended-repo-2"),
                GitRepository.objects.get(name="test-jinja-repo-1"),
            },
        )
        pushed = _push_targets(mock_push)
        self.assertEqual(
            pushed,
            {
                GitRepository.objects.get(name="test-backup-repo-1"),
                GitRepository.objects.get(name="test-backup-repo-2"),
                GitRepository.objects.get(name="test-intended-repo-1"),
                GitRepository.objects.get(name="test-intended-repo-2"),
            },
        )

    def test_disabled_features_per_setting(self, _mock_ensure, mock_push, *_):
        """Setting 1 disables backup; Setting 2 disables intended.

        Result: backup_repo_1 is not pushed but backup_repo_2 is; intended_repo_1 is pushed
        but intended_repo_2 is not. Both devices still produce two warnings (one E3038 each per
        play that filters them out).
        """
        _disable_feature("test_name", enable_backup=False)
        _disable_feature("test_name2", enable_intended=False)

        create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="AllDevicesGoldenConfig",
            device=_pks(Device.objects.all()),
        )

        pushed = _push_targets(mock_push)
        self.assertNotIn(GitRepository.objects.get(name="test-backup-repo-1"), pushed)
        self.assertIn(GitRepository.objects.get(name="test-backup-repo-2"), pushed)
        self.assertIn(GitRepository.objects.get(name="test-intended-repo-1"), pushed)
        self.assertNotIn(GitRepository.objects.get(name="test-intended-repo-2"), pushed)


@patch("nautobot_golden_config.nornir_plays.config_backup.run_backup", MagicMock(return_value="foo"))
@patch.object(jobs, "get_refreshed_repos", side_effect=list)
@patch.object(jobs, "gc_repo_push")
@patch.object(jobs, "ensure_git_repository")
class WeightPrecedenceTestCase(TransactionTestCase):
    """Highest-weighted Setting wins, with no per-feature fallback to lower-weighted Settings."""

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        # Wipe singletons + repos created by the device factory's signals.
        GoldenConfigSetting.objects.all().delete()

        # Build two overlapping DynamicGroups that both contain `self.device`.
        dg_high = DynamicGroup.objects.create(
            name="weight-precedence-high",
            content_type=ContentType.objects.get_for_model(Device),
            filter={"name": [self.device.name]},
        )
        dg_low = DynamicGroup.objects.create(
            name="weight-precedence-low",
            content_type=ContentType.objects.get_for_model(Device),
            filter={"name": [self.device.name]},
        )

        self.backup_repo_high = GitRepository.objects.create(
            name="weight-test-backup-high",
            slug="weight-test-backup-high",
            remote_url="http://example.com/high.git",
            branch="main",
            provided_contents=["nautobot_golden_config.backupconfigs"],
        )
        self.backup_repo_low = GitRepository.objects.create(
            name="weight-test-backup-low",
            slug="weight-test-backup-low",
            remote_url="http://example.com/low.git",
            branch="main",
            provided_contents=["nautobot_golden_config.backupconfigs"],
        )

        # high-weight Setting: backup DISABLED (so device should be skipped despite low-weight enabling backup).
        self.setting_high = GoldenConfigSetting.objects.create(
            name="weight-high",
            slug="weight-high",
            weight=2000,
            dynamic_group=dg_high,
            backup_repository=self.backup_repo_high,
            backup_path_template="{{obj.name}}.cfg",
            enable_backup=False,
            enable_intended=False,
            enable_compliance=False,
        )
        self.setting_low = GoldenConfigSetting.objects.create(
            name="weight-low",
            slug="weight-low",
            weight=500,
            dynamic_group=dg_low,
            backup_repository=self.backup_repo_low,
            backup_path_template="{{obj.name}}.cfg",
            enable_backup=True,
            enable_intended=False,
            enable_compliance=False,
        )
        super().setUp()

    def test_disabled_high_weight_setting_blocks_device_even_when_low_weight_enables(self, mock_ensure, mock_push, *_):
        """The high-weight Setting has backup disabled — device must be skipped (E3038 names it).

        Per the "Always sync" rule, both Settings' backup_repos still sync. Push: high-weight
        is disabled (no push); low-weight is enabled, so its repo lands in the push list — the
        actual push is a no-op since no device wrote to it.
        """
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.filter(pk=self.device.pk)),
        )

        self.assertEqual(_sync_targets(mock_ensure), {self.backup_repo_high, self.backup_repo_low})
        # Push set follows enable flag, not winner; the low-weight push is a no-op.
        self.assertEqual(_push_targets(mock_push), {self.backup_repo_low})

        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        # E3038 names the winning (high-weight) Setting, not the low-weight loser.
        self.assertIn("weight-high", e3038s[0])
        self.assertIn("weight 2000", e3038s[0])
        self.assertNotIn("weight-low", e3038s[0])

    def test_enabled_high_weight_setting_owns_device(self, mock_ensure, mock_push, *_):
        """Flip the high-weight Setting to enabled — device routes through it."""
        GoldenConfigSetting.objects.filter(name="weight-high").update(enable_backup=True)

        create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.filter(pk=self.device.pk)),
        )

        # Both Settings' repos sync (always-sync rule).
        self.assertEqual(_sync_targets(mock_ensure), {self.backup_repo_high, self.backup_repo_low})
        # Both Settings have enable_backup=True so both repos are in the push list. The
        # high-weight Setting owns the device's write; the low-weight push is a no-op.
        self.assertEqual(_push_targets(mock_push), {self.backup_repo_high, self.backup_repo_low})


class GenerateConfigPlansContractTestCase(TransactionTestCase):
    """`enable_plan` on the winning Setting gates per-device plan generation.

    Devices whose winning Setting has `enable_plan=False` are dropped and named in an
    E3038 entry; runs with no eligible devices emit a single E3039 (suppressed when only
    one device was filtered — the E3038 already named it).
    """

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        self.captured_names = []
        super().setUp()

    def _run(self, devices=None):
        # Reroute the captured list onto a shared mutable holder so the patched method can
        # write through to it (the bound method runs against a fresh Job instance each call).
        captured = self.captured_names

        def _record(this_self):
            captured.extend(sorted(this_self._device_qs.values_list("name", flat=True)))  # pylint: disable=protected-access

        with (
            patch.object(jobs.GenerateConfigPlans, "_generate_config_plan_from_manual", _record),
            patch.object(jobs.GenerateConfigPlans, "_validate_approval_workflows", MagicMock()),
        ):
            return create_job_result_and_run_job(
                module="nautobot_golden_config.jobs",
                name="GenerateConfigPlans",
                plan_type="manual",
                commands="placeholder",
                device=_pks(devices if devices is not None else Device.objects.all()),
            )

    def test_both_settings_enabled_runs_for_all_devices(self):
        job_result = self._run()

        self.assertEqual(self.captured_names, ["foobaz", "foobaz2"])
        self.assertEqual(_e30xx(job_result, "E3038"), [])
        self.assertEqual(_e30xx(job_result, "E3039"), [])

    def test_disabled_setting_skips_device_with_e3038(self):
        """Setting 2 has plan disabled — device2 is skipped (E3038), device1 still runs."""
        _disable_feature("test_name2", enable_plan=False)

        job_result = self._run()

        self.assertEqual(self.captured_names, ["foobaz"])
        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn(self.device2.name, e3038s[0])
        self.assertIn("test_name2", e3038s[0])
        self.assertIn("enable_plan=False", e3038s[0])
        # Only one device filtered → E3039 is suppressed (the E3038 already named it).
        self.assertEqual(_e30xx(job_result, "E3039"), [])

    def test_all_settings_disabled_emits_e3038s_plus_e3039_no_run(self):
        _disable_feature("test_name", enable_plan=False)
        _disable_feature("test_name2", enable_plan=False)

        job_result = self._run()

        self.assertEqual(self.captured_names, [])
        self.assertEqual(len(_e30xx(job_result, "E3038")), 2)
        e3039s = _e30xx(job_result, "E3039")
        self.assertEqual(len(e3039s), 1)
        self.assertIn("plan", e3039s[0].lower())
        self.assertIn("2 in-scope devices", e3039s[0])

    def test_single_device_disabled_emits_only_e3038(self):
        """Single-device run with plan disabled: E3038 names the device; E3039 stays silent."""
        _disable_feature("test_name", enable_plan=False)

        job_result = self._run(devices=Device.objects.filter(pk=self.device.pk))

        self.assertEqual(self.captured_names, [])
        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn(self.device.name, e3038s[0])
        self.assertEqual(_e30xx(job_result, "E3039"), [])


def _plan_for(device, commands="hostname x"):
    """Create a ConfigPlan attached to a fresh JobResult, ready for deploy."""
    return ConfigPlan.objects.create(
        device=device,
        plan_type="manual",
        config_set=commands,
        status=Status.objects.get(name="Not Deployed"),
        plan_result=create_job_result(),
    )


@patch("nautobot_golden_config.jobs.config_deployment")
class DeployConfigPlansContractTestCase(TransactionTestCase):
    """`enable_deploy` on the winning Setting gates per-device deployment.

    `config_deployment` is patched so we can inspect the `config_plan` queryset it
    would receive without exercising Nornir. The mixin's E3038 / E3039 contract is mirrored.
    """

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        self.device2 = create_orphan_device(name="foobaz2")
        dgs_gc_settings_and_job_repo_objects()
        self.plan1 = _plan_for(self.device)
        self.plan2 = _plan_for(self.device2)
        super().setUp()

    def test_both_settings_enabled_passes_all_plans_to_deployment(self, mock_deploy):
        create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="DeployConfigPlans",
            config_plan=_pks(ConfigPlan.objects.all()),
        )

        self.assertEqual(mock_deploy.call_count, 1)
        # The Job instance passed in stores the filtered queryset under .data["config_plan"].
        job_arg = mock_deploy.call_args.args[0]
        deployed_ids = set(job_arg.data["config_plan"].values_list("pk", flat=True))
        self.assertEqual(deployed_ids, {self.plan1.pk, self.plan2.pk})

    def test_disabled_setting_drops_plan_and_logs_e3038(self, mock_deploy):
        """Setting 2 has deploy disabled — plan2 is dropped before reaching deployment."""
        _disable_feature("test_name2", enable_deploy=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="DeployConfigPlans",
            config_plan=_pks(ConfigPlan.objects.all()),
        )

        self.assertEqual(mock_deploy.call_count, 1)
        job_arg = mock_deploy.call_args.args[0]
        self.assertEqual(set(job_arg.data["config_plan"].values_list("pk", flat=True)), {self.plan1.pk})

        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn(self.device2.name, e3038s[0])
        self.assertIn("test_name2", e3038s[0])
        self.assertIn("weight 1000", e3038s[0])
        self.assertIn("enable_deploy=False", e3038s[0])

    def test_all_settings_disabled_skips_deployment_entirely(self, mock_deploy):
        _disable_feature("test_name", enable_deploy=False)
        _disable_feature("test_name2", enable_deploy=False)

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="DeployConfigPlans",
            config_plan=_pks(ConfigPlan.objects.all()),
        )

        # No plans eligible → config_deployment must not be invoked.
        self.assertEqual(mock_deploy.call_count, 0)
        self.assertEqual(len(_e30xx(job_result, "E3038")), 2)
        e3039s = _e30xx(job_result, "E3039")
        self.assertEqual(len(e3039s), 1)
        self.assertIn("deploy", e3039s[0].lower())

    def test_all_devices_out_of_scope_emits_e3038_per_device_and_e3039_summary(self, mock_deploy):
        """Deleting all Settings leaves both plans' devices with no winning Setting.

        Each device gets an E3038 carrying the `no eligible Golden Config Setting` wording.
        Because `skipped_count == 2` (> 1), the >1-skipped E3039 variant fires — *not* the
        bare `no devices in scope` form (that one requires an empty input device set, which
        `MultiObjectVar(required=True)` makes structurally unreachable for this job).
        """
        GoldenConfigSetting.objects.all().delete()

        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="DeployConfigPlans",
            config_plan=_pks(ConfigPlan.objects.all()),
        )

        self.assertEqual(mock_deploy.call_count, 0)
        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 2)
        for msg in e3038s:
            self.assertIn("no eligible Golden Config Setting", msg)
        e3039s = _e30xx(job_result, "E3039")
        self.assertEqual(len(e3039s), 1)
        self.assertIn("none of the 2 selected devices are in scope of any Golden Config Setting", e3039s[0])


@patch("nautobot_golden_config.jobs.config_deployment")
class DeployConfigPlanJobButtonReceiverContractTestCase(TransactionTestCase):
    """The Job Button path applies the same `enable_deploy` gate as the main job."""

    databases = ("default", "job_logs")

    def setUp(self):
        self.device = create_device(name="foobaz")
        dgs_gc_settings_and_job_repo_objects()
        # See note in DeployConfigPlansContractTestCase.setUp — dev env defaults enable_deploy=False.
        GoldenConfigSetting.objects.all().update(enable_deploy=True)
        self.plan = _plan_for(self.device)
        super().setUp()

    def _run_receiver(self):
        return create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="DeployConfigPlanJobButtonReceiver",
            object_pk=str(self.plan.pk),
            object_model_name="nautobot_golden_config.configplan",
        )

    def test_enabled_winning_setting_invokes_deployment(self, mock_deploy):
        self._run_receiver()

        self.assertEqual(mock_deploy.call_count, 1)
        job_arg = mock_deploy.call_args.args[0]
        deployed_ids = set(job_arg.data["config_plan"].values_list("pk", flat=True))
        self.assertEqual(deployed_ids, {self.plan.pk})

    def test_disabled_winning_setting_skips_deployment_and_logs_e3038(self, mock_deploy):
        _disable_feature("test_name", enable_deploy=False)

        job_result = self._run_receiver()

        self.assertEqual(mock_deploy.call_count, 0)
        e3038s = _e30xx(job_result, "E3038")
        self.assertEqual(len(e3038s), 1)
        self.assertIn(self.device.name, e3038s[0])
        self.assertIn("test_name", e3038s[0])
        self.assertIn("weight 1000", e3038s[0])
        self.assertIn("enable_deploy=False", e3038s[0])
        # Single-device skip → the lone E3038 already names the device, so E3039 stays silent.
        self.assertEqual(_e30xx(job_result, "E3039"), [])


class GCRepoPushEmptyCommitTestCase(unittest.TestCase):
    """Test gc_repo_push() does not push when there is nothing to commit (issue #848)."""

    def _build_job_and_repos(self):
        """Build a mock job and a single-repo `current_repos` list."""
        job = MagicMock()
        job.Meta.name = "Backup Configurations"
        repo_obj = MagicMock()
        return job, repo_obj, [repo_obj]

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
                    device=_pks(Device.objects.filter(name=self.device.name)),
                    debug=debug,
                )
                debug_entries = JobLogEntry.objects.filter(job_result=job_result, log_level="debug")
                self.assertEqual(debug_entries.exists(), debug)

    def test_log_level_does_not_leak_to_later_jobs(self):
        """A later job in the same module still records debug entries after a run without `debug`."""
        create_job_result_and_run_job(
            module="nautobot_golden_config.jobs",
            name="BackupJob",
            device=_pks(Device.objects.filter(name=self.device.name)),
            debug=False,
        )
        job_result = create_job_result_and_run_job(
            module="nautobot_golden_config.jobs", name="SyncGoldenConfigWithDynamicGroups"
        )
        self.assertTrue(JobLogEntry.objects.filter(job_result=job_result, log_level="debug").exists())


class GCJobHelperSwallowedExceptionTestCase(unittest.TestCase):
    """Test gc_job_helper() logs unexpected exceptions it does not re-raise (issue #1128)."""

    def _run(self, error, **kwargs):
        """Run a gc_job_helper wrapped function that raises `error` and return the mock job."""
        job = MagicMock()

        @jobs.gc_job_helper
        def run(self, *args, **kwargs):  # pylint: disable=unused-argument
            raise error

        with patch.object(jobs, "get_refreshed_repos", return_value=[]), patch.object(jobs, "gc_repo_push") as push:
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

    def test_run_all_plays_logs_unexpected_exception(self):
        """The run-all jobs log an unexpected exception from a play and continue with the remaining plays."""
        job = MagicMock()
        job._get_filtered_queryset.return_value = (MagicMock(), MagicMock())  # pylint: disable=protected-access
        with (
            patch.object(jobs, "config_intended", side_effect=RuntimeError("time limit"), __name__="config_intended"),
            patch.object(jobs, "config_backup", __name__="config_backup") as backup,
            patch.object(jobs, "config_compliance", __name__="config_compliance") as compliance,
        ):
            # pylint: disable-next=protected-access
            jobs.GoldenConfigJobMixin._run_all_plays(job, {"fail_job_on_task_failure": False})
        logged = [call.args[0] for call in job.logger.error.call_args_list]
        self.assertTrue(any("E3001" in message and "time limit" in message for message in logged))
        backup.assert_called_once_with(job)
        compliance.assert_called_once_with(job)
