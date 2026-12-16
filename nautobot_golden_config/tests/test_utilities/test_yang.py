"""Unit tests for nautobot_golden_config.utilities.yang."""

import importlib.util
import os
import sys
import tempfile
from unittest.mock import MagicMock, patch

from nautobot.apps.testing import TestCase
from nornir_nautobot.exceptions import NornirNautobotException

from nautobot_golden_config.choices import ComplianceRuleConfigTypeChoice
from nautobot_golden_config.models import ComplianceFeature, ComplianceRule
from nautobot_golden_config.tests.conftest import create_device, create_feature_rule_json
from nautobot_golden_config.utilities.helper import get_django_env
from nautobot_golden_config.utilities.yang import (
    YangPath,
    YangValidator,
    check_yang_config_result,
    get_yang_file_path,
    get_yang_rules,
    get_yang_validator,
    parse_yang_path,
    render_yang_intended,
    strip_template_extension,
    write_yang_document,
)

LIBYANG_INSTALLED = importlib.util.find_spec("libyang") is not None
VLAN_PATH = YangPath("/restconf/data/sonic-vlan:sonic-vlan", "sonic-vlan", "sonic-vlan")
TEST_YANG_MODEL = """
module sonic-vlan {
    namespace "http://example.com/sonic-vlan";
    prefix svlan;
    container sonic-vlan {
        container VLAN {
            list VLAN_LIST {
                key "name";
                leaf name { type string { pattern "Vlan[0-9]+"; } }
                leaf vlanid { type uint16 { range "1..4094"; } }
            }
        }
    }
}
"""


class ParseYangPathTestCase(TestCase):
    """Test `parse_yang_path`."""

    def test_full_paths_give_module_container_and_subpath(self):
        cases = [
            ("/restconf/data/sonic-vlan:sonic-vlan", "sonic-vlan", "sonic-vlan", ()),
            ("/api/v1/data/sonic-vlan:sonic-vlan", "sonic-vlan", "sonic-vlan", ()),
            ("/restconf/data/sonic-port:sonic-port/PORT/PORT_LIST", "sonic-port", "sonic-port", ("PORT", "PORT_LIST")),
            (
                "/restconf/data/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST=Vlan10",
                "sonic-vlan",
                "sonic-vlan",
                ("VLAN", "VLAN_LIST=Vlan10"),
            ),
            ("/restconf/data/openconfig-interfaces:interfaces", "openconfig-interfaces", "interfaces", ()),
            (
                "/restconf/data/srl_nokia-system:system/srl_nokia-logging:logging",
                "srl_nokia-system",
                "system",
                ("srl_nokia-logging:logging",),
            ),
        ]
        for path, module, container, subpath in cases:
            with self.subTest(path=path):
                self.assertEqual(parse_yang_path(path), YangPath(path, module, container, subpath))

    def test_paths_that_are_not_full_yang_paths_are_rejected(self):
        for path in [
            "sonic-vlan:sonic-vlan",
            "/restconf/data/sonic-vlan",
            "",
            "/restconf/data/:sonic-vlan",
            "/restconf/data/sonic-vlan:sonic-vlan/",
            "/restconf/data/sonic-vlan:sonic-vlan/../../etc",
            "/restconf/data/sonic-vlan:sonic-vlan/.",
        ]:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "is not a full YANG path"):
                parse_yang_path(path)


class YangFileLayoutTestCase(TestCase):
    """Test where per-path YANG files go and how they are written."""

    def test_strip_template_extension_removes_only_a_literal_trailing_extension(self):
        cases = [
            ("{{ obj.name }}.cfg", "{{ obj.name }}"),
            ("{{ obj.name }}", "{{ obj.name }}"),
            ("{{ obj.platform.network_driver }}.j2", "{{ obj.platform.network_driver }}"),
            ("{{ obj.location.name }}/{{ obj.name }}.txt", "{{ obj.location.name }}/{{ obj.name }}"),
            ("static.cfg", "static"),
        ]
        for template, expected in cases:
            with self.subTest(template=template):
                self.assertEqual(strip_template_extension(template), expected)

    def test_get_yang_file_path_builds_container_module_then_subpath(self):
        cases = [
            ("/restconf/data/sonic-port:sonic-port", "/repo/leaf01/sonic-port/sonic-port.json"),
            ("/restconf/data/openconfig-system:system/ntp", "/repo/leaf01/system/openconfig-system/ntp.json"),
            (
                "/restconf/data/openconfig-system:system/aaa/server-groups/server-group=tacacs",
                "/repo/leaf01/system/openconfig-system/aaa/server-groups/server-group=tacacs.json",
            ),
        ]
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(get_yang_file_path("/repo", "leaf01", parse_yang_path(path), ".json"), expected)

    def test_top_level_key_is_the_target_node_with_its_module(self):
        cases = [
            ("/restconf/data/sonic-vlan:sonic-vlan", "sonic-vlan:sonic-vlan"),
            ("/restconf/data/openconfig-system:system/ntp", "openconfig-system:ntp"),
            ("/restconf/data/sonic-vlan:sonic-vlan/VLAN/VLAN_LIST=Vlan10", "sonic-vlan:VLAN_LIST"),
            ("/restconf/data/srl_nokia-system:system/srl_nokia-logging:logging/buffer", "srl_nokia-logging:buffer"),
        ]
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(parse_yang_path(path).top_level_key, expected)

    def test_write_yang_document_is_byte_identical_for_equal_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = os.path.join(tmp, "a", "doc.json"), os.path.join(tmp, "b", "doc.json")
            write_yang_document(first, {"b": 1, "a": {"y": 2, "x": 1}})
            write_yang_document(second, {"a": {"x": 1, "y": 2}, "b": 1})
            with open(first, "rb") as one, open(second, "rb") as two:
                self.assertEqual(one.read(), two.read())


