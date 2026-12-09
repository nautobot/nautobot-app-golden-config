"""Unit tests for nautobot_golden_config views."""
# pylint: disable=protected-access

import datetime
import difflib
import re
import uuid
from unittest import mock, skip

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import RequestFactory, override_settings
from django.urls import reverse
from nautobot.apps.models import RestrictedQuerySet
from nautobot.apps.testing import TestCase, ViewTestCases
from nautobot.core.utils import lookup
from nautobot.core.views.mixins import PERMISSIONS_ACTION_MAP, NautobotViewSetMixin
from nautobot.dcim.models import Device
from nautobot.extras.models import DynamicGroup, Status
from nautobot.users import models as users_models
from packaging import version

from nautobot_golden_config import models, views
from nautobot_golden_config.utilities.constant import PLUGIN_CFG

from .conftest import (
    create_device,
    create_device_data,
    create_feature_rule_json,
    create_job_result,
    dgs_gc_settings_and_job_repo_objects,
)

User = get_user_model()


@override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
class ConfigComplianceOverviewHelperTestCase(TestCase):
    """Test ConfigComplianceOverviewHelper."""

    @classmethod
    def setUpTestData(cls):
        """Set up base objects."""
        create_device_data()
        dev01 = Device.objects.get(name="Device 1")
        dev02 = Device.objects.get(name="Device 2")
        dev03 = Device.objects.get(name="Device 3")
        dev04 = Device.objects.get(name="Device 4")

        feature_dev01 = create_feature_rule_json(dev01)
        feature_dev02 = create_feature_rule_json(dev02)
        feature_dev03 = create_feature_rule_json(dev03)

        updates = [
            {"device": dev01, "feature": feature_dev01},
            {"device": dev02, "feature": feature_dev02},
            {"device": dev03, "feature": feature_dev03},
            {"device": dev04, "feature": feature_dev01},
        ]
        for update in updates:
            models.ConfigCompliance.objects.create(
                device=update["device"],
                rule=update["feature"],
                actual={"foo": {"bar-1": "baz"}},
                intended={"foo": {"bar-2": "baz"}},
            )

        # TODO: 2.0 turn this back on.
        # cls.ccoh = views.ConfigComplianceOverviewOverviewHelper

    def test_plot_visual_no_devices(self):
        self.skipTest("TODO: 2.0 turn this back on.")
        # aggr = {"comp_percents": 0, "compliants": 0, "non_compliants": 0, "total": 0}
        # self.assertEqual(self.ccoh.plot_visual(aggr), None)

    def test_golden_config_list_view_offers_sot_aggregate_action(self):
        models.GoldenConfig.objects.create(device=Device.objects.first())
        request = self.client.get("/plugins/golden-config/golden-config/", headers={"HX-Request": "true"})
        self.assertContains(request, '<span class="mdi mdi-code-json" title="SOT Aggregate Data"></span>')

    @mock.patch.object(views, "graph_ql_query")
    @mock.patch("nautobot_golden_config.models.GoldenConfigSetting")
    def test_config_compliance_details_sotagg_error(self, mock_gc_setting, mock_graphql_query):
        device = Device.objects.first()
        mock_gc_setting.sot_agg_query = None
        mock_gc_setting.objects.get_for_device.return_value = mock_gc_setting
        request = self.client.get(f"/plugins/golden-config/golden-config/{device.pk}/sotagg/")
        expected = "{\n    &quot;Error&quot;: &quot;No saved `GraphQL Query` query was configured in the `Golden Config Setting`&quot;\n}"
        self.assertContains(request, expected)
        mock_graphql_query.assert_not_called()

    @mock.patch.object(views, "graph_ql_query")
    @mock.patch("nautobot_golden_config.models.GoldenConfigSetting")
    def test_config_compliance_details_sotagg_no_error(self, mock_gc_setting, mock_graph_ql_query):
        device = Device.objects.first()
        mock_gc_setting.objects.get_for_device.return_value = mock_gc_setting
        mock_graph_ql_query.return_value = ("discard value", "This is a mock graphql result")
        request = self.client.get(f"/plugins/golden-config/golden-config/{device.pk}/sotagg/")
        expected = "This is a mock graphql result"
        self.assertContains(request, expected)
        mock_graph_ql_query.assert_called()


class ConfigReplaceUIViewSetTestCase(ViewTestCases.PrimaryObjectViewTestCase):  # pylint: disable=too-many-ancestors
    """Test ConfigReplaceUIViewSet."""

    model = models.ConfigReplace

    bulk_edit_data = {
        "description": "new description",
    }

    @classmethod
    def setUpTestData(cls):
        """Set up base objects."""
        create_device_data()
        platform = Device.objects.first().platform
        for num in range(3):
            models.ConfigReplace.objects.create(
                name=f"test configreplace {num}",
                platform=platform,
                description="test description",
                regex="^(.*)$",
                replace="xyz",
            )
        cls.form_data = {
            "name": "new name",
            "platform": platform.pk,
            "description": "new description",
            "regex": "^NEW (.*)$",
            "replace": "NEW replaced text",
        }

        # For compatibility with Nautobot lower than v2.2.0
        cls.csv_data = (
            "name,regex,replace,platform",
            f"test configreplace 4,^(.*)$,xyz,{platform.pk}",
            f"test configreplace 5,^(.*)$,xyz,{platform.pk}",
            f"test configreplace 6,^(.*)$,xyz,{platform.pk}",
        )


