import json

from django.db import migrations, models


def jsonify(apps, schedma_editor):
    """Converts textfield to json in preparation for migration."""
    ConfigCompliance = apps.get_model("nautobot_golden_config", "ConfigCompliance")
    queryset = ConfigCompliance.objects.all()
    attrs = ["actual", "extra", "intended", "missing"]
    for i in queryset:
        for attr in attrs:
            # Empty strings must be encoded too, `''` is not valid JSON.
            setattr(i, attr, json.dumps(getattr(i, attr)))
        i.save()


def unjsonify(apps, schema_editor):
    """Unwrap JSON-encoded strings after the fields are converted back to text."""
    ConfigCompliance = apps.get_model("nautobot_golden_config", "ConfigCompliance")
    attrs = ["actual", "extra", "intended", "missing"]
    for i in ConfigCompliance.objects.all():
        changed = False
        for attr in attrs:
            value = getattr(i, attr)
            if not value:
                continue
            try:
                loaded = json.loads(value)
            except (TypeError, ValueError):
                continue
            if isinstance(loaded, str):
                setattr(i, attr, loaded)
                changed = True
        if changed:
            i.save()


class Migration(migrations.Migration):
    dependencies = [
        ("nautobot_golden_config", "0004_auto_20210616_2234"),
    ]

    operations = [
        migrations.RunPython(code=jsonify, reverse_code=unjsonify),
        migrations.AlterField(
            model_name="compliancerule",
            name="match_config",
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="configcompliance",
            name="actual",
            field=models.JSONField(blank=True),
        ),
        migrations.AlterField(
            model_name="configcompliance",
            name="extra",
            field=models.JSONField(blank=True),
        ),
        migrations.AlterField(
            model_name="configcompliance",
            name="intended",
            field=models.JSONField(blank=True),
        ),
        migrations.AlterField(
            model_name="configcompliance",
            name="missing",
            field=models.JSONField(blank=True),
        ),
    ]