class RenderYangIntendedTestCase(TestCase):
    """Test `render_yang_intended`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.tmp.cleanup)
        self.jinja_env = get_django_env()

    def write_snippet(self, content):
        """Write `content` as the `sonic-vlan` snippet in the temporary Jinja repo."""
        snippet = get_yang_file_path(self.tmp.name, "sonic", VLAN_PATH, ".j2")
        os.makedirs(os.path.dirname(snippet), exist_ok=True)
        with open(snippet, "w", encoding="utf8") as filehandler:
            filehandler.write(content)

    def render(self, validator=None):
        """Render the `sonic-vlan` snippet with a fixed context."""
        return render_yang_intended(
            yang_path=VLAN_PATH,
            jinja_root=self.tmp.name,
            rendered_jinja_template="sonic",
            jinja_env=self.jinja_env,
            context={"vlans": [10, 20]},
            validator=validator,
        )

    def test_yaml_and_json_snippets_give_the_same_document(self):
        expected = {
            "sonic-vlan:sonic-vlan": {
                "VLAN": {"VLAN_LIST": [{"name": "Vlan10", "vlanid": 10}, {"name": "Vlan20", "vlanid": 20}]}
            }
        }
        yaml_snippet = (
            "sonic-vlan:sonic-vlan:\n  VLAN:\n    VLAN_LIST:\n"
            "{% for vid in vlans %}\n      - name: Vlan{{ vid }}\n        vlanid: {{ vid }}\n{% endfor %}"
        )
        json_snippet = '{"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [{% for vid in vlans %}{"name": "Vlan{{ vid }}", "vlanid": {{ vid }}}{{ "," if not loop.last }}{% endfor %}]}}}'
        for snippet in [yaml_snippet, json_snippet]:
            with self.subTest(snippet=snippet[:20]):
                self.write_snippet(snippet)
                self.assertEqual(self.render(), expected)

    def test_empty_output_is_an_empty_document(self):
        self.write_snippet("{% if false %}sonic-vlan:sonic-vlan: {}{% endif %}")
        self.assertEqual(self.render(), {})

    def test_missing_snippet_raises_e3041(self):
        with self.assertRaisesRegex(NornirNautobotException, "E3041.*sonic/sonic-vlan/sonic-vlan.j2"):
            self.render()

    def test_unusable_output_raises_e3042(self):
        cases = {
            "undefined variable": "{{ missing }}",
            "not YAML": "sonic-vlan:sonic-vlan: [unclosed",
            "not a mapping": "- Vlan10",
            "wrong top-level key": "sonic-port:sonic-port: {}",
            "extra top-level key": "sonic-vlan:sonic-vlan: {}\nsonic-port:sonic-port: {}",
        }
        for label, snippet in cases.items():
            with self.subTest(label), self.assertRaisesRegex(NornirNautobotException, "E3042"):
                self.write_snippet(snippet)
                self.render()

    def test_snippet_below_the_container_renders_the_target_node(self):
        ntp_path = parse_yang_path("/restconf/data/openconfig-system:system/ntp")
        snippet = get_yang_file_path(self.tmp.name, "srl", ntp_path, ".j2")
        os.makedirs(os.path.dirname(snippet), exist_ok=True)
        with open(snippet, "w", encoding="utf8") as filehandler:
            filehandler.write("openconfig-system:ntp:\n  config:\n    enabled: true\n")
        document = render_yang_intended(
            yang_path=ntp_path,
            jinja_root=self.tmp.name,
            rendered_jinja_template="srl",
            jinja_env=self.jinja_env,
            context={},
        )
        self.assertEqual(document, {"openconfig-system:ntp": {"config": {"enabled": True}}})

    def test_validator_runs_on_the_rendered_document(self):
        self.write_snippet("sonic-vlan:sonic-vlan: {}")
        validator = MagicMock()
        self.render(validator=validator)
        validator.validate.assert_called_once_with(VLAN_PATH, {"sonic-vlan:sonic-vlan": {}})


class GetYangRulesTestCase(TestCase):
    """Test `get_yang_rules`."""

    def test_returns_only_yang_rules_keyed_by_network_driver(self):
        device = create_device()
        create_feature_rule_json(device)
        feature = ComplianceFeature.objects.create(name="vlan", slug="vlan")
        rule = ComplianceRule(
            feature=feature,
            platform=device.platform,
            config_type=ComplianceRuleConfigTypeChoice.TYPE_YANG,
            match_config="/restconf/data/sonic-vlan:sonic-vlan\n",
        )
        rule.save()
        self.assertEqual(get_yang_rules(), {"cisco_ios": [(rule, VLAN_PATH)]})


class YangValidatorTestCase(TestCase):
    """Test `YangValidator` and `get_yang_validator`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.tmp.cleanup)
        with open(os.path.join(self.tmp.name, "sonic-vlan.yang"), "w", encoding="utf8") as filehandler:
            filehandler.write(TEST_YANG_MODEL)

    def test_no_models_path_turns_validation_off(self):
        self.assertIsNone(get_yang_validator(""))

    def test_missing_libyang_raises_e3044(self):
        with patch.dict(sys.modules, {"libyang": None}):
            with self.assertRaisesRegex(NornirNautobotException, "E3044.*libyang is not installed"):
                YangValidator(self.tmp.name)

    def test_missing_models_folder_raises_e3044(self):
        if not LIBYANG_INSTALLED:
            self.skipTest("libyang not installed")
        with self.assertRaisesRegex(NornirNautobotException, "E3044.*does not exist"):
            YangValidator(os.path.join(self.tmp.name, "nope"))

    def test_valid_and_empty_documents_pass(self):
        if not LIBYANG_INSTALLED:
            self.skipTest("libyang not installed")
        validator = YangValidator(self.tmp.name)
        validator.validate(VLAN_PATH, {})
        validator.validate(
            VLAN_PATH, {"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [{"name": "Vlan10", "vlanid": 10}]}}}
        )

    def test_invalid_documents_raise_e3043(self):
        if not LIBYANG_INSTALLED:
            self.skipTest("libyang not installed")
        validator = YangValidator(self.tmp.name)
        cases = {
            "wrong type": {"name": "Vlan10", "vlanid": "ten"},
            "out of range": {"name": "Vlan10", "vlanid": 5000},
            "broken pattern": {"name": "vlan10", "vlanid": 10},
            "unknown leaf": {"name": "Vlan10", "vlanid": 10, "mtu": 9100},
        }
        for label, entry in cases.items():
            doc = {"sonic-vlan:sonic-vlan": {"VLAN": {"VLAN_LIST": [entry]}}}
            with self.subTest(label), self.assertRaisesRegex(NornirNautobotException, "E3043"):
                validator.validate(VLAN_PATH, doc)


class CheckYangConfigResultTestCase(TestCase):
    """Test `check_yang_config_result`."""

    def test_valid_result_returns_config_and_failed(self):
        result = {"config": {"/a:a": {}}, "failed": {"/b:b": "HTTP 404"}}
        self.assertEqual(check_yang_config_result(result, ["/a:a", "/b:b"]), ({"/a:a": {}}, {"/b:b": "HTTP 404"}))
        self.assertEqual(check_yang_config_result({"config": {"/a:a": {}}}, ["/a:a"]), ({"/a:a": {}}, {}))

    def test_results_that_break_the_contract_raise_e3046(self):
        cases = {
            "not a mapping": None,
            "no config": {"failed": {}},
            "failed not a mapping": {"config": {"/a:a": {}}, "failed": []},
            "path missing": {"config": {}, "failed": {}},
            "path in both": {"config": {"/a:a": {}}, "failed": {"/a:a": "x"}},
            "document not a mapping": {"config": {"/a:a": "text"}},
        }
        for label, result in cases.items():
            with self.subTest(label), self.assertRaisesRegex(NornirNautobotException, "E3046"):
                check_yang_config_result(result, ["/a:a"])