class SplitUnifiedDiffTestCase(TestCase):
    """Test rebuilding both sides of a diff stored by the compliance job."""

    def test_multiple_hunks(self):
        backup = "".join(f"line {number}\n" for number in range(1, 21))
        intended = backup.replace("line 2\n", "line two\n").replace("line 18\n", "\n   line 18\n")
        # Same construction as nornir_plays.config_compliance, which joins lines that keep their line ending.
        stored_diff = "\n".join(
            difflib.unified_diff(backup.splitlines(keepends=True), intended.splitlines(keepends=True), lineterm="")
        )
        original, modified = views._split_unified_diff(stored_diff)  # pylint: disable=protected-access
        self.assertEqual(
            original.split("\n"),
            ["@@ -1,5 +1,5 @@", "line 1", "line 2", "line 3", "line 4", "line 5"]
            + ["@@ -15,6 +15,7 @@", "line 15", "line 16", "line 17", "line 18", "line 19", "line 20"],
        )
        self.assertEqual(
            modified.split("\n"),
            ["@@ -1,5 +1,5 @@", "line 1", "line two", "line 3", "line 4", "line 5"]
            + ["@@ -15,6 +15,7 @@", "line 15", "line 16", "line 17", "", "   line 18", "line 19", "line 20"],
        )


class GoldenConfigComplianceDetailsViewTestCase(TestCase):
    """Test the compliance details action of GoldenConfigUIViewSet."""

    user_permissions = ["nautobot_golden_config.view_goldenconfig"]

    @classmethod
    def setUpTestData(cls):
        create_device_data()
        cls.device = Device.objects.get(name="Device 1")
        cls.golden_config = models.GoldenConfig(
            device=cls.device,
            backup_config="hostname old\n",
            intended_config="hostname new\n",
        )
        cls.golden_config.validated_save()

    def _get(self, modal=False):
        url = reverse("plugins:nautobot_golden_config:goldenconfig_compliance", kwargs={"pk": self.device.pk})
        if modal:
            url = f"{url}?modal=true"
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        return response.content.decode()

    def test_compliance_details_renders_monaco_diff(self):
        content = self._get()
        self.assertIn('id="gc-diff-editor"', content)
        self.assertIn('data-mode="diff"', content)
        self.assertIn('data-original="hostname old', content)
        self.assertIn('data-modified="hostname new', content)
        self.assertIn("js/editor.js", content)
        self.assertIn('"renderSideBySide": true', content)

    def test_compliance_details_modal_renders_fragment(self):
        content = self._get(modal=True)
        self.assertIn('id="gc-diff-editor"', content)
        self.assertIn('"renderSideBySide": false', content)
        self.assertNotIn("<html", content)

    def test_compliance_details_missing_config(self):
        self.golden_config.backup_config = ""
        self.golden_config.validated_save()
        content = self._get()
        self.assertIn("A diff is not available until both the backup and intended configuration jobs have run", content)
        self.assertNotIn('id="gc-diff-editor"', content)

    def test_compliance_details_falls_back_to_stored_diff(self):
        self.golden_config.backup_config = ""
        self.golden_config.intended_config = ""
        self.golden_config.compliance_config = (
            "--- \n+++ \n@@ -1,3 +1,3 @@\n interface Ethernet1\n\n-   shutdown\n\n+   no shutdown\n\n !\n"
        )
        self.golden_config.validated_save()
        content = self._get()
        self.assertIn("Only the changed sections recorded by the last compliance run are shown", content)
        self.assertIn('"lineNumbers": "off"', content)
        self.assertIn('data-original="@@ -1,3 +1,3 @@\ninterface Ethernet1\n   shutdown\n!"', content)
        self.assertIn('data-modified="@@ -1,3 +1,3 @@\ninterface Ethernet1\n   no shutdown\n!"', content)

    def test_compliance_details_header_omits_unknown_dates(self):
        content = self._get()
        self.assertIn("<strong>Backup File</strong>", content)
        self.assertIn("<strong>Intended File</strong>", content)
        self.golden_config.backup_last_success_date = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)
        self.golden_config.validated_save()
        self.assertIn("<strong>Backup File - Jan 02 2026</strong>", self._get())

    def test_compliance_details_no_differences(self):
        self.golden_config.intended_config = self.golden_config.backup_config
        self.golden_config.validated_save()
        content = self._get()
        self.assertIn("No differences between the backup and intended configuration.", content)
        self.assertNotIn('id="gc-diff-editor"', content)

    def test_compliance_details_compliant_without_stored_configs(self):
        self.golden_config.backup_config = ""
        self.golden_config.intended_config = ""
        self.golden_config.compliance_config = ""
        self.golden_config.compliance_last_success_date = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)
        self.golden_config.validated_save()
        content = self._get()
        self.assertIn("No differences between the backup and intended configuration.", content)
        self.assertNotIn("A diff is not available", content)
        self.assertNotIn('id="gc-diff-editor"', content)


