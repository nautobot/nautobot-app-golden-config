"""Error codes used in Stacktrace and generated docs."""

from collections import namedtuple

ErrorCode = namedtuple("ErrorCode", ["troubleshooting", "description", "error_message", "recommendation"])

ERROR_CODES = {
    "E3XXX": ErrorCode(
        troubleshooting="Find the error code in the traceback, and search for it in the codebase.",
        description="This means a code snippet was calling get_error_code() with an error code that is not registered.",
        error_message="Un-Registered Error Code used.",
        recommendation="Add the error code to the `error_codes.py` file.",
    ),
    "E3032": ErrorCode(
        troubleshooting="Check the YAML file for the `platform_slug` or `platform_network_driver` key. If it is not unique, then you need to use the `platform_name` key instead.",
        description="Syncing Golden Config properties using Datasource feature, but using non-unique key..",
        error_message="Reference to {yaml_attr_name}: {yaml_attr_value}, is not unique. Please use platform_name key instead.",
        recommendation="Migrate the YAML file keys from `platform_slug` or `platform_network_driver` to `platform_name`.",
    ),
    "E3033": ErrorCode(
        troubleshooting="The platform key used in the YAML file cannot be found.",
        description="Searching for the platform key in the YAML file and it cannot be found in the database.",
        error_message="Reference to {yaml_attr_name}: {yaml_attr_value} is not available.",
        recommendation="Check the YAML file for misspellings or incorrect values, if using `platform_slug` or `platform_network_driver`, then migrate to `platform_name` key instead.",
    ),
    "E3034": ErrorCode(
        troubleshooting="The tag referenced in the YAML file cannot be found for the relevant object type. Confirm the tag exists AND that its `content_types` includes the model being synced (the directory name maps to the model, e.g. compliance_rules -> ComplianceRule).",
        description="Syncing Golden Config properties using the Datasource feature, but a referenced tag does not exist or is not associated with the model's content type.",
        error_message="Reference to tag {tag_reference} is not available for {model}.",
        recommendation="Create the tag in Nautobot and associate it with the {model} content type before syncing, or correct the tag reference in the YAML file.",
    ),
    "E3038": ErrorCode(
        troubleshooting="Open the named Golden Config Setting and confirm whether the matching `enable_<feature>` flag is intentionally off. If two or more Settings have overlapping scope, the one with the highest `weight` wins; lower-weighted Settings are ignored for this device.",
        description="The job did not run for this device because its highest-weighted Golden Config Setting has the corresponding `enable_<feature>` flag set to `False` — or, less commonly, the device is not in scope of any Setting at all.",
        error_message=(
            "Device {device_name} skipped for {feature} job — highest-weighted Golden Config Setting "
            "'{setting_name}' (weight {setting_weight}) has enable_{feature}=False. "
            "Alternate form when the device has no winning Setting: "
            "Device {device_name} skipped for {feature} job — no eligible Golden Config Setting."
        ),
        recommendation="Enable the corresponding `enable_<feature>` flag on the winning Golden Config Setting, or adjust Setting weights / Dynamic Group scope so a different Setting wins for this device.",
    ),
    "E3039": ErrorCode(
        troubleshooting="Either no devices were in scope of any Golden Config Setting, or every in-scope device was disabled on its winning Setting (each is named in a preceding E3038 entry).",
        description="Summary line fired once per feature when the job's filtered device set is empty. Suppressed when exactly one device was filtered (the single preceding E3038 already names it).",
        error_message=(
            "{feature_label} {label} skipped — all {skipped_count} in-scope devices have it disabled "
            "on their winning Setting (see E3038 entries above). "
            "Alternate form when no devices were in scope at all: "
            "{feature_label} {label} skipped — no devices in scope of any Golden Config Setting. "
            "Alternate form from the Config Plan and Deploy jobs when selected devices are out of scope: "
            "{feature_label} job skipped — none of the {skipped_count} selected devices are in scope of any "
            "Golden Config Setting (see E3038 entries above)."
        ),
        recommendation="Either expand a Golden Config Setting's Dynamic Group to include the intended devices, or enable the corresponding `enable_<feature>` flag on the winning Setting(s) named by the preceding E3038 entries.",
    ),
    "E3040": ErrorCode(
        troubleshooting="Check the reason in the message. A 404 usually means the path does not exist on the device or its RESTCONF server does not implement it.",
        description="The dispatcher's `get_yang_config` could not fetch one YANG rule path. The other paths are still backed up.",
        error_message="Unable to back up YANG path `{path}`: `{reason}`.",
        recommendation="Confirm the rule's path with a manual RESTCONF GET against the device, and fix the rule or the device's RESTCONF setup.",
    ),
    "E3041": ErrorCode(
        troubleshooting="Look for the template at the path in the message, inside the Jinja repository.",
        description="Generating intended configuration for a YANG rule, but its Jinja snippet does not exist.",
        error_message="Unable to locate YANG template for `{path}` at `{file}`.",
        recommendation="Add the snippet at `<rendered jinja_path_template without extension>/<container>/<module>[/<subpath>].j2` in the Jinja repository.",
    ),
    "E3042": ErrorCode(
        troubleshooting="Render the snippet and read its output. It must be YAML or JSON with a single top-level key naming the target node of the path, such as `<module>:<container>`, or empty.",
        description="A YANG rule's Jinja snippet failed to render, or its output is not a usable YANG document.",
        error_message="Rendered YANG document for `{path}` is invalid: `{detail}`.",
        recommendation='Fix the snippet so it renders to `{"<module>:<node>": {...}}` (YAML or JSON) for the target node of the path, or to nothing when it should be empty.',
    ),
    "E3043": ErrorCode(
        troubleshooting="Read libyang's message for the node and constraint that failed.",
        description="A YANG document does not conform to the YANG models in `yang_models_path`.",
        error_message="YANG validation failed for `{path}`: `{detail}`.",
        recommendation="Fix the snippet (or, for a backup, the device) so the document matches the model, or update the models folder to the device's model revision.",
    ),
    "E3044": ErrorCode(
        troubleshooting="Check that the `libyang` extra is installed and that `yang_models_path` points at an existing folder of `.yang` files.",
        description="YANG validation is configured with `yang_models_path`, but it cannot run.",
        error_message="YANG validation is configured but unavailable: `{detail}`.",
        recommendation="Install Golden Config with the `yang` extra (it needs `gcc` and the OS `libyang-dev` package), fix the folder path, or unset `yang_models_path` to turn validation off.",
    ),
    "E3045": ErrorCode(
        troubleshooting="Check that the backup and intended jobs ran for this device and wrote the per-path file named in the message.",
        description="Running compliance for a YANG rule, but its per-path backup or intended file does not exist.",
        error_message="Unable to locate {side} file for YANG path `{path}` at `{file}`.",
        recommendation="Run the backup or intended job for the device, and check its logs for E3040 to E3043.",
    ),
    "E3046": ErrorCode(
        troubleshooting="Check the dispatcher class set in `custom_dispatcher` for the platform.",
        description="The dispatcher's `get_yang_config` returned a result that does not match the documented contract.",
        error_message="Dispatcher returned an invalid result for `get_yang_config`: `{detail}`.",
        recommendation='Return `{"config": {path: document}, "failed": {path: reason}}` with every requested path in exactly one of the two.',
    ),
}


def get_error_message(error_code, **kwargs):
    """Get the error message for a given error code.

    Args:
        error_code (str): The error code.
        **kwargs: Any additional context data to be interpolated in the error message.

    Returns:
        str: The constructed error message.
    """
    try:
        error_message = ERROR_CODES.get(error_code, ERROR_CODES["E3XXX"]).error_message.format(**kwargs)
    except KeyError as missing_kwarg:
        error_message = f"Error Code was found, but failed to format, message expected kwarg `{missing_kwarg}`."
    except Exception:  # pylint: disable=broad-except
        error_message = "Error Code was found, but failed to format message, unknown cause."
    return f"{error_code}: {error_message}"
