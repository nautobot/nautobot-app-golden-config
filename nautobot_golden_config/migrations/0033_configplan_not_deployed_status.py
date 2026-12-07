from django.db import migrations

RETIRED_STATUS_NAMES = ["Approved", "Not Approved"]


def move_plans_to_not_deployed(apps, schema_editor):
    """Move Config Plans from the `Approved` and `Not Approved` statuses to `Not Deployed`."""
    ConfigPlan = apps.get_model("nautobot_golden_config", "ConfigPlan")  # pylint: disable=invalid-name
    ContentType = apps.get_model("contenttypes", "ContentType")  # pylint: disable=invalid-name
    Status = apps.get_model("extras", "Status")  # pylint: disable=invalid-name

    config_plan_type = ContentType.objects.get_for_model(ConfigPlan)
    not_deployed, _ = Status.objects.get_or_create(
        name="Not Deployed",
        defaults={"description": "Config deployment has not started", "color": "03a9f4"},
    )
    not_deployed.content_types.add(config_plan_type)

    ConfigPlan.objects.filter(status__name__in=RETIRED_STATUS_NAMES).update(status=not_deployed)
    for status in Status.objects.filter(name__in=RETIRED_STATUS_NAMES):
        status.content_types.remove(config_plan_type)


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("extras", "0127_approval_workflow_models"),
        ("nautobot_golden_config", "0032_goldenconfigsetting_config_plan_approval_workflow"),
    ]

    operations = [
        migrations.RunPython(move_plans_to_not_deployed, migrations.RunPython.noop),
    ]
