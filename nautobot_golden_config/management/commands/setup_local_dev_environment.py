"""Quickly deploy a local lab environment for developing on the Golden Config app."""

import os

from constance import config as constance_config
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS
from django.db.utils import IntegrityError
from nautobot.apps.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer, Platform
from nautobot.extras.models import (
    ConfigContext,
    DynamicGroup,
    GitRepository,
    GraphQLQuery,
    Job,
    Role,
    Secret,
    SecretsGroup,
    SecretsGroupAssociation,
    Status,
)

from nautobot_golden_config.choices import RemediationTypeChoice
from nautobot_golden_config.models import (
    ComplianceFeature,
    ComplianceRule,
    ConfigRemove,
    GoldenConfigSetting,
    RemediationSetting,
)

MANUFACTURER_NAME = "Nokia"
PLATFORM_NAME = "srlinux"
NETWORK_DRIVER = "nokia_srl"
DEVICE_TYPE_MODEL = "srlinux"
DEVICE_NAME_PREFIX = "srl"

# Environment variables (set in development/creds.env) that describe the GitHub repository used for backups,
# intended configs and templates. Nautobot reads the username and token through `environment-variable` Secrets.
GIT_ENV_VARS = ("LAB_GIT_URL", "LAB_GIT_USERNAME", "LAB_GIT_TOKEN")

# The lab devices are backed up with `info flat`, so every config line starts with `set / ...`.
# A compliance feature matches all lines that start with its prefix.
COMPLIANCE_FEATURES = {
    "DNS": "set / system dns",
    "NTP": "set / system ntp",
    "SNMP": "set / system snmp",
}

# SR Linux salts the user password hash and encrypts SNMP community strings with a per-device key, so these
# lines differ between devices and boots. They are removed from backups to keep compliance deterministic.
CONFIG_REMOVE_RULES = {
    "User passwords": r"^set / system aaa authentication user \S+ password .*\n",
    "SNMP community strings": r"^set / system snmp access-group \S+ community-entry \S+ community .*\n",
}

# netutils and hier_config have no SR Linux entries yet. These extra mappings make Golden Config
# parse the flat `set` config with the indentation-free `linux` parser and remediate it with the
# hier_config `nokia_srl` driver (hier_config >= 3.6.1).
NETWORK_DRIVER_MAPPINGS = {
    "netutils_parser": "linux",
    "hier_config": "nokia_srl",
}

INTERFACES = [
    {"name": "ethernet-1/1", "type": "100base-tx"},
    {"name": "ethernet-1/2", "type": "100base-tx"},
    {"name": "lo0", "type": "virtual"},
    {"name": "mgmt0", "type": "100base-tx", "mgmt_only": True},
]

GRAPHQL_QUERY = """
query ($device_id: ID!) {
  device(id: $device_id) {
    config_context
    hostname: name
    interfaces {
      name
    }
    device_type { model }
    role { name }
    platform { name }
    location { name }
    tags { name }
  }
}
"""


