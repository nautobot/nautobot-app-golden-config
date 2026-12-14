"""Test the migration that adds the approval workflow setting and moves Config Plans off the retired approval statuses."""

from django_test_migrations.contrib.unittest_case import MigratorTestCase


class ConfigPlanNotDeployedStatusMigrationTestCase(MigratorTestCase):
    """Config Plans on `Approved` and `Not Approved` move to `Not Deployed`, other statuses are kept."""

    migrate_from = ("nautobot_golden_config", "0034_goldenconfigsetting_enable_postprocessing_default")
    migrate_to = ("nautobot_golden_config", "0035_goldenconfigsetting_config_plan_approval_workflow")

    def prepare(self):
        """Create Config Plans using the retired and the deployment statuses."""
        ContentType = self.old_state.apps.get_model("contenttypes", "ContentType")  # pylint: disable=invalid-name
        Status = self.old_state.apps.get_model("extras", "Status")  # pylint: disable=invalid-name
        Device = self.old_state.apps.get_model("dcim", "Device")  # pylint: disable=invalid-name
        ConfigPlan = self.old_state.apps.get_model("nautobot_golden_config", "ConfigPlan")  # pylint: disable=invalid-name
        JobResult = self.old_state.apps.get_model("extras", "JobResult")  # pylint: disable=invalid-name
        config_plan_type, _ = ContentType.objects.get_or_create(app_label="nautobot_golden_config", model="configplan")

        statuses = {}
        for name in ("Approved", "Not Approved", "Completed"):
            statuses[name], _ = Status.objects.get_or_create(name=name)
            statuses[name].content_types.add(config_plan_type)

        device = Device.objects.first() or self._create_device()
        self.plan_ids = {}
        for name, status in statuses.items():
            plan = ConfigPlan.objects.create(
                device=device,
                plan_type="manual",
                config_set=f"hostname {name}",
                plan_result=JobResult.objects.create(name="Migration test"),
                status=status,
            )
            self.plan_ids[name] = plan.pk

    def _create_device(self):  # pylint: disable=too-many-locals
        """Create the minimum objects a Device needs, using the historical models."""
        apps = self.old_state.apps
        Location = apps.get_model("dcim", "Location")  # pylint: disable=invalid-name
        LocationType = apps.get_model("dcim", "LocationType")  # pylint: disable=invalid-name
        Manufacturer = apps.get_model("dcim", "Manufacturer")  # pylint: disable=invalid-name
        DeviceType = apps.get_model("dcim", "DeviceType")  # pylint: disable=invalid-name
        Role = apps.get_model("extras", "Role")  # pylint: disable=invalid-name
        Status = apps.get_model("extras", "Status")  # pylint: disable=invalid-name
        ContentType = apps.get_model("contenttypes", "ContentType")  # pylint: disable=invalid-name
        Device = apps.get_model("dcim", "Device")  # pylint: disable=invalid-name

        active, _ = Status.objects.get_or_create(name="Active")
        location_type, _ = LocationType.objects.get_or_create(name="Migration Test Type")
        location_type.content_types.add(ContentType.objects.get(app_label="dcim", model="device"))
        location = Location.objects.create(name="Migration Test Location", location_type=location_type, status=active)
        manufacturer, _ = Manufacturer.objects.get_or_create(name="Migration Test Manufacturer")
        device_type, _ = DeviceType.objects.get_or_create(manufacturer=manufacturer, model="Migration Test Model")
        role, _ = Role.objects.get_or_create(name="Migration Test Role")
        role.content_types.add(ContentType.objects.get(app_label="dcim", model="device"))
        return Device.objects.create(
            name="Migration Test Device", location=location, device_type=device_type, role=role, status=active
        )

    def test_retired_statuses_are_replaced_by_not_deployed(self):
        ConfigPlan = self.new_state.apps.get_model("nautobot_golden_config", "ConfigPlan")  # pylint: disable=invalid-name
        Status = self.new_state.apps.get_model("extras", "Status")  # pylint: disable=invalid-name

        statuses = {name: ConfigPlan.objects.get(pk=pk).status.name for name, pk in self.plan_ids.items()}
        self.assertEqual(
            statuses, {"Approved": "Not Deployed", "Not Approved": "Not Deployed", "Completed": "Completed"}
        )
        for name in ("Approved", "Not Approved"):
            self.assertFalse(Status.objects.get(name=name).content_types.filter(model="configplan").exists())
