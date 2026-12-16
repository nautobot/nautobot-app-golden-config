"""Unit tests for nautobot_golden_config models."""  # pylint: disable=too-many-lines

from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Platform
from nautobot.extras.models import DynamicGroup, GitRepository, GraphQLQuery, Status

from nautobot_golden_config.choices import ComplianceRuleConfigTypeChoice, RemediationTypeChoice
from nautobot_golden_config.models import (
    ComplianceFeature,
    ComplianceRule,
    ConfigCompliance,
    ConfigPlan,
    ConfigRemove,
    ConfigReplace,
    GoldenConfigSetting,
    RemediationSetting,
    _get_hierconfig_remediation,
)
from nautobot_golden_config.tests.conftest import create_git_repos

from .conftest import (
    create_config_compliance,
    create_device,
    create_feature_rule_cli_with_remediation,
    create_feature_rule_json,
    create_feature_rule_xml,
    create_feature_rule_xml_ordered,
    create_job_result,
    create_saved_queries,
)


class ConfigComplianceModelTestCase(TestCase):
    """Test CRUD operations for ConfigCompliance Model."""

    @classmethod
    def setUpTestData(cls):
        """Set up base objects."""
        cls.device = create_device()
        cls.compliance_rule_json = create_feature_rule_json(cls.device)
        cls.compliance_rule_xml = create_feature_rule_xml(cls.device)
        cls.compliance_rule_xml_ordered = create_feature_rule_xml_ordered(cls.device)
        cls.compliance_rule_cli = create_feature_rule_cli_with_remediation(cls.device)

    def test_create_config_compliance_success_json(self):
        """Successful."""
        actual = {"foo": {"bar-1": "baz"}}
        intended = {"foo": {"bar-2": "baz"}}
        cc_obj = create_config_compliance(
            self.device, actual=actual, intended=intended, compliance_rule=self.compliance_rule_json
        )

        self.assertFalse(cc_obj.compliance)
        self.assertEqual(cc_obj.actual, {"foo": {"bar-1": "baz"}})
        self.assertEqual(cc_obj.intended, {"foo": {"bar-2": "baz"}})
        self.assertEqual(cc_obj.missing, ["root['foo']['bar-2']"])
        self.assertEqual(cc_obj.extra, ["root['foo']['bar-1']"])

    def test_create_config_compliance_success_xml(self):
        """Successful."""
        actual = "<root><foo><bar-1>notbaz</bar-1></foo></root>"
        intended = "<root><foo><bar-1>baz</bar-1></foo></root>"
        cc_obj = create_config_compliance(
            self.device, actual=actual, intended=intended, compliance_rule=self.compliance_rule_xml
        )

        self.assertFalse(cc_obj.compliance)
        self.assertEqual(cc_obj.actual, "<root><foo><bar-1>notbaz</bar-1></foo></root>")
        self.assertEqual(cc_obj.intended, "<root><foo><bar-1>baz</bar-1></foo></root>")
        self.assertEqual(cc_obj.missing, "/root/foo/bar-1[1], baz")
        self.assertEqual(cc_obj.extra, "/root/foo/bar-1[1], notbaz")

    def _run_xml_compliance(self, actual, intended, rule):
        """Run the compliance calculation on an unsaved `ConfigCompliance` and return it."""
        cc_obj = ConfigCompliance(device=self.device, rule=rule, actual=actual, intended=intended)
        cc_obj.compliance_on_save()
        return cc_obj

    def test_xml_unordered_rule_ignores_element_order(self):
        """Configs that differ only in element order are compliant when config_ordered=False."""
        cases = {
            "siblings distinguished by attributes": (
                '<root><user id="2"><name>bob</name></user><user id="1"><name>alice</name></user></root>',
                '<root><user id="1"><name>alice</name></user><user id="2"><name>bob</name></user></root>',
            ),
            "siblings distinguished by tag": (
                "<root><zebra>test</zebra><apple>test</apple></root>",
                "<root><apple>test</apple><zebra>test</zebra></root>",
            ),
            "siblings distinguished by text": (
                "<root><item>zebra</item><item>apple</item></root>",
                "<root><item>apple</item><item>zebra</item></root>",
            ),
            "siblings distinguished only by child elements": (
                "<root><interface><name>ge-0/0/1</name><mtu>9000</mtu></interface>"
                "<interface><name>ge-0/0/0</name><mtu>1500</mtu></interface></root>",
                "<root><interface><name>ge-0/0/0</name><mtu>1500</mtu></interface>"
                "<interface><name>ge-0/0/1</name><mtu>9000</mtu></interface></root>",
            ),
            "siblings with differing attribute sets": (
                '<root><config type="vlan" priority="high">vlan100</config><config status="active">default</config>'
                '<config type="interface">eth0</config></root>',
                '<root><config status="active">default</config><config type="interface">eth0</config>'
                '<config type="vlan" priority="high">vlan100</config></root>',
            ),
            "reordering at every nesting level": (
                "<root><b><y>2</y><x>1</x></b><a><y>2</y><x>1</x></a></root>",
                "<root><a><x>1</x><y>2</y></a><b><x>1</x><y>2</y></b></root>",
            ),
            "attribute order": (
                '<root><interface vlan="10" port="1">eth1</interface></root>',
                '<root><interface port="1" vlan="10">eth1</interface></root>',
            ),
            "namespaced elements": (
                '<rpc-reply xmlns="urn:example"><b>2</b><a>1</a></rpc-reply>',
                '<rpc-reply xmlns="urn:example"><a>1</a><b>2</b></rpc-reply>',
            ),
            "indentation": (
                "<root>\n    <b>2</b>\n    <a>1</a>\n</root>",
                "<root><a>1</a><b>2</b></root>",
            ),
        }
        for name, (actual, intended) in cases.items():
            with self.subTest(name):
                cc_obj = self._run_xml_compliance(actual, intended, self.compliance_rule_xml)

                self.assertTrue(cc_obj.compliance)
                self.assertEqual(cc_obj.compliance_int, 1)
                self.assertEqual(cc_obj.missing, "")
                self.assertEqual(cc_obj.extra, "")

    def test_xml_unordered_rule_still_detects_differences(self):
        """Real differences are non-compliant when config_ordered=False, even when elements are also reordered."""
        cases = {
            "changed text": (
                "<root><item>zebra</item><item>apple</item></root>",
                "<root><item>apple</item><item>yak</item></root>",
            ),
            "element missing from actual": (
                "<root><item>zebra</item></root>",
                "<root><item>zebra</item><item>apple</item></root>",
            ),
            "element extra in actual": (
                "<root><item>zebra</item><item>apple</item></root>",
                "<root><item>zebra</item></root>",
            ),
            "changed attribute value": (
                '<root><item id="1">apple</item></root>',
                '<root><item id="2">apple</item></root>',
            ),
            "changed nested child": (
                "<root><interface><name>ge-0/0/1</name><mtu>9000</mtu></interface>"
                "<interface><name>ge-0/0/0</name><mtu>1500</mtu></interface></root>",
                "<root><interface><name>ge-0/0/0</name><mtu>1500</mtu></interface>"
                "<interface><name>ge-0/0/1</name><mtu>9192</mtu></interface></root>",
            ),
        }
        for name, (actual, intended) in cases.items():
            with self.subTest(name):
                cc_obj = self._run_xml_compliance(actual, intended, self.compliance_rule_xml)

                self.assertFalse(cc_obj.compliance)
                self.assertEqual(cc_obj.compliance_int, 0)

    def test_xml_unordered_rule_reports_only_the_changed_text(self):
        """With config_ordered=False, reordered elements are left out of missing and extra."""
        actual = "<root><item>zebra</item><item>apple</item></root>"
        intended = "<root><item>apple</item><item>yak</item></root>"
        cc_obj = self._run_xml_compliance(actual, intended, self.compliance_rule_xml)

        self.assertEqual(cc_obj.missing, "/root/item[2], yak")
        self.assertEqual(cc_obj.extra, "/root/item[2], zebra")

    def test_xml_ordered_rule_treats_reordered_elements_as_non_compliant(self):
        """Configs that differ only in element order are NOT compliant when config_ordered=True."""
        actual = "<root><acl>deny 2.2.2.2</acl><acl>permit 1.1.1.1</acl></root>"
        intended = "<root><acl>permit 1.1.1.1</acl><acl>deny 2.2.2.2</acl></root>"
        cc_obj = self._run_xml_compliance(actual, intended, self.compliance_rule_xml_ordered)

        self.assertFalse(cc_obj.compliance)
        self.assertEqual(cc_obj.missing, "/root/acl[1], permit 1.1.1.1\n/root/acl[2], deny 2.2.2.2")
        self.assertEqual(cc_obj.extra, "/root/acl[1], deny 2.2.2.2\n/root/acl[2], permit 1.1.1.1")

    def test_xml_ordered_rule_is_compliant_when_order_matches(self):
        """Identical configs are compliant when config_ordered=True."""
        config = "<root><acl>permit 1.1.1.1</acl><acl>deny 2.2.2.2</acl></root>"
        cc_obj = self._run_xml_compliance(config, config, self.compliance_rule_xml_ordered)

        self.assertTrue(cc_obj.compliance)

    def test_xml_compliance_ordered_reflects_the_rule(self):
        """The `ordered` flag stored on the result mirrors the rule's config_ordered setting."""
        config = "<root><a>1</a></root>"
        for rule in (self.compliance_rule_xml, self.compliance_rule_xml_ordered):
            with self.subTest(config_ordered=rule.config_ordered):
                cc_obj = self._run_xml_compliance(config, config, rule)

                self.assertEqual(cc_obj.ordered, rule.config_ordered)

    def test_xml_compliance_persists_original_config(self):
        """Sorting is only used for comparison; the stored actual and intended configs are left untouched."""
        actual = "<root><item>zebra</item><item>apple</item></root>"
        intended = "<root><item>apple</item><item>zebra</item></root>"
        cc_obj = create_config_compliance(
            self.device, actual=actual, intended=intended, compliance_rule=self.compliance_rule_xml
        )
        cc_obj.refresh_from_db()

        self.assertTrue(cc_obj.compliance)
        self.assertEqual(cc_obj.actual, actual)
        self.assertEqual(cc_obj.intended, intended)

    def test_create_config_compliance_unique_failure(self):
        """Raises error when attempting to create duplicate."""
        ConfigCompliance.objects.create(
            device=self.device,
            rule=self.compliance_rule_json,
            actual={"foo": {"bar-1": "baz"}},
            intended={"foo": {"bar-2": "baz"}},
            missing={},
            extra={},
        )
        with self.assertRaises(ValidationError):
            ConfigCompliance.objects.create(
                device=self.device,
                rule=self.compliance_rule_json,
                compliance=False,
                actual={"foo": {"bar-1": "baz"}},
                intended={"foo": {"bar-2": "baz"}},
                missing={},
                extra={},
            )

    def test_create_config_compliance_success_compliant(self):
        """Successful."""
        cc_obj = ConfigCompliance.objects.create(
            device=self.device,
            rule=self.compliance_rule_json,
            actual={"foo": {"bar-1": "baz"}},
            intended={"foo": {"bar-1": "baz"}},
        )

        self.assertTrue(cc_obj.compliance)
        self.assertEqual(cc_obj.missing, "")
        self.assertEqual(cc_obj.extra, "")

    def test_config_compliance_signal_change_platform(self):
        """Make sure signal is working."""
        ConfigCompliance.objects.create(
            device=self.device,
            rule=self.compliance_rule_json,
            actual={"foo": {"bar-1": "baz"}},
            intended={"foo": {"bar-1": "baz"}},
        )
        self.assertEqual(ConfigCompliance.objects.filter(device=self.device).count(), 1)
        self.device.platform = Platform.objects.create(name="Platform Change")
        new_rule_json = create_feature_rule_json(self.device)

        ConfigCompliance.objects.create(
            device=self.device,
            rule=new_rule_json,
            actual={"foo": {"bar-1": "baz"}},
            intended={"foo": {"bar-1": "baz"}},
        )
        self.assertEqual(ConfigCompliance.objects.filter(device=self.device).count(), 1)

    def test_update_or_create(self):
        """We test this to ensure regression against
        https://docs.djangoproject.com/en/5.1/releases/4.2/#setting-update-fields-in-model-save-may-now-be-required."""

        remediation_setting = RemediationSetting.objects.create(
            platform=self.device.platform,
            remediation_type=RemediationTypeChoice.TYPE_HIERCONFIG,
        )

        cc_obj, _ = ConfigCompliance.objects.update_or_create(
            device=self.device,
            rule=self.compliance_rule_cli,
            defaults={
                "actual": "ntp 1.1.1.1\nntp 2.2.2.2",
                "intended": "ntp 1.1.1.1\nntp 3.3.3.3",
            },
        )

        self.assertFalse(cc_obj.compliance)
        self.assertFalse(cc_obj.compliance_int)
        self.assertEqual(cc_obj.missing, "ntp 3.3.3.3")
        self.assertEqual(cc_obj.extra, "ntp 2.2.2.2")
        self.assertEqual(cc_obj.remediation, "no ntp 2.2.2.2\nntp 3.3.3.3")
        self.assertFalse(cc_obj.ordered)

        remediation_setting.config_ordered = True
        remediation_setting.save()
        # We run again to ensure this works, the issue actually only shows on
        # when `update_fields` is set
        cc_obj_2, _ = ConfigCompliance.objects.update_or_create(
            device=self.device,
            rule=self.compliance_rule_cli,
            defaults={
                "actual": "ntp 1.1.1.1\nntp 2.2.2.2",
                "intended": "ntp 1.1.1.1\nntp 2.2.2.2",
            },
        )

        self.assertTrue(cc_obj_2.compliance)
        self.assertTrue(cc_obj_2.compliance_int)
        self.assertEqual(cc_obj_2.missing, "")
        self.assertEqual(cc_obj_2.extra, "")
        self.assertEqual(cc_obj_2.remediation, "")
        self.assertTrue(cc_obj_2.ordered)

        # Ensure that the .save() is not effected.

        cc_obj_3 = ConfigCompliance.objects.get(device=self.device, rule=self.compliance_rule_cli)
        cc_obj_3.intended = "ntp 1.1.1.1\nntp 3.3.3.3"
        cc_obj_3.save()

        self.assertFalse(cc_obj_3.compliance)
        self.assertFalse(cc_obj_3.compliance_int)
        self.assertEqual(cc_obj_3.missing, "ntp 3.3.3.3")
        self.assertEqual(cc_obj_3.extra, "ntp 2.2.2.2")
        self.assertEqual(cc_obj_3.remediation, "no ntp 2.2.2.2\nntp 3.3.3.3")