class GoldenConfigListViewTestCase(TestCase):
    """Test GoldenConfigListView."""

    user_permissions = ["nautobot_golden_config.view_goldenconfig", "nautobot_golden_config.change_goldenconfig"]

    @classmethod
    def setUpTestData(cls):
        """Set up base objects."""
        create_device_data()
        cls.gc_dynamic_group = DynamicGroup.objects.create(
            name="GoldenConfig Default Group",
            filter={},
            content_type=ContentType.objects.get_for_model(Device),
        )
        cls.gc_settings = models.GoldenConfigSetting.objects.create(dynamic_group=cls.gc_dynamic_group)
        cls.gc_dynamic_group.filter = {"name": [dev.name for dev in Device.objects.all()]}
        cls.gc_dynamic_group.validated_save()
        models.GoldenConfig.objects.create(device=Device.objects.first())

    @property
    def _url(self):
        return reverse("plugins:nautobot_golden_config:goldenconfig_list")

    def test_page_ok(self):
        response = self.client.get(f"{self._url}")
        self.assertEqual(response.status_code, 200)

    @skip("TODO: 2.0 Figure out how do csv tests.")
    def test_csv_export(self):
        # verify GoldenConfig table is empty
        self.assertEqual(models.GoldenConfig.objects.count(), 0)
        intended_datetime = datetime.datetime.now()
        first_device = self.gc_dynamic_group.members.first()
        models.GoldenConfig.objects.create(
            device=first_device,
            intended_last_attempt_date=intended_datetime,
            intended_last_success_date=intended_datetime,
        )
        response = self.client.get(f"{self._url}?format=csv")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], "text/csv")
        csv_data = response.content.decode().splitlines()
        csv_headers = "Device Name,backup attempt,backup successful,intended attempt,intended successful,compliance attempt,compliance successful"
        self.assertEqual(csv_headers, csv_data[0])
        intended_datetime_formated = intended_datetime.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
        # Test single entry in GoldenConfig table has data
        expected_first_row = f"{first_device.name},,,{intended_datetime_formated},{intended_datetime_formated},,"
        self.assertEqual(expected_first_row, csv_data[1])
        # Test Devices in scope but without entries in GoldenConfig have empty entries
        empty_csv_rows = [
            f"{device.name},,,,,," for device in self.gc_dynamic_group.members.exclude(pk=first_device.pk)
        ]
        self.assertEqual(empty_csv_rows, csv_data[2:])

    @skip("TODO: 2.0 Figure out how do csv tests.")
    def test_csv_export_with_filter(self):
        devices_in_site_1 = Device.objects.filter(site__name="Site 1")
        golden_config_devices = self.gc_dynamic_group.members.all()
        # Test that there are Devices in GC that are not related to Site 1
        self.assertNotEqual(devices_in_site_1, golden_config_devices)
        response = self.client.get(f"{self._url}?site={Device.objects.first().site.slug}&format=csv")
        self.assertEqual(response.status_code, 200)
        csv_data = response.content.decode().splitlines()
        device_names_in_export = [entry.split(",")[0] for entry in csv_data[1:]]
        device_names_in_site_1 = [device.name for device in devices_in_site_1]
        self.assertEqual(device_names_in_export, device_names_in_site_1)


# pylint: disable=too-many-ancestors,too-many-locals
class ConfigPlanTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    # Disabling Create tests because ConfigPlans are created via Job
    # ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
):
    """Test ConfigPlan views."""

    model = models.ConfigPlan
    allowed_number_of_tree_queries_per_view_type = {
        "retrieve": 1,
    }

    @classmethod
    def setUpTestData(cls):
        create_device_data()
        device1 = Device.objects.get(name="Device 1")
        device2 = Device.objects.get(name="Device 2")
        device3 = Device.objects.get(name="Device 3")

        rule1 = create_feature_rule_json(device1, feature="Test Feature 1")
        rule2 = create_feature_rule_json(device2, feature="Test Feature 2")
        rule3 = create_feature_rule_json(device3, feature="Test Feature 3")
        rule4 = create_feature_rule_json(device3, feature="Test Feature 4")

        job_result1 = create_job_result()
        job_result2 = create_job_result()
        job_result3 = create_job_result()

        not_approved_status = Status.objects.get(name="Not Approved")
        approved_status = Status.objects.get(name="Approved")

        plan1 = models.ConfigPlan.objects.create(
            device=device1,
            plan_type="intended",
            config_set="Test Config Set 1",
            change_control_id="Test Change Control ID 1",
            change_control_url="https://1.example.com/",
            status=not_approved_status,
            plan_result_id=job_result1.id,
        )
        plan1.feature.add(rule1.feature)
        plan1.validated_save()
        plan2 = models.ConfigPlan.objects.create(
            device=device2,
            plan_type="missing",
            config_set="Test Config Set 2",
            change_control_id="Test Change Control ID 2",
            change_control_url="https://2.example.com/",
            status=not_approved_status,
            plan_result_id=job_result2.id,
        )
        plan2.feature.add(rule2.feature)
        plan2.validated_save()
        plan3 = models.ConfigPlan.objects.create(
            device=device3,
            plan_type="remediation",
            config_set="Test Config Set 3",
            change_control_id="Test Change Control ID 3",
            change_control_url="https://3.example.com/",
            status=not_approved_status,
            plan_result_id=job_result3.id,
        )
        plan3.feature.set([rule3.feature, rule4.feature])
        plan3.validated_save()

        # Used for EditObjectViewTestCase
        cls.form_data = {
            "change_control_id": "Test Change Control ID 4",
            "change_control_url": "https://example.com/?" + "x" * 1000,
            "status": approved_status.pk,
        }
        PLUGIN_CFG["postprocessing_subscribed"] = ["whatever"]

    @skip("TODO: 2.0 Figure out how to have pass.")
    def test_list_objects_with_constrained_permission(self):
        pass


