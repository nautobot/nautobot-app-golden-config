"""Helpers for YANG compliance rules: path parsing, per-path files, intended rendering and validation."""

import json
import os
import re
import threading
from collections import defaultdict
from typing import NamedTuple, Optional

import yaml
from django.apps import apps
from jinja2 import Environment, FileSystemLoader, TemplateError
from nornir_nautobot.exceptions import NornirNautobotException

from nautobot_golden_config.choices import ComplianceRuleConfigTypeChoice
from nautobot_golden_config.error_codes import get_error_message

YANG_SEGMENT_RE = re.compile(r"(?P<module>[A-Za-z_][\w.-]*):(?P<container>[A-Za-z_][\w.-]*)")
# A RESTCONF path segment below the container: a node name, optionally module-qualified, optionally with list
# keys (`server=10.0.0.1`). Keys are percent-encoded, so they hold no `/`; the name cannot be `.` or `..`.
YANG_SUBPATH_SEGMENT_RE = re.compile(r"(?:(?P<module>[A-Za-z_][\w.-]*):)?(?P<name>[A-Za-z_][\w.-]*)(?:=[^/]*)?")
# A literal file extension at the end of a path template, after its last Jinja expression.
TEMPLATE_EXTENSION_RE = re.compile(r"\.[A-Za-z0-9]+$")


class YangPath(NamedTuple):
    """A YANG rule path: its first `module:container` segment and the segments below it, which name its files."""

    path: str
    module: str
    container: str
    subpath: tuple[str, ...] = ()

    @property
    def file_parts(self) -> tuple[str, ...]:
        """Folders and file name, without extension, relative to a rendered path template.

        `/restconf/data/sonic-vlan:sonic-vlan` gives `("sonic-vlan", "sonic-vlan")` and
        `/restconf/data/openconfig-system:system/ntp` gives `("system", "openconfig-system", "ntp")`.
        """
        return (self.container, self.module, *self.subpath)

    @property
    def top_level_key(self) -> str:
        """The top-level key of the document a RESTCONF server returns for the path (RFC 8040).

        It is the target node's name, qualified with the module of its nearest qualified ancestor.
        """
        module, name = self.module, self.container
        for segment in self.subpath:
            match = YANG_SUBPATH_SEGMENT_RE.fullmatch(segment)
            module, name = match["module"] or module, match["name"]
        return f"{module}:{name}"


def parse_yang_path(path: str) -> YangPath:
    """Split a full YANG path such as `/restconf/data/sonic-vlan:sonic-vlan/VLAN` into its parts.

    Segments before the first segment of the form `module:container` are the server's root and play no part in
    the file names. The `module:container` segment and every segment after it, list keys included, do.

    Raises:
        ValueError: When `path` has no leading `/`, no `module:container` segment, or a segment after it that is
            not a node name with optional module prefix and list keys.
    """
    error = f"`{path}` is not a full YANG path, for example `/restconf/data/sonic-vlan:sonic-vlan`."
    if not path.startswith("/"):
        raise ValueError(error)
    segments = path.split("/")
    for index, segment in enumerate(segments):
        match = YANG_SEGMENT_RE.fullmatch(segment)
        if match:
            subpath = tuple(segments[index + 1 :])
            if not all(YANG_SUBPATH_SEGMENT_RE.fullmatch(part) for part in subpath):
                raise ValueError(error)
            return YangPath(path=path, module=match["module"], container=match["container"], subpath=subpath)
    raise ValueError(error)


def strip_template_extension(path_template: str) -> str:
    """Remove a literal file extension from the end of a `*_path_template`, before it is rendered.

    `{{ obj.name }}.cfg` becomes `{{ obj.name }}`, so YANG files sit in a `leaf01/` folder beside `leaf01.cfg`.
    An extension produced by rendering, such as the domain in a device named `leaf01.example.com`, is kept.
    """
    head, _, tail = path_template.rpartition("}}")
    return f"{head}{_}{TEMPLATE_EXTENSION_RE.sub('', tail)}"


def get_yang_file_path(repo_path: str, rendered_template: str, yang_path: YangPath, extension: str) -> str:
    """Return `<repo_path>/<rendered_template>/<container>/<module>[/<subpath>...]<extension>`.

    `rendered_template` is a `*_path_template` passed through `strip_template_extension` and then rendered.
    """
    *folders, name = yang_path.file_parts
    return os.path.join(repo_path, rendered_template, *folders, f"{name}{extension}")


def canonical_json(doc: dict) -> str:
    """Serialize a YANG document the same way every time, so equal documents give byte-identical files."""
    return json.dumps(doc, indent=4, sort_keys=True) + "\n"


def write_yang_document(file_path: str, doc: dict) -> None:
    """Write `doc` as canonical JSON to `file_path`, creating missing folders."""
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, "w", encoding="utf8") as filehandler:
        filehandler.write(canonical_json(doc))


def check_yang_config_result(result, paths: list[str]) -> tuple[dict, dict]:
    """Check a dispatcher's `get_yang_config` result against its contract; return its `config` and `failed` maps.

    The result must be `{"config": {path: document}, "failed": {path: reason}}`, with each document a mapping and
    every requested path in exactly one of the two maps. `failed` may be left out when nothing failed.

    Raises:
        NornirNautobotException: `E3046` naming the first way the result breaks the contract.
    """

    def broken(detail):
        return NornirNautobotException(get_error_message("E3046", detail=detail))

    if not isinstance(result, dict) or not isinstance(result.get("config"), dict):
        raise broken("the result has no `config` mapping")
    config, failed = result["config"], result.get("failed", {})
    if not isinstance(failed, dict):
        raise broken("`failed` is not a mapping")
    for path in paths:
        if (path in config) == (path in failed):
            where = "both `config` and `failed`" if path in config else "neither `config` nor `failed`"
            raise broken(f"path `{path}` is in {where}")
        if path in config and not isinstance(config[path], dict):
            raise broken(f"the document for `{path}` is not a mapping")
    return config, failed