class GoldenConfigTestCase(TestCase):
    """Test GoldenConfig Model."""


class ComplianceRuleTestCase(TestCase):
    """Test ComplianceRule Model."""

    @classmethod
    def setUpTestData(cls):
        """Set up a device, and so a platform, and features for YANG rules."""
        cls.device = create_device()
        cls.vlan = ComplianceFeature.objects.create(name="vlan", slug="vlan")
        cls.vlan_member = ComplianceFeature.objects.create(name="vlan_member", slug="vlan_member")

    def yang_rule(self, match_config, feature=None, **kwargs):
        """Return an unsaved YANG rule on the device's platform."""
        return ComplianceRule(
            feature=feature or self.vlan,
            platform=self.device.platform,
            config_type=ComplianceRuleConfigTypeChoice.TYPE_YANG,
            match_config=match_config,
            **kwargs,
        )

    def test_valid_yang_rule_saves(self):
        rule = self.yang_rule("/restconf/data/sonic-vlan:sonic-vlan\n")
        rule.validated_save()
        self.assertEqual(rule.match_config, "/restconf/data/sonic-vlan:sonic-vlan\n")

    def test_invalid_yang_rules_are_rejected(self):
        cases = [
            ("", {}, "match_config", "no YANG path set to match"),
            ("/restconf/data/a:a\n/restconf/data/b:b", {}, "match_config", "exactly one path"),
            ("sonic-vlan:sonic-vlan", {}, "match_config", "is not a full YANG path"),
            ("/restconf/data/sonic-vlan", {}, "match_config", "is not a full YANG path"),
            (
                "/restconf/data/sonic-vlan:sonic-vlan",
                {"config_remediation": True},
                "config_remediation",
                "not supported",
            ),
        ]
        for match_config, kwargs, field, message in cases:
            with self.subTest(match_config=match_config, **kwargs):
                with self.assertRaises(ValidationError) as context:
                    self.yang_rule(match_config, **kwargs).validated_save()
                self.assertIn(message, " ".join(context.exception.message_dict[field]))

    def test_yang_rules_on_one_container_with_different_subpaths_are_allowed(self):
        self.yang_rule("/restconf/data/sonic-vlan:sonic-vlan/VLAN").validated_save()
        self.yang_rule("/restconf/data/sonic-vlan:sonic-vlan/VLAN_MEMBER", feature=self.vlan_member).validated_save()

    def test_two_yang_rules_stored_in_the_same_files_are_rejected(self):
        self.yang_rule("/restconf/data/sonic-vlan:sonic-vlan").validated_save()
        with self.assertRaises(ValidationError) as context:
            self.yang_rule("/api/v1/data/sonic-vlan:sonic-vlan", feature=self.vlan_member).validated_save()
        self.assertIn(
            "already uses `/restconf/data/sonic-vlan:sonic-vlan`", context.exception.message_dict["match_config"][0]
        )

    def test_editing_a_yang_rule_does_not_conflict_with_itself(self):
        rule = self.yang_rule("/restconf/data/sonic-vlan:sonic-vlan")
        rule.validated_save()
        rule.description = "VLANs"
        rule.validated_save()


