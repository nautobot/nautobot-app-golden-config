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
    "E3025": ErrorCode(
        troubleshooting="The message lists the devices of the plans that are not approved, up to ten, with the state of the approval workflow, or `No workflow`. For a `Pending` workflow, approvers still need to approve it from the Approver Dashboard. For a `Denied` or `Canceled` workflow, or a plan with no workflow, the plan must be deleted and generated again.",
        description="The Deploy Config Plans job does not deploy any configuration when a config plan in the batch is not approved, and the job fails. A plan is approved only when its Approval Workflow is `Approved`. A plan without an Approval Workflow cannot be deployed.",
        error_message="Cannot deploy configuration(s). One or more config plans are not approved: {plan_details}.",
        recommendation="Remove the unapproved plans from the deployment, or get them approved, and run the job again. See [Approving Config Plans](../../user/app_feature_config_plans.md#approving-config-plans).",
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
    "E3035": ErrorCode(
        troubleshooting="Open the Approval Workflow Definition referenced by the Golden Config Setting and check that it has at least one stage.",
        description="A Config Plan was generated for a device whose Golden Config Setting names an Approval Workflow Definition that cannot be started, so the Config Plan was not created.",
        error_message="Cannot start approval workflow {definition} for the config plan on {device}, the definition has no stages.",
        recommendation="Add an approval stage to the Approval Workflow Definition, or remove it from the Golden Config Setting.",
    ),
    "E3036": ErrorCode(
        troubleshooting="Edit the Golden Config Setting that applies to the devices, which is the matching setting with the highest weight, and select a Config Plan Approval Workflow.",
        description="The Generate Config Plans job did not create any Config Plan because a device in scope has no Config Plan Approval Workflow selected by its Golden Config Setting, or no Golden Config Setting applies to it.",
        error_message="Cannot generate config plans, the Golden Config Setting of these devices does not select a Config Plan Approval Workflow: {devices}.",
        recommendation="Select a Config Plan Approval Workflow on the Golden Config Setting, then generate the config plans again.",
    ),
}