class Command(BaseCommand):
    """Populate the database with default static data to use in a local dev environment."""

    help = __doc__

    def add_arguments(self, parser):  # noqa: D102
        parser.add_argument(
            "--database",
            default=DEFAULT_DB_ALIAS,
            help='The database to generate the test data in. Defaults to the "default" database.',
        )
        parser.add_argument(
            "--device-count",
            type=int,
            default=2,
            help="Define how many lab devices to create. Defaults to 2, which matches docker-compose.nokia.dev.yml.",
        )

    def _configure_network_drivers(self):
        """Register the SR Linux driver mappings and the netmiko framework in Constance."""
        network_drivers = dict(constance_config.NETWORK_DRIVERS or {})
        for tool_name, driver in NETWORK_DRIVER_MAPPINGS.items():
            network_drivers[tool_name] = {**network_drivers.get(tool_name, {}), NETWORK_DRIVER: driver}
        constance_config.NETWORK_DRIVERS = network_drivers

        framework_key = "nautobot_golden_config__DEFAULT_FRAMEWORK"
        default_framework = dict(getattr(constance_config, framework_key) or {})
        default_framework[NETWORK_DRIVER] = "netmiko"
        setattr(constance_config, framework_key, default_framework)
        self.stdout.write(self.style.SUCCESS("Network driver mappings and default framework configured"))

    def _create_git_repository(self, db):
        """Create the Secrets and the Git Repository that point at the developer's GitHub repository."""
        secrets_group, _ = SecretsGroup.objects.using(db).get_or_create(name="Lab Git Credentials")
        secret_definitions = (
            (SecretsGroupSecretTypeChoices.TYPE_USERNAME, "LAB_GIT_USERNAME"),
            (SecretsGroupSecretTypeChoices.TYPE_TOKEN, "LAB_GIT_TOKEN"),
        )
        for secret_type, env_var in secret_definitions:
            secret, _ = Secret.objects.using(db).get_or_create(
                name=f"Lab Git {secret_type.title()}",
                defaults={"provider": "environment-variable", "parameters": {"variable": env_var}},
            )
            SecretsGroupAssociation.objects.using(db).get_or_create(
                secrets_group=secrets_group,
                access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP,
                secret_type=secret_type,
                defaults={"secret": secret},
            )
        self.stdout.write(self.style.SUCCESS(f"Secrets Group {secrets_group} created"))

        git_repo_obj, _ = GitRepository.objects.using(db).get_or_create(
            name="lab",
            defaults={
                "remote_url": os.environ["LAB_GIT_URL"],
                "branch": "main",
                "secrets_group": secrets_group,
                "provided_contents": [
                    "nautobot_golden_config.backupconfigs",
                    "nautobot_golden_config.jinjatemplate",
                    "nautobot_golden_config.intendedconfigs",
                ],
            },
        )
        self.stdout.write(self.style.SUCCESS(f"Git Repository {git_repo_obj} created"))
        return git_repo_obj

    def _deploy_local_lab(self, db, devices):  # pylint: disable=too-many-locals,too-many-statements
        """Deploy a local lab environment for developing on the Golden Config app."""
        status_active_obj = Status.objects.get(name="Active")
        ct_device_obj = ContentType.objects.get(model="device")

        # --- 1. Create LocationType and Location --- #
        try:
            location_type_obj, _ = LocationType.objects.using(db).get_or_create(name="Main")
            location_type_obj.content_types.add(ct_device_obj)
            location_type_obj.validated_save()
            self.stdout.write(self.style.SUCCESS(f"Location Type {location_type_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Location Type"))

        try:
            location_obj, _ = Location.objects.using(db).get_or_create(
                name="Data Center 1", location_type=location_type_obj, status=status_active_obj
            )
            self.stdout.write(self.style.SUCCESS(f"Location {location_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Location"))

        # --- 2. Device Role --- #
        try:
            role_obj, _ = Role.objects.using(db).get_or_create(name="Lab Leaf", color="0000ff")
            role_obj.content_types.add(ct_device_obj)
            role_obj.validated_save()
            self.stdout.write(self.style.SUCCESS(f"Device Role {role_obj} created"))
        except IntegrityError:
            self.stdout.write(self.style.ERROR("Error creating Device Role"))

        # --- 3. Manufacturer --- #
        try:
            mfg_obj, _ = Manufacturer.objects.using(db).get_or_create(name=MANUFACTURER_NAME)
            self.stdout.write(self.style.SUCCESS(f"Manufacturer {mfg_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Manufacturer"))

        # --- 4. Platform --- #
        try:
            platform_obj, _ = Platform.objects.using(db).get_or_create(
                name=PLATFORM_NAME, manufacturer=mfg_obj, network_driver=NETWORK_DRIVER
            )
            self.stdout.write(self.style.SUCCESS(f"Platform {platform_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Platform"))

        # --- 5. Device Type and Interfaces --- #
        try:
            device_type_obj, _ = DeviceType.objects.using(db).get_or_create(
                model=DEVICE_TYPE_MODEL, manufacturer=mfg_obj
            )
            for interface in INTERFACES:
                device_type_obj.interface_templates.get_or_create(
                    name=interface["name"],
                    defaults={"type": interface["type"], "mgmt_only": interface.get("mgmt_only", False)},
                )
            device_type_obj.validated_save()
            self.stdout.write(self.style.SUCCESS(f"Device Type {device_type_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Device Type and Interfaces"))

        # --- 6. Devices --- #
        device_objects = []
        try:
            for device_name in devices:
                device_obj, _ = Device.objects.using(db).get_or_create(
                    name=device_name,
                    device_type=device_type_obj,
                    role=role_obj,
                    platform=platform_obj,
                    location=location_obj,
                    status=status_active_obj,
                )
                device_objects.append(device_obj)
            self.stdout.write(self.style.SUCCESS(f"Devices {', '.join([d.name for d in device_objects])} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Devices"))

        # --- 7. Backup command --- #
        # nornir-nautobot backs up SR Linux with `info` by default. The lab uses the flat `set` format instead.
        try:
            config_context_obj, _ = ConfigContext.objects.using(db).get_or_create(
                name="Lab SR Linux config command", defaults={"data": {"config_command": "info flat"}}
            )
            config_context_obj.platforms.add(platform_obj)
            self.stdout.write(self.style.SUCCESS(f"Config Context {config_context_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Config Context"))

        # --- 8. Backup line removal --- #
        try:
            for rule_name, regex in CONFIG_REMOVE_RULES.items():
                config_remove_obj, _ = ConfigRemove.objects.using(db).get_or_create(
                    name=rule_name, platform=platform_obj, defaults={"regex": regex}
                )
                self.stdout.write(self.style.SUCCESS(f"Config Remove {config_remove_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Config Remove rules"))

        # --- 9. Git Repository --- #
        try:
            git_repo_obj = self._create_git_repository(db)
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Git Repository"))

        # --- 10. Remediation Setting --- #
        try:
            gc_remediation_obj, _ = RemediationSetting.objects.using(db).get_or_create(
                platform=platform_obj, remediation_type=RemediationTypeChoice.TYPE_HIERCONFIG
            )
            self.stdout.write(self.style.SUCCESS(f"Remediation Setting {gc_remediation_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Remediation Setting"))

        # --- 11. Compliance Features and Rules --- #
        try:
            for feature_name, match_config in COMPLIANCE_FEATURES.items():
                gc_feature_obj, _ = ComplianceFeature.objects.using(db).get_or_create(
                    name=feature_name, slug=feature_name.lower()
                )

                gc_rule_obj, _ = ComplianceRule.objects.using(db).get_or_create(
                    feature=gc_feature_obj,
                    platform=platform_obj,
                    match_config=match_config,
                    config_remediation=True,
                )
                self.stdout.write(
                    self.style.SUCCESS(f"Compliance Feature {gc_feature_obj} and Rule {gc_rule_obj} created")
                )
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Compliance Features and Rules"))

        # --- 12. Enable Golden Config Jobs --- #
        try:
            Job.objects.filter(enabled=False).update(enabled=True)
            self.stdout.write(self.style.SUCCESS("Golden Config Jobs enabled"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error enabling Golden Config Jobs"))

        # --- 13. GraphQL Query --- #
        try:
            gql_query_obj, _ = GraphQLQuery.objects.using(db).get_or_create(
                name="Golden Config Lab Query",
                query=GRAPHQL_QUERY,
            )
            self.stdout.write(self.style.SUCCESS(f"GraphQL Query {gql_query_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating GraphQL Query"))

        # --- 14. Dynamic Group for Golden Config --- #
        try:
            dynamic_group_obj, _ = DynamicGroup.objects.using(db).get_or_create(
                name="GoldenConfigSetting Lab Settings scope",
                group_type="dynamic-filter",
                content_type_id=ct_device_obj.id,
                filter={"platform": [PLATFORM_NAME]},
            )
            self.stdout.write(self.style.SUCCESS(f"Dynamic Group {dynamic_group_obj} created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Dynamic Group"))

        # --- 15. Golden Config settings --- #
        try:
            GoldenConfigSetting.objects.using(db).get_or_create(
                name="Lab Settings",
                slug="lab-settings",
                defaults={
                    "weight": 2000,
                    "dynamic_group_id": dynamic_group_obj.id,
                    "backup_repository": git_repo_obj,
                    "intended_repository": git_repo_obj,
                    "jinja_repository": git_repo_obj,
                    "sot_agg_query": gql_query_obj,
                    "backup_path_template": "backups/{{ obj.name }}.cfg",
                    "intended_path_template": "intended/{{ obj.name }}.cfg",
                    "jinja_path_template": "templates/{{ obj.platform.network_driver }}.j2",
                },
            )
            self.stdout.write(self.style.SUCCESS("Lab Golden Config Settings created"))
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error creating Lab Golden Config Settings"))

        # --- 16. Driver mappings and framework --- #
        try:
            self._configure_network_drivers()
        except Exception as e:
            self.stderr.write(str(e))
            self.stdout.write(self.style.ERROR("Error configuring network driver mappings"))

    def handle(self, *args, **options):
        """Entry point to the management command."""
        missing_env_vars = [env_var for env_var in GIT_ENV_VARS if not os.getenv(env_var)]
        if missing_env_vars:
            raise CommandError(
                f"Set the environment variable(s) {', '.join(missing_env_vars)} before running this command. "
                "See development/creds.example.env and docs/dev/local_dev_quickstart.md."
            )
        if options["device_count"] < 1:
            raise CommandError("Please define --device-count as a positive integer.")

        devices = [f"{DEVICE_NAME_PREFIX}{i + 1}" for i in range(options["device_count"])]
        self.stdout.write(f"This command will create {len(devices)} devices in Nautobot.")

        self._deploy_local_lab(db=options["database"], devices=devices)

        self.stdout.write(self.style.SUCCESS(f"Database {options['database']} populated with lab device data!"))