class YangComplianceTestCase(TestCase):
    """Test compliance results for YANG rules."""

    @classmethod
    def setUpTestData(cls):
        """Set up an unordered and an ordered YANG rule."""
        cls.device = create_device()
        cls.rules = {}
        for ordered, path in [
            (False, "/restconf/data/sonic-vlan:sonic-vlan"),
            (True, "/restconf/data/sonic-port:sonic-port"),
        ]:
            feature = ComplianceFeature.objects.create(name=f"yang-{ordered}", slug=f"yang-{ordered}")
            cls.rules[ordered] = ComplianceRule.objects.create(
                feature=feature,
                platform=cls.device.platform,
                config_type=ComplianceRuleConfigTypeChoice.TYPE_YANG,
                config_ordered=ordered,
                match_config=path,
            )

    @staticmethod
    def vlans(*names):
        """Return a sonic-vlan document with the given VLAN names, in order."""
        return {"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [{"name": name} for name in names]}}}

    def test_unordered_rule_ignores_list_order(self):
        compliance = create_config_compliance(
            self.device, self.rules[False], self.vlans("Vlan10", "Vlan20"), self.vlans("Vlan20", "Vlan10")
        )
        self.assertTrue(compliance.compliance)
        self.assertFalse(compliance.ordered)

    def test_ordered_rule_treats_reordered_lists_as_non_compliant(self):
        compliance = create_config_compliance(
            self.device, self.rules[True], self.vlans("Vlan10", "Vlan20"), self.vlans("Vlan20", "Vlan10")
        )
        self.assertFalse(compliance.compliance)
        self.assertTrue(compliance.ordered)

    def test_missing_and_extra_list_deepdiff_paths(self):
        compliance = create_config_compliance(
            self.device, self.rules[False], self.vlans("Vlan10", "Vlan30"), self.vlans("Vlan10", "Vlan20")
        )
        self.assertFalse(compliance.compliance)
        self.assertEqual(compliance.missing, ["root['sonic-vlan:sonic-vlan']['VLAN']['VLAN_LIST'][1]['name']"])
        self.assertEqual(compliance.extra, ["root['sonic-vlan:sonic-vlan']['VLAN']['VLAN_LIST'][1]['name']"])

    def test_empty_backup_and_intended_are_compliant(self):
        self.assertTrue(create_config_compliance(self.device, self.rules[False], {}, {}).compliance)


class GoldenConfigSettingModelTestCase(TestCase):
    """Test GoldenConfigSetting Model."""

    @classmethod
    def setUpTestData(cls):
        """Get the golden config settings with the only allowed id."""
        create_git_repos()
        create_saved_queries()

        # Since we enforce a singleton pattern on this model, nuke the auto-created object.
        GoldenConfigSetting.objects.all().delete()
        cls.device_content_type = ContentType.objects.get(app_label="dcim", model="device")
        cls.dynamic_group = DynamicGroup.objects.create(
            name="test1 site site-4",
            content_type=cls.device_content_type,
            filter={},
        )

        cls.global_settings = GoldenConfigSetting.objects.create(  # pylint: disable=attribute-defined-outside-init
            name="test",
            slug="test",
            weight=1000,
            description="Test Description.",
            backup_path_template="{{ obj.location.parant.name }}/{{obj.name}}.cfg",
            intended_path_template="{{ obj.location.name }}/{{ obj.name }}.cfg",
            backup_test_connectivity=True,
            jinja_repository=GitRepository.objects.get(name="test-jinja-repo-1"),
            jinja_path_template="{{ obj.platform.name }}/main.j2",
            backup_repository=GitRepository.objects.get(name="test-backup-repo-1"),
            intended_repository=GitRepository.objects.get(name="test-intended-repo-1"),
            dynamic_group=cls.dynamic_group,
        )

    def test_absolute_url_success(self):
        """Verify that get_absolute_url() returns the expected URL."""
        url_string = self.global_settings.get_absolute_url()
        # Changed from assertEqual to assertIn to account for trailing slash added in later versions.
        self.assertIn(f"/plugins/golden-config/golden-config-setting/{self.global_settings.pk}", url_string)

    def test_good_graphql_query_invalid_starts_with(self):
        """Valid graphql query, however invalid in the usage with golden config app."""
        self.global_settings.sot_agg_query = GraphQLQuery.objects.get(name="GC-SoTAgg-Query-3")
        with self.assertRaises(ValidationError) as error:
            self.global_settings.clean()
        self.assertEqual(error.exception.message, "The GraphQL query must start with exactly `query ($device_id: ID!)`")

    def test_good_graphql_query_validate_starts_with(self):
        """Ensure clean() method returns None when valid query is sent through."""
        self.global_settings.sot_agg_query = GraphQLQuery.objects.get(name="GC-SoTAgg-Query-1")
        self.assertEqual(self.global_settings.clean(), None)

    def test_path_template_leading_slash(self):
        """A path template starting with `/` is rejected."""
        for field in ("backup_path_template", "intended_path_template", "jinja_path_template"):
            with self.subTest(field=field):
                setting = GoldenConfigSetting.objects.get(pk=self.global_settings.pk)
                setting.sot_agg_query = GraphQLQuery.objects.get(name="GC-SoTAgg-Query-1")
                setattr(setting, field, "/{{ obj.name }}.cfg")
                with self.assertRaises(ValidationError) as error:
                    setting.clean()
                self.assertIn(field, error.exception.message_dict)

    def test_get_for_device(self):
        """Test get_for_device method on GoldenConfigSettingManager."""
        device = create_device()

        # test that the highest weight GoldenConfigSetting is returned
        other_dynamic_group = DynamicGroup.objects.create(
            name="test get_for_device dg",
            content_type=self.device_content_type,
            filter={"name": [device.name]},
        )
        other_dynamic_group.update_cached_members()
        other_settings = GoldenConfigSetting.objects.create(
            name="test other",
            slug="testother",
            weight=100,
            description="Test Description.",
            backup_path_template="{{ obj.location.parant.name }}/{{obj.name}}.cfg",
            intended_path_template="{{ obj.location.name }}/{{ obj.name }}.cfg",
            backup_test_connectivity=True,
            jinja_repository=GitRepository.objects.get(name="test-jinja-repo-1"),
            jinja_path_template="{{ obj.platform.name }}/main.j2",
            backup_repository=GitRepository.objects.get(name="test-backup-repo-1"),
            intended_repository=GitRepository.objects.get(name="test-intended-repo-1"),
            dynamic_group=other_dynamic_group,
        )

        self.dynamic_group.update_cached_members()
        if hasattr(device, "_dynamic_groups"):  # clear Device.dynamic_groups cache in nautobot <2.3
            delattr(device, "_dynamic_groups")
        self.assertEqual(GoldenConfigSetting.objects.get_for_device(device), self.global_settings)

        other_settings.weight = 2000
        other_settings.save()
        self.assertEqual(GoldenConfigSetting.objects.get_for_device(device), other_settings)

        # test that no GoldenConfigSetting is returned when the device is not in the dynamic group
        self.dynamic_group.filter = {"name": [f"{device.name} nomatch"]}
        other_dynamic_group.filter = {"name": [f"{device.name} nomatch"]}
        self.dynamic_group.save()
        other_dynamic_group.save()
        self.dynamic_group.update_cached_members()
        other_dynamic_group.update_cached_members()
        if hasattr(device, "_dynamic_groups"):  # clear Device.dynamic_groups cache in nautobot <2.3
            delattr(device, "_dynamic_groups")
        self.assertIsNone(GoldenConfigSetting.objects.get_for_device(device))

    def test_get_for_device_weight_tie_breaks_on_name(self):
        """When two Settings share a weight, get_for_device returns the lower-sorted name deterministically."""
        device = create_device()
        winner = None
        for name in ["zzz-setting", "aaa-setting"]:
            tie_dynamic_group = DynamicGroup.objects.create(
                name=f"tie dg {name}",
                content_type=self.device_content_type,
                filter={"name": [device.name]},
            )
            tie_dynamic_group.update_cached_members()
            setting = GoldenConfigSetting.objects.create(
                name=name,
                slug=name,
                weight=500,
                description="Test Description.",
                backup_path_template="{{ obj.location.parant.name }}/{{obj.name}}.cfg",
                intended_path_template="{{ obj.location.name }}/{{ obj.name }}.cfg",
                backup_test_connectivity=True,
                jinja_repository=GitRepository.objects.get(name="test-jinja-repo-1"),
                jinja_path_template="{{ obj.platform.name }}/main.j2",
                backup_repository=GitRepository.objects.get(name="test-backup-repo-1"),
                intended_repository=GitRepository.objects.get(name="test-intended-repo-1"),
                dynamic_group=tie_dynamic_group,
            )
            # The alphabetically-lowest name is the expected winner regardless of creation order.
            if winner is None or setting.name < winner.name:
                winner = setting

        self.dynamic_group.filter = {"name": [f"{device.name} nomatch"]}
        self.dynamic_group.save()
        self.dynamic_group.update_cached_members()
        if hasattr(device, "_dynamic_groups"):  # clear Device.dynamic_groups cache in nautobot <2.3
            delattr(device, "_dynamic_groups")
        self.assertEqual(GoldenConfigSetting.objects.get_for_device(device), winner)

    def test_feature_flag_defaults_match_previous_app_defaults(self):
        """A new Setting enables every feature except postprocessing, as the app-level settings did."""
        instance = GoldenConfigSetting()
        for feature in ("backup", "intended", "compliance", "plan", "deploy", "sotagg"):
            with self.subTest(feature=feature):
                self.assertTrue(getattr(instance, f"enable_{feature}"))
        self.assertFalse(instance.enable_postprocessing)

    def test_get_jinja_template_path_for_device(self):
        """Test get_jinja_template_path_for_device method on GoldenConfigSetting."""
        device = create_device()
        self.assertEqual(
            self.global_settings.get_jinja_template_path_for_device(device),
            f"{self.global_settings.jinja_repository.filesystem_path}/Platform 1/main.j2",
        )
        self.global_settings.jinja_repository = None
        self.global_settings.save()
        self.assertIsNone(self.global_settings.get_jinja_template_path_for_device(device))


class GoldenConfigSettingCleanTestCase(TestCase):
    """Validate the Intended-enabled requirement surfaces as a non-blocking warning, not a clean() error."""

    @classmethod
    def setUpTestData(cls):
        create_git_repos()
        create_saved_queries()
        GoldenConfigSetting.objects.all().delete()
        cls.dynamic_group = DynamicGroup.objects.create(
            name="clean-test-dg",
            content_type=ContentType.objects.get(app_label="dcim", model="device"),
            filter={},
        )

    def _make_setting(self, **overrides):
        defaults = {
            "name": "clean-test",
            "slug": "clean-test",
            "weight": 1000,
            "dynamic_group": self.dynamic_group,
            "enable_backup": False,
            "enable_intended": False,
            "enable_compliance": False,
            "enable_plan": False,
            "enable_deploy": False,
            "enable_sotagg": False,
        }
        defaults.update(overrides)
        return GoldenConfigSetting(**defaults)

    def test_sotagg_enabled_requires_graphql_query(self):
        """clean() rejects SoT Aggregation enabled without a GraphQL query and accepts it once one is set."""
        setting = self._make_setting(enable_sotagg=True)
        with self.assertRaises(ValidationError) as error:
            setting.clean()
        self.assertIn("sot_agg_query", error.exception.message_dict)

        setting.sot_agg_query = GraphQLQuery.objects.get(name="GC-SoTAgg-Query-1")
        setting.clean()

    def test_sotagg_disabled_allows_missing_graphql_query(self):
        """A Setting with SoT Aggregation disabled cleans without a GraphQL query."""
        self._make_setting(enable_sotagg=False).clean()

    def test_intended_enabled_reports_missing_requirements_without_raising(self):
        """When intended is enabled, clean() does not raise; get_missing_intended_requirements() reports the gaps."""
        setting = self._make_setting(enable_intended=True)
        setting.clean()  # must not raise — saving an incomplete Setting is allowed.
        self.assertEqual(
            setting.get_missing_intended_requirements(),
            [
                "sot_agg_query",
                "jinja_repository",
                "jinja_path_template",
                "intended_repository",
                "intended_path_template",
            ],
        )

        setting.jinja_repository = GitRepository.objects.get(name="test-jinja-repo-1")
        setting.sot_agg_query = GraphQLQuery.objects.get(name="GC-SoTAgg-Query-1")
        setting.jinja_path_template = "{{obj.platform.name}}.j2"
        setting.intended_repository = GitRepository.objects.get(name="test-intended-repo-1")
        self.assertEqual(setting.get_missing_intended_requirements(), ["intended_path_template"])

        setting.intended_path_template = "{{obj.name}}.cfg"
        setting.clean()
        self.assertEqual(setting.get_missing_intended_requirements(), [])

    def test_intended_disabled_reports_no_requirements(self):
        """A Setting with intended disabled cleans cleanly and reports no missing requirements."""
        setting = self._make_setting(enable_intended=False)
        setting.clean()
        self.assertEqual(setting.get_missing_intended_requirements(), [])


class GoldenConfigSettingGetReposForSettingsTestCase(TestCase):
    """Exercise GoldenConfigSettingManager.get_repos_for_settings sync/push contract."""

    @classmethod
    def setUpTestData(cls):
        create_git_repos()
        create_saved_queries()
        GoldenConfigSetting.objects.all().delete()
        cls.backup_repo = GitRepository.objects.get(name="test-backup-repo-1")
        cls.intended_repo = GitRepository.objects.get(name="test-intended-repo-1")
        cls.jinja_repo = GitRepository.objects.get(name="test-jinja-repo-1")
        cls.dynamic_group = DynamicGroup.objects.create(
            name="repo-contract-dg",
            content_type=ContentType.objects.get(app_label="dcim", model="device"),
            filter={},
        )

    def _make_setting(self, **overrides):
        defaults = {
            "name": "repo-contract-setting",
            "slug": "repo-contract-setting",
            "weight": 1000,
            "dynamic_group": self.dynamic_group,
            "backup_repository": self.backup_repo,
            "backup_path_template": "{{obj.name}}.cfg",
            "intended_repository": self.intended_repo,
            "intended_path_template": "{{obj.name}}.cfg",
            "jinja_repository": self.jinja_repo,
            "jinja_path_template": "{{obj.platform.name}}.j2",
            "sot_agg_query": GraphQLQuery.objects.get(name="GC-SoTAgg-Query-1"),
            "enable_backup": True,
            "enable_intended": True,
            "enable_compliance": True,
        }
        defaults.update(overrides)
        return GoldenConfigSetting.objects.create(**defaults)

    def test_backup_job_enabled_pushes_only_backup_repo(self):
        setting = self._make_setting()
        sync, push = GoldenConfigSetting.objects.get_repos_for_settings(setting, "backup")
        self.assertEqual(set(sync), {self.backup_repo})
        self.assertEqual(set(push), {self.backup_repo})

    def test_backup_job_disabled_syncs_but_does_not_push(self):
        setting = self._make_setting(enable_backup=False)
        sync, push = GoldenConfigSetting.objects.get_repos_for_settings(setting, "backup")
        self.assertEqual(set(sync), {self.backup_repo})
        self.assertEqual(push, [])

    def test_intended_job_enabled_syncs_intended_and_jinja_but_pushes_only_intended(self):
        setting = self._make_setting()
        sync, push = GoldenConfigSetting.objects.get_repos_for_settings(setting, "intended")
        self.assertEqual(set(sync), {self.intended_repo, self.jinja_repo})
        self.assertEqual(set(push), {self.intended_repo})

    def test_intended_job_disabled_syncs_but_does_not_push(self):
        setting = self._make_setting(enable_intended=False)
        sync, push = GoldenConfigSetting.objects.get_repos_for_settings(setting, "intended")
        self.assertEqual(set(sync), {self.intended_repo, self.jinja_repo})
        self.assertEqual(push, [])

    def test_compliance_job_syncs_both_repos_and_never_pushes(self):
        setting = self._make_setting(enable_backup=False, enable_intended=False)
        sync, push = GoldenConfigSetting.objects.get_repos_for_settings(setting, "compliance")
        self.assertEqual(set(sync), {self.backup_repo, self.intended_repo})
        self.assertEqual(push, [])

    def test_all_job_pushes_only_enabled_feature_repos(self):
        setting = self._make_setting(enable_backup=True, enable_intended=False)
        sync, push = GoldenConfigSetting.objects.get_repos_for_settings(setting, "all")
        self.assertEqual(set(sync), {self.backup_repo, self.intended_repo, self.jinja_repo})
        self.assertEqual(set(push), {self.backup_repo})

    def test_single_setting_accepted_in_place_of_iterable(self):
        setting = self._make_setting()
        sync, push = GoldenConfigSetting.objects.get_repos_for_settings(setting, "backup")
        self.assertEqual(set(sync), {self.backup_repo})
        self.assertEqual(set(push), {self.backup_repo})


class GoldenConfigSettingGitModelTestCase(TestCase):
    """Test GoldenConfigSetting Model."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Setup test data."""
        create_git_repos()

        # Since we enforced a singleton pattern on this model in 0.9 release migrations, nuke any auto-created objects.
        GoldenConfigSetting.objects.all().delete()
        content_type = ContentType.objects.get(app_label="dcim", model="device")
        dynamic_group = DynamicGroup.objects.create(
            name="test1 site site-4",
            content_type=content_type,
            filter={},
        )

        # Create fresh new object, populate accordingly.
        cls.golden_config = GoldenConfigSetting.objects.create(  # pylint: disable=attribute-defined-outside-init
            name="test",
            slug="test",
            weight=1000,
            description="Test Description.",
            backup_path_template="{{ obj.location.parant.name }}/{{obj.name}}.cfg",
            intended_path_template="{{ obj.location.name }}/{{ obj.name }}.cfg",
            backup_test_connectivity=True,
            jinja_repository=GitRepository.objects.get(name="test-jinja-repo-1"),
            jinja_path_template="{{ obj.platform.name }}/main.j2",
            backup_repository=GitRepository.objects.get(name="test-backup-repo-1"),
            intended_repository=GitRepository.objects.get(name="test-intended-repo-1"),
            dynamic_group=dynamic_group,
        )

    def test_model_success(self):
        """Create a new instance of the GoldenConfigSettings model."""
        self.assertEqual(self.golden_config.name, "test")
        self.assertEqual(self.golden_config.slug, "test")
        self.assertEqual(self.golden_config.weight, 1000)
        self.assertEqual(self.golden_config.description, "Test Description.")
        self.assertEqual(self.golden_config.backup_path_template, "{{ obj.location.parant.name }}/{{obj.name}}.cfg")
        self.assertEqual(self.golden_config.intended_path_template, "{{ obj.location.name }}/{{ obj.name }}.cfg")
        self.assertTrue(self.golden_config.backup_test_connectivity)
        self.assertEqual(self.golden_config.jinja_repository, GitRepository.objects.get(name="test-jinja-repo-1"))
        self.assertEqual(self.golden_config.jinja_path_template, "{{ obj.platform.name }}/main.j2")
        self.assertEqual(self.golden_config.backup_repository, GitRepository.objects.get(name="test-backup-repo-1"))
        self.assertEqual(self.golden_config.intended_repository, GitRepository.objects.get(name="test-intended-repo-1"))

    def test_removing_git_repos(self):
        """Ensure we cannot remove the Git Repository objects while still attached to GC setting."""
        with self.assertRaises(ProtectedError):
            GitRepository.objects.all().delete()

    def test_clean_up(self):
        """Delete all objects created of GoldenConfigSetting type."""
        GoldenConfigSetting.objects.all().delete()
        self.assertEqual(GoldenConfigSetting.objects.all().count(), 0)


class ConfigRemoveModelTestCase(TestCase):
    """Test ConfigRemove Model."""

    @classmethod
    def setUpTestData(cls):
        """Setup Object."""
        cls.platform = Platform.objects.create(name="Cisco IOS", network_driver="cisco_ios")
        cls.line_removal = ConfigRemove.objects.create(
            name="foo", platform=cls.platform, description="foo bar", regex="^Back.*"
        )

    def test_add_line_removal_entry(self):
        """Test Add Object."""
        self.assertEqual(self.line_removal.name, "foo")
        self.assertEqual(self.line_removal.description, "foo bar")
        self.assertEqual(self.line_removal.regex, "^Back.*")

    def test_edit_line_removal_entry(self):
        """Test Edit Object."""
        new_name = "Line Remove"
        new_desc = "Testing Remove Running Config Line"
        new_regex = "^Running.*"
        self.line_removal.name = new_name
        self.line_removal.description = new_desc
        self.line_removal.regex = new_regex
        self.line_removal.save()

        self.assertEqual(self.line_removal.name, new_name)
        self.assertEqual(self.line_removal.description, new_desc)
        self.assertEqual(self.line_removal.regex, new_regex)


class ConfigReplaceModelTestCase(TestCase):
    """Test ConfigReplace Model."""

    @classmethod
    def setUpTestData(cls):
        """Setup Object."""
        cls.platform = Platform.objects.create(name="Cisco IOS", network_driver="cisco_ios")
        cls.line_replace = ConfigReplace.objects.create(
            name="foo",
            platform=cls.platform,
            description="foo bar",
            regex=r"username(\S+)",
            replace="<redacted>",
        )

    def test_add_line_replace_entry(self):
        """Test Add Object."""
        self.assertEqual(self.line_replace.name, "foo")
        self.assertEqual(self.line_replace.description, "foo bar")
        self.assertEqual(self.line_replace.regex, r"username(\S+)")
        self.assertEqual(self.line_replace.replace, "<redacted>")

    def test_edit_line_replace_entry(self):
        """Test Edit Object."""
        new_name = "Line Replacement"
        new_desc = "Testing Replacing Config Line"
        new_regex = r"password(\S+)"
        self.line_replace.name = new_name
        self.line_replace.description = new_desc
        self.line_replace.regex = new_regex
        self.line_replace.save()

        self.assertEqual(self.line_replace.name, new_name)
        self.assertEqual(self.line_replace.description, new_desc)
        self.assertEqual(self.line_replace.regex, new_regex)
        self.assertEqual(self.line_replace.replace, "<redacted>")


class ConfigPlanModelTestCase(TestCase):
    """Test ConfigPlan Model."""

    @classmethod
    def setUpTestData(cls):
        """Setup Object."""
        cls.device = create_device()
        cls.rule = create_feature_rule_json(cls.device)
        cls.feature = cls.rule.feature
        cls.status = Status.objects.get(name="Not Approved")
        cls.job_result = create_job_result()

    def test_create_config_plan_intended(self):
        """Test Create Object."""
        config_plan = ConfigPlan.objects.create(
            device=self.device,
            plan_type="intended",
            config_set="test intended config",
            change_control_id="1234",
            change_control_url="https://1234.example.com/",
            status=self.status,
            plan_result_id=self.job_result.id,
        )
        config_plan.feature.add(self.feature)
        config_plan.validated_save()
        self.assertEqual(config_plan.device, self.device)
        self.assertEqual(config_plan.feature.first(), self.feature)
        self.assertEqual(config_plan.config_set, "test intended config")
        self.assertEqual(config_plan.change_control_id, "1234")
        self.assertEqual(config_plan.status, self.status)
        self.assertEqual(config_plan.plan_type, "intended")

    def test_create_config_plan_intended_multiple_features(self):
        """Test Create Object."""
        rule2 = create_feature_rule_json(self.device, feature="feature2")
        config_plan = ConfigPlan.objects.create(
            device=self.device,
            plan_type="intended",
            config_set="test intended config",
            change_control_id="1234",
            change_control_url="https://1234.example.com/",
            status=self.status,
            plan_result_id=self.job_result.id,
        )
        config_plan.feature.set([self.feature, rule2.feature])
        config_plan.validated_save()
        self.assertEqual(config_plan.device, self.device)
        self.assertIn(self.feature.id, config_plan.feature.all().values_list("id", flat=True))
        self.assertIn(rule2.feature.id, config_plan.feature.all().values_list("id", flat=True))
        self.assertEqual(config_plan.config_set, "test intended config")
        self.assertEqual(config_plan.change_control_id, "1234")
        self.assertEqual(config_plan.status, self.status)
        self.assertEqual(config_plan.plan_type, "intended")

    def test_create_config_plan_missing(self):
        """Test Create Object."""
        config_plan = ConfigPlan.objects.create(
            device=self.device,
            plan_type="missing",
            config_set="test missing config",
            change_control_id="2345",
            change_control_url="https://2345.example.com/",
            status=self.status,
            plan_result_id=self.job_result.id,
        )
        config_plan.feature.add(self.feature)
        config_plan.validated_save()
        self.assertEqual(config_plan.device, self.device)
        self.assertEqual(config_plan.feature.first(), self.feature)
        self.assertEqual(config_plan.config_set, "test missing config")
        self.assertEqual(config_plan.change_control_id, "2345")
        self.assertEqual(config_plan.status, self.status)
        self.assertEqual(config_plan.plan_type, "missing")

    def test_create_config_plan_remediation(self):
        """Test Create Object."""
        config_plan = ConfigPlan.objects.create(
            device=self.device,
            plan_type="remediation",
            config_set="test remediation config",
            change_control_id="3456",
            change_control_url="https://3456.example.com/",
            status=self.status,
            plan_result_id=self.job_result.id,
        )
        config_plan.feature.add(self.feature)
        config_plan.validated_save()
        self.assertEqual(config_plan.device, self.device)
        self.assertEqual(config_plan.feature.first(), self.feature)
        self.assertEqual(config_plan.config_set, "test remediation config")
        self.assertEqual(config_plan.change_control_id, "3456")
        self.assertEqual(config_plan.status, self.status)
        self.assertEqual(config_plan.plan_type, "remediation")

    def test_create_config_plan_manual(self):
        """Test Create Object."""
        config_plan = ConfigPlan.objects.create(
            device=self.device,
            plan_type="manual",
            config_set="test manual config",
            plan_result_id=self.job_result.id,
        )
        self.assertEqual(config_plan.device, self.device)
        self.assertEqual(config_plan.config_set, "test manual config")
        self.assertEqual(config_plan.plan_type, "manual")


class RemediationSettingModelTestCase(TestCase):
    """Test Remediation Setting Model."""

    @classmethod
    def setUpTestData(cls):
        """Setup Object."""
        cls.platform = Platform.objects.create(name="Cisco IOS", network_driver="cisco_ios")
        cls.remediation_options = {
            "optionA": "someValue",
            "optionB": "someotherValue",
            "optionC": "anotherValue",
        }

    def test_create_remediation_setting_hier(self):
        """Test Create Hier Remediation Setting."""
        remediation_setting = RemediationSetting.objects.create(
            platform=self.platform,
            remediation_type=RemediationTypeChoice.TYPE_HIERCONFIG,
            remediation_options=self.remediation_options,
        )
        self.assertEqual(remediation_setting.platform, self.platform)
        self.assertEqual(remediation_setting.remediation_type, RemediationTypeChoice.TYPE_HIERCONFIG)
        self.assertEqual(remediation_setting.remediation_options, self.remediation_options)

    def test_create_remediation_setting_custom(self):
        """Test Create Custom Remediation Setting."""
        remediation_setting = RemediationSetting.objects.create(
            platform=self.platform,
            remediation_type=RemediationTypeChoice.TYPE_CUSTOM,
            remediation_options=self.remediation_options,
        )
        self.assertEqual(remediation_setting.platform, self.platform)
        self.assertEqual(remediation_setting.remediation_type, RemediationTypeChoice.TYPE_CUSTOM)
        self.assertEqual(remediation_setting.remediation_options, self.remediation_options)

    def test_create_remediation_setting_default_values(self):
        """Test Create Default Remediation Setting"""
        remediation_setting = RemediationSetting.objects.create(
            platform=self.platform,
        )
        self.assertEqual(remediation_setting.platform, self.platform)
        self.assertEqual(remediation_setting.remediation_type, RemediationTypeChoice.TYPE_HIERCONFIG)
        self.assertEqual(remediation_setting.remediation_options, {})


class GetHierConfigRemediationTestCase(TestCase):
    """Test _get_hierconfig_remediation function."""

    def test_successful_remediation(self):
        """Test successful remediation generation."""
        device = create_device()
        compliance_rule_cli = create_feature_rule_cli_with_remediation(device)

        RemediationSetting.objects.create(
            platform=device.platform,
            remediation_type=RemediationTypeChoice.TYPE_HIERCONFIG,
            remediation_options={},
        )
        config_compliance = ConfigCompliance(
            device=device,
            rule=compliance_rule_cli,
            actual="interface Ethernet1\n  no shutdown",
            intended="interface Ethernet1\n  description Test\n  no shutdown\n",
        )
        remediation = _get_hierconfig_remediation(config_compliance)

        self.assertIsInstance(remediation, str)
        self.assertIn("interface Ethernet1\n  description Test", remediation)

    def test_successful_remediation_with_options(self):
        """Test successful remediation generation with options (Issue #1061)."""
        device = create_device()
        compliance_rule_cli = create_feature_rule_cli_with_remediation(device)

        remediation_options = {"idempotent_commands": [{"lineage": [{"startswith": "foo"}]}]}
        actual = "foo test"
        intended = "foo bar"

        RemediationSetting.objects.create(
            platform=device.platform,
            remediation_type=RemediationTypeChoice.TYPE_HIERCONFIG,
            remediation_options=remediation_options,
        )
        config_compliance = ConfigCompliance(
            device=device,
            rule=compliance_rule_cli,
            actual=actual,
            intended=intended,
        )
        remediation = _get_hierconfig_remediation(config_compliance)
        self.assertIsInstance(remediation, str)
        self.assertEqual(remediation, intended)

    def test_remediation_options_merge(self):
        """Test that remediation options are merged with the default options (Issue #915)."""
        device = create_device()
        compliance_rule_cli = create_feature_rule_cli_with_remediation(device)
        # This adds 'foo' as an idempotent command,
        # but should not override the existing idempotent command 'errdisable recovery interval'.
        remediation_options = {"idempotent_commands": [{"lineage": [{"startswith": "foo"}]}]}
        actual = "errdisable recovery interval 100\n!\nfoo test"
        intended = "errdisable recovery interval 200\n!\nfoo bar"
        expected = "errdisable recovery interval 200\nfoo bar"
        RemediationSetting.objects.create(
            platform=device.platform,
            remediation_type=RemediationTypeChoice.TYPE_HIERCONFIG,
            remediation_options=remediation_options,
        )
        config_compliance = ConfigCompliance(
            device=device,
            rule=compliance_rule_cli,
            actual=actual,
            intended=intended,
        )
        remediation = _get_hierconfig_remediation(config_compliance)
        self.assertIsInstance(remediation, str)
        self.assertEqual(remediation, expected)

    def test_platform_not_supported_by_hierconfig(self):
        """Test error when platform is not supported by hierconfig."""
        device = create_device()
        device.platform.network_driver = "unsupported_driver"
        device.platform.save()

        compliance_rule_cli = create_feature_rule_cli_with_remediation(device)

        config_compliance = ConfigCompliance(
            device=device,
            rule=compliance_rule_cli,
            actual="interface Ethernet1\n  no shutdown",
            intended="interface Ethernet1\n  description Test\n  no shutdown\n",
        )

        # Validate that calling the function raises a ValidationError
        with self.assertRaises(ValidationError) as context:
            _get_hierconfig_remediation(config_compliance)

        self.assertIn("not supported by hierconfig", str(context.exception))

    def test_no_remediation_settings_defined(self):
        """Test error when no remediation settings are defined for the platform."""
        device = create_device()
        compliance_rule_cli = create_feature_rule_cli_with_remediation(device)

        config_compliance = ConfigCompliance(
            device=device,
            rule=compliance_rule_cli,
            actual="interface Ethernet1\n  no shutdown",
            intended="interface Ethernet1\n  description Test\n  no shutdown\n",
        )
        # Make sure no remediation settings exist for this platform
        RemediationSetting.objects.filter(platform=device.platform).delete()

        with self.assertRaises(ValidationError) as context:
            _get_hierconfig_remediation(config_compliance)

        self.assertIn("has no Remediation Settings defined", str(context.exception))

    @patch("nautobot_golden_config.models.hconfig_v2_os_v3_platform_mapper")
    @patch("nautobot_golden_config.models.get_hconfig")
    @patch("nautobot_golden_config.models.WorkflowRemediation")
    def test_hierconfig_instantiation_error(self, mock_workflow_remediation, mock_get_hconfig, mock_mapper):
        """Test error when HierConfig instantiation fails."""
        device = create_device()
        compliance_rule_cli = create_feature_rule_cli_with_remediation(device)

        RemediationSetting.objects.create(
            platform=device.platform,
            remediation_type=RemediationTypeChoice.TYPE_HIERCONFIG,
        )

        # Set up mocks to raise an exception
        mock_mapper.return_value = "ios"
        mock_get_hconfig.side_effect = Exception("Test exception")

        # We won't reach the WorkflowRemediation instantiation, but configure it anyway
        # to satisfy pylint
        mock_instance = mock_workflow_remediation.return_value
        mock_instance.remediation_config_filtered_text.return_value = "mock remediation"

        # Create a mock ConfigCompliance object
        config_compliance = ConfigCompliance(
            device=device,
            rule=compliance_rule_cli,
            actual="interface Ethernet1\n  no shutdown",
            intended="interface Ethernet1\n  description Test\n  no shutdown\n",
        )

        # Validate that calling the function raises an Exception
        with self.assertRaises(Exception) as context:
            _get_hierconfig_remediation(config_compliance)

        self.assertIn("Cannot instantiate HierConfig", str(context.exception))

        # Verify mock usage
        mock_mapper.assert_called_once_with("ios")
        mock_get_hconfig.assert_called_once()
        # WorkflowRemediation should never be called since get_hconfig raises exception
        mock_workflow_remediation.assert_not_called()