@override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
class ConfigComplianceUIViewSetTestCase(
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    # ViewTestCases.ListObjectsViewTestCase,  # generic list view tests won't work for this view since the queryset is pivoted
):
    """Test ConfigComplianceUIViewSet views."""

    model = models.ConfigCompliance
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}
    custom_action_required_permissions = {
        "plugins:nautobot_golden_config:configcompliance_overview": ["nautobotgoldenconfig.view_configcompliance"],
        "plugins:nautobot_golden_config:configcompliance_devicetab": ["nautobotgoldenconfig.view_configcompliance"],
    }

    @classmethod
    def setUpTestData(cls):
        create_device_data()
        dev01 = Device.objects.get(name="Device 1")
        dev02 = Device.objects.get(name="Device 2")
        dev03 = Device.objects.get(name="Device 3")
        dev04 = Device.objects.get(name="Device 4")

        for iterator_i in range(4):
            feature_dev01 = create_feature_rule_json(dev01, feature=f"TestFeature{iterator_i}")
            feature_dev02 = create_feature_rule_json(dev02, feature=f"TestFeature{iterator_i}")
            feature_dev03 = create_feature_rule_json(dev03, feature=f"TestFeature{iterator_i}")

            updates = [
                {"device": dev01, "feature": feature_dev01},
                {"device": dev02, "feature": feature_dev02},
                {"device": dev03, "feature": feature_dev03},
                {"device": dev04, "feature": feature_dev01},
            ]
            for iterator_j, update in enumerate(updates):
                compliance_int = iterator_j % 2
                models.ConfigCompliance.objects.create(
                    device=update["device"],
                    rule=update["feature"],
                    actual={"foo": {"bar-1": "baz"}},
                    intended={"foo": {f"bar-{compliance_int}": "baz"}},
                    compliance=bool(compliance_int),
                    compliance_int=compliance_int,
                )

    def test_get_object_anonymous(self):
        self.skipTest("TODO: remove when ConfigComplianceUIViewSet has Change Log.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_custom_actions(self):
        """
        Copied from nautobot generic test to skip device tab custom action.
        """
        base_view = lookup.get_view_for_model(self.model)
        if not issubclass(base_view, NautobotViewSetMixin):
            self.skipTest(f"View {base_view} is not using NautobotUIViewSet")

        instance = self._get_queryset().first()
        for action_func in base_view.get_extra_actions():
            if action_func.__name__ == "devicetab":
                # TODO: devicetab should be implemented as a template extension
                continue
            if not action_func.detail:
                continue
            if "get" not in action_func.mapping:
                continue
            if action_func.url_name == "data-compliance" and not getattr(base_view, "object_detail_content", None):
                continue
            with self.subTest(action=action_func.url_name):
                if action_func.url_name in self.custom_action_required_permissions:
                    required_permissions = self.custom_action_required_permissions[action_func.url_name]
                else:
                    base_action = action_func.kwargs.get("custom_view_base_action")
                    if base_action is None:
                        if action_func.__name__ not in PERMISSIONS_ACTION_MAP:
                            self.fail(f"Missing custom_view_base_action for action {action_func.__name__}")
                        base_action = PERMISSIONS_ACTION_MAP[action_func.__name__]

                    required_permissions = [f"{self.model._meta.app_label}.{base_action}_{self.model._meta.model_name}"]
                    required_permissions += action_func.kwargs.get("custom_view_additional_permissions", [])

                try:
                    url = self._get_url(action_func.url_name, instance)
                    self.assertHttpStatus(self.client.get(url), [403, 404])
                    for permission in required_permissions[:-1]:
                        self.add_permissions(permission)
                        self.assertHttpStatus(self.client.get(url), [403, 404])

                    self.add_permissions(required_permissions[-1])
                    self.assertHttpStatus(self.client.get(url, follow=True), 200)
                finally:
                    # delete the permissions here so that we start from a clean slate on the next loop
                    self.remove_permissions(*required_permissions)

    def test_alter_queryset(self):
        """Test alter_queryset method returns the expected pivoted queryset."""

        unused_features = (
            models.ComplianceFeature.objects.create(slug="unused-feature-1", name="Unused Feature 1"),
            models.ComplianceFeature.objects.create(slug="unused-feature-2", name="Unused Feature 2"),
        )
        request = RequestFactory(SERVER_NAME="nautobot.example.com").get(
            reverse("plugins:nautobot_golden_config:configcompliance_list")
        )
        request.user = self.user
        queryset = views.ConfigComplianceUIViewSet(request=request, action="list").alter_queryset(request)
        features = (
            models.ComplianceFeature.objects.filter(feature__rule__isnull=False)
            .values_list("slug", flat=True)
            .distinct()
        )
        self.assertNotIn(unused_features[0].slug, features)
        self.assertNotIn(unused_features[1].slug, features)
        self.assertGreater(len(features), 0)
        self.assertIsInstance(queryset, RestrictedQuerySet)
        for device in queryset:
            self.assertSequenceEqual(list(device.keys()), ["device", "device__name", *features])
            for feature in features:
                self.assertIn(device[feature], [0, 1])

    def _get_rendered_table_headers(self):
        """Return the sortable column headers rendered in the ConfigCompliance list table."""
        response = self.client.get(reverse("plugins:nautobot_golden_config:configcompliance_list"))
        self.assertHttpStatus(response, 200)
        # Only sortable columns are wrapped in an anchor, which excludes the checkbox and actions columns.
        return [h.strip() for h in re.findall(r"<th\b[^>]*>\s*<a\s+href=[^>]*>([^<]+)", response.content.decode())]

    def test_table_columns(self):
        """Test the columns of the ConfigCompliance table return the expected pivoted data."""
        expected_table_headers = ["Device", "TestFeature0", "TestFeature1", "TestFeature2", "TestFeature3"]
        self.assertEqual(self._get_rendered_table_headers(), expected_table_headers)

        # Add a new compliance feature and ensure the table headers update correctly
        device2 = Device.objects.get(name="Device 2")
        new_compliance_feature = create_feature_rule_json(device2, feature="NewTestFeature")
        models.ConfigCompliance.objects.create(
            device=device2,
            rule=new_compliance_feature,
            actual={"foo": {"bar-1": "baz"}},
            intended={"foo": {"bar-1": "baz"}},
            compliance=True,
            compliance_int=1,
        )

        expected_table_headers = [
            "Device",
            "TestFeature0",
            "TestFeature1",
            "TestFeature2",
            "TestFeature3",
            "NewTestFeature",
        ]
        self.assertEqual(self._get_rendered_table_headers(), expected_table_headers)

        # Remove compliance features and ensure the table headers update correctly
        models.ConfigCompliance.objects.filter(rule__feature__name__in=["TestFeature0", "TestFeature1"]).delete()

        expected_table_headers = ["Device", "TestFeature2", "TestFeature3", "NewTestFeature"]
        self.assertEqual(self._get_rendered_table_headers(), expected_table_headers)

    def test_bulk_delete_form_contains_all_objects(self):  # pylint: disable=inconsistent-return-statements
        if version.parse(settings.VERSION) < version.parse("2.3.11") and hasattr(
            super(), "test_bulk_delete_form_contains_all_objects"
        ):
            return super().test_bulk_delete_form_contains_all_objects()  # pylint: disable=no-member
        self.skipTest(
            "Golden config uses an older version of the bulk delete views that does not support tests introduced in 2.3.11"
        )

    def test_bulk_delete_form_contains_all_filtered(self):  # pylint: disable=inconsistent-return-statements
        if version.parse(settings.VERSION) < version.parse("2.3.11") and hasattr(
            super(), "test_bulk_delete_form_contains_all_filtered"
        ):
            return super().test_bulk_delete_form_contains_all_filtered()  # pylint: disable=no-member
        self.skipTest(
            "Golden config uses an older version of the bulk delete views that does not support tests introduced in 2.3.11"
        )

    # Copied from https://github.com/nautobot/nautobot/blob/3dbd4248f9dcbab69767a357a635490a28a24e0b/nautobot/core/testing/views.py
    # Golden config uses an older version of the bulk delete views that does not support tests introduced in 2.3.11
    # The core test is decorated with mock.patch on JobResult.enqueue_job, which this copy does not use.
    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_bulk_delete_objects_with_constrained_permission(self):  # pylint: disable=arguments-differ
        pk_list = self.get_deletable_object_pks()
        initial_count = self._get_queryset().count()
        data = {
            "pk": pk_list,
            "confirm": True,
            "_confirm": True,  # Form button
        }

        # Assign constrained permission
        obj_perm = users_models.ObjectPermission(
            name="Test permission",
            constraints={"pk": str(uuid.uuid4())},  # Match a non-existent pk (i.e., deny all)
            actions=["delete"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        # Attempt to bulk delete non-permitted objects
        self.assertHttpStatus(self.client.post(self._get_url("bulk_delete"), data), 302)
        self.assertEqual(self._get_queryset().count(), initial_count)

        # Update permission constraints
        obj_perm.constraints = {"pk__isnull": False}  # Match a non-existent pk (i.e., allow all)
        obj_perm.save()

        # Bulk delete permitted objects
        self.assertHttpStatus(self.client.post(self._get_url("bulk_delete"), data), 302)
        self.assertEqual(self._get_queryset().count(), initial_count - len(pk_list))

    # Copied from https://github.com/nautobot/nautobot/blob/3dbd4248f9dcbab69767a357a635490a28a24e0b/nautobot/core/testing/views.py
    # Golden config uses an older version of the bulk delete views that does not support tests introduced in 2.3.11
    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_bulk_delete_objects_with_permission(self):
        pk_list = self.get_deletable_object_pks()
        initial_count = self._get_queryset().count()
        data = {
            "pk": pk_list,
            "confirm": True,
            "_confirm": True,  # Form button
        }

        # Assign unconstrained permission
        self.add_permissions(f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}")

        # Try POST with model-level permission
        self.assertHttpStatus(self.client.post(self._get_url("bulk_delete"), data), 302)
        self.assertEqual(self._get_queryset().count(), initial_count - len(pk_list))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_bulk_delete_form_excludes_objects_without_permission(self):
        """Check that bulk delete lists and deletes only the compliance records that the user has permission to delete.

        This test overrides the core test of the same name, which posts ConfigCompliance pks. The Golden Config list page
        posts Device pks.
        """
        permitted_device = Device.objects.get(name="Device 1")
        denied_device = Device.objects.get(name="Device 2")
        permitted_pks = sorted(
            str(pk)
            for pk in models.ConfigCompliance.objects.filter(device=permitted_device).values_list("pk", flat=True)
        )

        self.add_permissions(
            "nautobot_golden_config.delete_configcompliance", constraints={"device__name": permitted_device.name}
        )
        denied_count = models.ConfigCompliance.objects.filter(device=denied_device).count()

        # Press "Delete Selected" on the list page with both devices selected.
        response = self.client.post(
            self._get_url("bulk_delete"), {"pk": [str(permitted_device.pk), str(denied_device.pk)]}
        )
        self.assertHttpStatus(response, 200)
        hidden_pks = re.findall(r'<input type="hidden" name="pk" value="([^"]+)"', response.content.decode())
        self.assertEqual(sorted(hidden_pks), permitted_pks)

        # Press the confirm button, posting the hidden inputs that the confirmation page rendered.
        response = self.client.post(self._get_url("bulk_delete"), {"pk": hidden_pks, "confirm": True, "_confirm": True})
        self.assertHttpStatus(response, 302)
        self.assertFalse(models.ConfigCompliance.objects.filter(device=permitted_device).exists())
        self.assertEqual(models.ConfigCompliance.objects.filter(device=denied_device).count(), denied_count)

    def test_overview_status_and_context(self):
        """The overview action returns HTTP 200 and populates expected context keys."""
        url = reverse("plugins:nautobot_golden_config:configcompliance_overview")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("table", response.context)
        self.assertIn("bar_chart_panel", response.context)
        self.assertIn("filter_form", response.context)

    def test_overview_per_feature_counts(self):
        """Annotation values on the overview queryset match the fixture data.

        setUpTestData creates 4 devices x 4 features with compliance_int alternating
        0/1/0/1 per device, so each feature should be: count=4, compliant=2,
        non_compliant=2, comp_percent=50.0.
        """
        url = reverse("plugins:nautobot_golden_config:configcompliance_overview")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        all_device_ids = list(models.ConfigCompliance.objects.values_list("device_id", flat=True).distinct())
        feature_qs = views._get_feature_compliance_queryset(all_device_ids)
        for record in feature_qs:
            self.assertEqual(record.count, 4, msg=f"count mismatch for {record.slug}")
            self.assertEqual(record.compliant, 2, msg=f"compliant mismatch for {record.slug}")
            self.assertEqual(record.non_compliant, 2, msg=f"non_compliant mismatch for {record.slug}")
            self.assertAlmostEqual(record.comp_percent, 50.0, msg=f"comp_percent mismatch for {record.slug}")


@override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
class FeatureComplianceQuerysetTestCase(TestCase):
    """Unit tests for views._get_feature_compliance_queryset."""

    @classmethod
    def setUpTestData(cls):
        create_device_data()
        # Device 1 and Device 4 share Platform 1 — one rule covers both.
        cls.dev1 = Device.objects.get(name="Device 1")
        cls.dev4 = Device.objects.get(name="Device 4")
        cls.rule = create_feature_rule_json(cls.dev1, feature="qset-feat-a")

    def _create_compliance(self, device, rule, compliance_int):
        # save() recalculates compliance_int via FUNC_MAPPER(actual, intended).
        # Drive the result through actual/intended: matching = compliant, differing = non-compliant.
        actual = {"foo": "bar"}
        intended = {"foo": "bar"} if compliance_int else {"foo": "baz"}
        return models.ConfigCompliance.objects.create(
            device=device,
            rule=rule,
            actual=actual,
            intended=intended,
        )

    def test_all_compliant(self):
        """All devices compliant returns 100%."""
        self._create_compliance(self.dev1, self.rule, 1)
        self._create_compliance(self.dev4, self.rule, 1)
        result = views._get_feature_compliance_queryset([self.dev1.id, self.dev4.id]).get(slug="qset-feat-a")
        self.assertEqual(result.count, 2)
        self.assertEqual(result.compliant, 2)
        self.assertEqual(result.non_compliant, 0)
        self.assertAlmostEqual(result.comp_percent, 100.0)

    def test_all_non_compliant(self):
        """All devices non-compliant returns 0%."""
        self._create_compliance(self.dev1, self.rule, 0)
        self._create_compliance(self.dev4, self.rule, 0)
        result = views._get_feature_compliance_queryset([self.dev1.id, self.dev4.id]).get(slug="qset-feat-a")
        self.assertEqual(result.count, 2)
        self.assertEqual(result.compliant, 0)
        self.assertEqual(result.non_compliant, 2)
        self.assertAlmostEqual(result.comp_percent, 0.0)

    def test_mixed_compliance(self):
        """Count should be 2, compliant=1, non_compliant=1, comp_percent=50.0."""
        self._create_compliance(self.dev1, self.rule, 1)
        self._create_compliance(self.dev4, self.rule, 0)
        result = views._get_feature_compliance_queryset([self.dev1.id, self.dev4.id]).get(slug="qset-feat-a")
        self.assertEqual(result.count, 2)
        self.assertEqual(result.compliant, 1)
        self.assertEqual(result.non_compliant, 1)
        self.assertAlmostEqual(result.comp_percent, 50.0)

    def test_empty_device_ids_gives_zero_count_and_null_percent(self):
        """Passing an empty list returns count=0 and comp_percent=None (no division by zero)."""
        self._create_compliance(self.dev1, self.rule, 1)
        result = views._get_feature_compliance_queryset([]).get(slug="qset-feat-a")
        self.assertEqual(result.count, 0)
        self.assertIsNone(result.comp_percent)

    def test_filtering_excludes_out_of_scope_devices(self):
        """Only devices whose IDs are in device_ids contribute to the counts."""
        self._create_compliance(self.dev1, self.rule, 1)  # included
        self._create_compliance(self.dev4, self.rule, 0)  # excluded
        result = views._get_feature_compliance_queryset([self.dev1.id]).get(slug="qset-feat-a")
        self.assertEqual(result.count, 1)
        self.assertEqual(result.compliant, 1)
        self.assertEqual(result.non_compliant, 0)
        self.assertAlmostEqual(result.comp_percent, 100.0)

    def test_feature_with_no_compliance_records_has_null_percent(self):
        """A feature whose rule has no ConfigCompliance entries returns count=0, comp_percent=None."""
        result = views._get_feature_compliance_queryset([self.dev1.id]).get(slug="qset-feat-a")
        self.assertEqual(result.count, 0)
        self.assertIsNone(result.comp_percent)

    def test_ordering_by_comp_percent_descending(self):
        """Features are ordered highest comp_percent first."""
        dev2 = Device.objects.get(name="Device 2")  # Platform 2 — separate rule needed
        rule_b = create_feature_rule_json(dev2, feature="qset-feat-b")
        self._create_compliance(self.dev1, self.rule, 1)  # feat-a: 100%
        self._create_compliance(dev2, rule_b, 0)  # feat-b: 0%
        slugs = list(
            views._get_feature_compliance_queryset([self.dev1.id, dev2.id])
            .filter(slug__in=["qset-feat-a", "qset-feat-b"])
            .values_list("slug", flat=True)
        )
        self.assertEqual(slugs, ["qset-feat-a", "qset-feat-b"])


@override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
class FilteredComplianceDeviceIdsTestCase(TestCase):
    """Unit tests for views._get_filtered_compliance_device_ids.

    Covers the extraction of device IDs through ConfigComplianceFilterSet, including the
    regression case where filtering by multiple criteria (e.g. location + status) must not
    inflate annotation counts via Cartesian product row multiplication.
    """

    @classmethod
    def setUpTestData(cls):
        create_device_data()
        cls.dev1 = Device.objects.get(name="Device 1")
        cls.dev2 = Device.objects.get(name="Device 2")
        cls.dev4 = Device.objects.get(name="Device 4")
        # Assert the properties our filter tests depend on.  These are hardcoded in
        # create_device_data(); if that fixture ever changes these will fail loudly
        # rather than silently producing wrong test results.
        assert cls.dev1.status.name == "Active", "fixture assumption violated: Device 1 must be Active"
        assert cls.dev2.status.name == "Staged", "fixture assumption violated: Device 2 must be Staged"
        assert cls.dev4.status.name == "Active", "fixture assumption violated: Device 4 must be Active"
        assert (
            cls.dev1.platform == cls.dev4.platform
        ), "fixture assumption violated: Device 1 and 4 must share a platform"
        assert (
            cls.dev1.platform != cls.dev2.platform
        ), "fixture assumption violated: Device 1 and 2 must have different platforms"
        cls.rule_p1 = create_feature_rule_json(cls.dev1, feature="filt-feat-a")
        cls.rule_p2 = create_feature_rule_json(cls.dev2, feature="filt-feat-b")

    def _create_compliance(self, device, rule, compliance_int):
        actual = {"foo": "bar"}
        intended = {"foo": "bar"} if compliance_int else {"foo": "baz"}
        return models.ConfigCompliance.objects.create(device=device, rule=rule, actual=actual, intended=intended)

    def test_no_params_returns_all_devices_with_records(self):
        """Passing an empty dict returns every device that has a ConfigCompliance record."""
        self._create_compliance(self.dev1, self.rule_p1, 1)
        self._create_compliance(self.dev4, self.rule_p1, 0)
        device_ids = views._get_filtered_compliance_device_ids({})
        self.assertIn(self.dev1.id, device_ids)
        self.assertIn(self.dev4.id, device_ids)
        self.assertNotIn(self.dev2.id, device_ids)

    def test_single_criterion_filters_by_status(self):
        """A single status filter returns only devices with that status."""
        self._create_compliance(self.dev1, self.rule_p1, 1)  # Active
        self._create_compliance(self.dev2, self.rule_p2, 1)  # Staged
        device_ids = views._get_filtered_compliance_device_ids({"device_status": [self.dev1.status.name]})
        self.assertIn(self.dev1.id, device_ids)
        self.assertNotIn(self.dev2.id, device_ids)

    def test_multi_criteria_returns_intersection(self):
        """Filtering by platform AND status returns only devices matching both."""
        self._create_compliance(self.dev1, self.rule_p1, 1)  # Platform 1, Active  → included
        self._create_compliance(self.dev2, self.rule_p2, 1)  # Platform 2, Staged  → excluded
        device_ids = views._get_filtered_compliance_device_ids(
            {"platform": [str(self.dev1.platform.id)], "device_status": [self.dev1.status.name]}
        )
        self.assertIn(self.dev1.id, device_ids)
        self.assertNotIn(self.dev2.id, device_ids)

    def test_multi_criteria_deduplicates_device_ids(self):
        """A device with multiple compliance records appears exactly once (regression for missing .distinct()).

        Without .distinct(), a device with N compliance records matching the filter would
        produce N copies of its device_id in the flat values list.
        """
        # Give dev1 a second compliance record via a second feature on the same platform.
        rule_extra = create_feature_rule_json(self.dev1, feature="filt-feat-extra")
        self._create_compliance(self.dev1, self.rule_p1, 1)
        self._create_compliance(self.dev1, rule_extra, 1)  # second record for same device

        device_ids = views._get_filtered_compliance_device_ids(
            {"platform": [str(self.dev1.platform.id)], "device_status": [self.dev1.status.name]}
        )
        self.assertEqual(device_ids.count(self.dev1.id), 1, "dev1 must appear exactly once")
        self.assertEqual(len(device_ids), len(set(device_ids)), "no duplicates in result")

    def test_multi_criteria_annotation_counts_not_inflated(self):
        """Annotation counts are correct when device IDs come from a multi-criteria filter.

        Regression: if the filterset were applied directly to the annotated queryset instead
        of extracting device IDs first, multiple JOIN paths (platform join + status join)
        could multiply rows before aggregation, doubling count/compliant/non_compliant.
        """
        self._create_compliance(self.dev1, self.rule_p1, 1)  # compliant
        self._create_compliance(self.dev4, self.rule_p1, 0)  # non-compliant; same platform, same feature rule

        device_ids = views._get_filtered_compliance_device_ids(
            {"platform": [str(self.dev1.platform.id)], "device_status": [self.dev1.status.name]}
        )
        result = views._get_feature_compliance_queryset(device_ids).get(slug="filt-feat-a")
        # Would be 4/2/2 instead of 2/1/1 if Cartesian product doubled the rows.
        self.assertEqual(result.count, 2)
        self.assertEqual(result.compliant, 1)
        self.assertEqual(result.non_compliant, 1)
        self.assertAlmostEqual(result.comp_percent, 50.0)

    def test_non_matching_filter_returns_empty_list(self):
        """When no compliance records match all criteria the result is an empty list."""
        self._create_compliance(self.dev1, self.rule_p1, 1)  # Platform 1, Active
        # Filter: Platform 2 AND Active — dev2 is Platform 2 but Staged, so nothing matches.
        device_ids = views._get_filtered_compliance_device_ids(
            {"platform": [str(self.dev2.platform.id)], "device_status": [self.dev1.status.name]}
        )
        self.assertEqual(device_ids, [])

    def test_cartesian_product_naive_m2m_filter_inflates_count(self):
        """Ensure that filtering by multiple criteria does not inflate counts via Cartesian product row multiplication."""
        self._create_compliance(self.dev1, self.rule_p1, 1)
        self._create_compliance(self.dev4, self.rule_p1, 1)

        self.dev4.location = self.dev2.location  # we want same role but different location
        self.dev4.role = self.dev1.role
        self.dev4.save()

        query_params = {"role": [str(self.dev1.role.name)], "location_id": [str(self.dev1.location.id)]}
        filtered_device_ids = views._get_filtered_compliance_device_ids(query_params)

        result = views._get_feature_compliance_queryset(filtered_device_ids).get(slug="filt-feat-a")

        self.assertEqual(result.count, 1)  # If this fails, the Cartesian product regression is present


class GoldenConfigSettingViewRegressionTestCase(TestCase):
    """Detail-tab and list-sort behavior for views that warn about disabled jobs."""

    @classmethod
    def setUpTestData(cls):
        create_device()
        dgs_gc_settings_and_job_repo_objects()
        cls.feature = models.ComplianceFeature.objects.create(name="tabs", slug="tabs")

    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def test_detail_view_keeps_base_context(self):
        """Views overriding `get_extra_context` still receive the base context that marks the active tab."""
        response = self.client.get(f"/plugins/golden-config/compliance-feature/{self.feature.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_tab"], "main")

    def test_setting_list_ignores_sort_on_member_count(self):
        """The Dynamic Group member count is not a database field, so the list must not try to order by it."""
        response = self.client.get("/plugins/golden-config/golden-config-setting/?sort=dynamic_group__members__count")
        self.assertEqual(response.status_code, 200)

    def test_sotagg_view_reports_device_without_setting(self):
        """The SoT Aggregate Data view explains, instead of erroring, when the device maps to no Setting."""
        device = Device.objects.first()
        models.GoldenConfig.objects.create(device=device)
        models.GoldenConfigSetting.objects.all().delete()

        response = self.client.get(f"/plugins/golden-config/golden-config/{device.pk}/sotagg/")

        self.assertContains(response, "does not map to a Golden Config Setting")
