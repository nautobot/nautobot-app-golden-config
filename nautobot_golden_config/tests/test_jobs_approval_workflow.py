"""Test the Config Plan approval workflow requirements of the Generate and Deploy Config Plans jobs."""

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.choices import ApprovalWorkflowStateChoices, JobResultStatusChoices
from nautobot.apps.testing import TransactionTestCase, create_job_result_and_run_job
from nautobot.extras.models import ApprovalWorkflowDefinition, JobLogEntry, JobResult, Status

from nautobot_golden_config.models import ConfigPlan, GoldenConfigSetting
from nautobot_golden_config.tests.conftest import (
    create_device,
    dgs_gc_settings_and_job_repo_objects,
    enable_config_plan_approval,
)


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
