# Navigating Config Plans

The natural progression for the Golden Config application is providing the ability to execute config deployments. One specific example is to work toward making one or more devices configuration compliant. To aid in this effort, the Golden Config application has the ability to generate plans containing sets of configuration commands from various sources with the intent of deploying them to devices.

The current sources of these plans (i.e. plan types) are as follows:

- The **Intended** configuration(s) of Compliance Feature(s)
- The **Missing** configuration(s) of Compliance Feature(s)
- The **Remediation** configuration(s) of Compliance Feature(s) (*)
- A **Manual** set of configuration commands

!!! note
    The Intended, Missing and Remediation configuration come from the [Configuration Compliance](./app_feature_compliance.md#compliance-details-view) object that is created when you run the [Perform Configuration Compliance Job](./app_feature_compliance.md#starting-a-compliance-job).

Much like a Configuration Compliance object, each Config Plan is tied directly to a single Device.

## Viewing a Config Plan

You can view a plan by navigating to **Golden Config -> Config Plans** and choosing a generated plan from the list. A Config Plan comprises of the following fields:

- **Device**: The device the plan is to be deployed to.
- **Date Created**: The date the plan was generated.
- **Plan Type**: The type of plan used to generate it.
- **Config Set**: The set of commands to be deployed.
- **Features** (If Applicable): The Compliance Feature(s) the config set was generated from.
- **Change Control ID** (Optional): A text field that be used for grouping and filtering plans.
- **Change Control URL** (Optional): A URL field that can be used to link to an external system tracking change controls.
- **Job Result**: The Job that generated the plan(s).
- **Status**: The deployment status of the plan (`Not Deployed`, `In Progress`, `Completed` or `Failed`). It is independent of the approval state.
- **Approval State**: The state of the plan's Approval Workflow (`Pending`, `Approved`, `Denied` or `Canceled`). See [Approving Config Plans](#approving-config-plans).

![Config Plan View](../images/ss1_config_plan-view_light.png#only-light){ .on-glb }
![Config Plan View](../images/ss1_config_plan-view_dark.png#only-dark){ .on-glb }

## Generating Config Plans

In order to generate a plan, navigate to **Golden Config -> Config Plans** and hit the **Add** button. After choosing the type of plan you want to generate, you can then filter the list of devices you want to generate a Config Plan for by selecting either the list of devices themselves or a by choosing one or more related items such as Location or Status. If you select a plan type that is derived from a Configuration Compliance object, you will have the ability to only generate plans for one or more features, but selecting no features will generate plans for all applicable features.

In addition, you have the ability to specify a Change Control ID & URL that can be associated with all of the plans that will be generated. This can come in handy when it comes to filtering the list of plans to ultimately deploy.

Once you have selected the appropriate options, you can click the **Generate** button which will start a Job to generate the plans.

### Screenshots

![Config Plan Generate Missing](../images/ss1_config_plan-generate-missing_light.png#only-light){ .on-glb }
![Config Plan Generate Missing](../images/ss1_config_plan-generate-missing_dark.png#only-dark){ .on-glb }

![Config Plan Generate Filters](../images/ss1_config_plan-generate-filters_light.png#only-light){ .on-glb }
![Config Plan Generate Filters](../images/ss1_config_plan-generate-filters_dark.png#only-dark){ .on-glb }

![Config Plan Generate Manual](../images/ss1_config_plan-generate-manual_light.png#only-light){ .on-glb }
![Config Plan Generate Manual](../images/ss1_config_plan-generate-manual_dark.png#only-dark){ .on-glb }

### Generating Config Plans via API

The HTTP(S) POST method is not currently enabled for the Config Plan serializer to create plans directly via API. Instead you may run the **Generate Config Plans** Job directly via the `/api/extras/jobs/Generate Config Plans/run/` API endpoint.

## Editing a Config Plan

After a Config Plan is generated you have the ability to edit (or bulk edit) the following fields:

- Change Control ID
- Change Control URL
- Status
- Notes
- Tags

!!! note
    You will not be able to modify the Config Set after generation. If it does not contain the desired commands, you will need to delete the plan and recreate it after ensuring the source of the generated commands has been updated.

![Config Plan Edit](../images/ss1_config_plan-edit_light.png#only-light){ .on-glb }
![Config Plan Edit](../images/ss1_config_plan-edit_dark.png#only-dark){ .on-glb }

If the Config Plan has post processing functions, you can render the post processed config to validate and approve a Config Plan.

![Config Plan Post Processing Button](../images/ss1_config_plan_pp_button_light.png#only-light){ .on-glb }
![Config Plan Post Processing Button](../images/ss1_config_plan_pp_button_dark.png#only-dark){ .on-glb }

Post Processing occurs in a modal popup, and allows a user to view the configuration before approving the Config Plan.

![Intended Configuration Web UI](../images/ss1_config_plan_pp-rendered_light.png#only-light){ .on-glb }
![Intended Configuration Web UI](../images/ss1_config_plan_pp-rendered_dark.png#only-dark){ .on-glb }

## Approving Config Plans

A Config Plan can only be deployed once its Nautobot [Approval Workflow](https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/approval-workflow/) is approved. The workflow is selected per [Golden Config Setting](./app_getting_started.md), so devices in different scopes can use different approval processes.

Each plan generated for a device whose Golden Config Setting selects a **Config Plan Approval Workflow** starts its own workflow, so plans for 50 devices create 50 workflows. The **Generate Config Plans** job does not create any plan if a device in scope has no workflow selected. See [E3036](../admin/troubleshooting/E3036.md).

The approval state is shown on the plan, and the workflow never changes its **Status**, which tracks the deployment of the plan: `Not Deployed` when it is generated, `In Progress` while it is deploying, then `Completed` or `Failed`. A `Failed` plan can be deployed again, a `Completed` plan cannot.

A denied or canceled workflow is final. Delete the plan and generate it again once the cause has been corrected.

The **Deploy Config Plans** job fails without deploying anything if the workflow of any plan in the batch is not `Approved`. See [E3025](../admin/troubleshooting/E3025.md).

!!! warning
    Config Plans generated before a workflow was required have none, so they cannot be deployed, even if they were approved by their status. The upgrade moves plans on the `Approved` and `Not Approved` statuses to `Not Deployed`. Delete them and generate them again once the Golden Config Setting selects a workflow.

### Setting Up an Approval Workflow

1. Create a group for the approvers and add the users to it.
2. Under **Extras -> Approval Workflow Definitions**, add a definition with **Model content type** `nautobot_golden_config | config plan` and one or more stages that use the approver group.
3. Edit the Golden Config Setting and select the definition for **Config Plan Approval Workflow**.

Approvers need the `extras.view_approvalworkflowstage`, `extras.change_approvalworkflowstage` and `nautobot_golden_config.view_configplan` permissions. They find their plans on the **Approver Dashboard** under **Extras -> Approval Workflows**.

!!! warning
    A device uses only the matching Golden Config Setting with the highest weight. If the device is also in the scope of another setting, such as **Default Settings**, give the setting that selects the workflow a strictly higher weight.
