from django.db import migrations

from nautobot_golden_config.choices import ComplianceRuleConfigTypeChoice


def convert_custom_compliance_rules(apps, schema_editor):
    """
    Convert custom compliance rules by rewriting `config_type` if defined as `custom` to custom_compliance bool.
    All custom rules are to be rewritten into TYPE_CLI
    """
    ComplianceRule = apps.get_model("nautobot_golden_config", "ComplianceRule")

    compliance_rules = ComplianceRule.objects.filter(config_type="custom")

    for compliance_rule in compliance_rules:
        compliance_rule.config_type = ComplianceRuleConfigTypeChoice.TYPE_CLI
        compliance_rule.custom_compliance = True
        compliance_rule.save()


def revert_custom_compliance_rules(apps, schema_editor):
    """
    Convert custom compliance rules back to `config_type` `custom`.
    """
    ComplianceRule = apps.get_model("nautobot_golden_config", "ComplianceRule")

    ComplianceRule.objects.filter(custom_compliance=True).update(config_type="custom")


class Migration(migrations.Migration):
    dependencies = [
        ("nautobot_golden_config", "0023_alter_custom_compliance"),
    ]

    operations = [
        migrations.RunPython(code=convert_custom_compliance_rules, reverse_code=revert_custom_compliance_rules),
    ]