def get_yang_rules() -> dict[str, list[tuple]]:
    """Return every YANG compliance rule as `{network_driver: [(rule, YangPath), ...]}`, from one query."""
    # `apps.get_model` rather than an import: `models` imports this module for `parse_yang_path`.
    compliance_rule_model = apps.get_model("nautobot_golden_config", "ComplianceRule")
    rules = defaultdict(list)
    queryset = compliance_rule_model.objects.filter(config_type=ComplianceRuleConfigTypeChoice.TYPE_YANG)
    for rule in queryset.select_related("platform", "feature"):
        rules[str(rule.platform.network_driver)].append((rule, parse_yang_path(rule.match_config.strip())))
    return rules


def get_file_rule_drivers() -> set[str]:
    """Return the network drivers that have CLI, JSON or XML rules; a driver with only YANG rules is not in it."""
    compliance_rule_model = apps.get_model("nautobot_golden_config", "ComplianceRule")
    return set(
        compliance_rule_model.objects.exclude(config_type=ComplianceRuleConfigTypeChoice.TYPE_YANG).values_list(
            "platform__network_driver", flat=True
        )
    )


class YangValidator:
    """Validates YANG documents against every model in a folder, with one shared libyang context.

    Build one per job run: loading the models takes a fraction of a second, and Nornir threads share it.
    """

    def __init__(self, models_path: str):
        """Load every `.yang` file in `models_path`.

        Raises:
            NornirNautobotException: `E3044` when libyang is not installed, the folder does not exist, or a
                model does not load.
        """
        try:
            import libyang  # pylint: disable=import-outside-toplevel  # Optional dependency: the `yang` extra.
        except ImportError as err:
            raise NornirNautobotException(
                get_error_message("E3044", detail="libyang is not installed, install the `yang` extra")
            ) from err
        if not os.path.isdir(models_path):
            raise NornirNautobotException(get_error_message("E3044", detail=f"folder `{models_path}` does not exist"))

        self._error_class = libyang.LibyangError
        self._lock = threading.Lock()
        self._context = libyang.Context(models_path)
        # SONiC models reference each other in their constraints, so every model must be loaded, not just
        # the one a document belongs to.
        for file_name in sorted(os.listdir(models_path)):
            if not file_name.endswith(".yang"):
                continue
            module = file_name[: -len(".yang")].split("@")[0]
            try:
                self._context.load_module(module)
            except libyang.LibyangError as err:
                raise NornirNautobotException(
                    get_error_message("E3044", detail=f"model `{file_name}` failed to load: {err}")
                ) from err

    def validate(self, yang_path: YangPath, doc: dict) -> None:
        """Check one document's structure, types and patterns. An empty document is always valid.

        Leafref and `must` constraints are not checked, because they need the data of other paths.

        Raises:
            NornirNautobotException: `E3043` with libyang's message when the document is invalid.
        """
        if not doc:
            return
        with self._lock:
            try:
                data_node = self._context.parse_data_mem(json.dumps(doc), "json", strict=True, parse_only=True)
            except self._error_class as err:
                raise NornirNautobotException(get_error_message("E3043", path=yang_path.path, detail=str(err))) from err
            if data_node is not None:
                data_node.free()


def get_yang_validator(models_path: str) -> Optional[YangValidator]:
    """Return a `YangValidator` for `models_path`, or `None` when it is empty and validation is off."""
    if not models_path:
        return None
    return YangValidator(models_path)


def render_yang_intended(  # pylint: disable=too-many-arguments
    *,
    yang_path: YangPath,
    jinja_root: str,
    rendered_jinja_template: str,
    jinja_env: Environment,
    context: dict,
    validator: Optional[YangValidator] = None,
) -> dict:
    """Render one YANG rule's Jinja snippet into a normalized, optionally validated, document.

    The snippet is `get_yang_file_path(jinja_root, rendered_jinja_template, yang_path, ".j2")`. Its output may
    be YAML or JSON. Empty output means nothing is configured and becomes `{}`, which matches the `{}` a
    RESTCONF server returns for an empty container.

    Raises:
        NornirNautobotException: `E3041` when the snippet does not exist, `E3042` when it fails to render or its
            output is not `{}` or a mapping with the single key `yang_path.top_level_key`, and `E3043` when the
            validator rejects it.
    """
    template_file = get_yang_file_path(jinja_root, rendered_jinja_template, yang_path, ".j2")
    if not os.path.isfile(template_file):
        raise NornirNautobotException(get_error_message("E3041", path=yang_path.path, file=template_file))

    def invalid(detail):
        return NornirNautobotException(get_error_message("E3042", path=yang_path.path, detail=detail))

    # An overlay keeps the shared environment's filters and settings and gives this render its own loader, so
    # threads rendering for different repos never change the shared environment.
    environment = jinja_env.overlay(loader=FileSystemLoader(jinja_root))
    template_name = os.path.relpath(template_file, jinja_root)
    try:
        rendered = environment.get_template(template_name).render(**context)
    except TemplateError as err:
        raise invalid(f"template failed to render: {err}") from err

    try:
        doc = yaml.safe_load(rendered)
    except yaml.YAMLError as err:
        raise invalid(f"output is not YAML or JSON: {err}") from err
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise invalid(f"output is a {type(doc).__name__}, not a mapping")
    expected_key = yang_path.top_level_key
    if doc and list(doc) != [expected_key]:
        raise invalid(f"top-level keys are {sorted(doc)}, expected only `{expected_key}`")

    if validator:
        validator.validate(yang_path, doc)
    return doc
