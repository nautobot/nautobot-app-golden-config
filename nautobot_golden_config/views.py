"""Django views for Nautobot Golden Configuration."""  # pylint: disable=too-many-lines

import json
import logging

import yaml
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.db.models import Count, ExpressionWrapper, FloatField, Max, Q, Sum, Value
from django.db.models.functions import Coalesce, NullIf
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.generic import TemplateView, View
from django_pivot.pivot import pivot
from django_tables2 import RequestConfig
from nautobot.apps import views
from nautobot.apps.ui import (
    EChartsPanel,
    EChartsThemeColors,
    EChartsTypeChoices,
    queryset_to_nested_dict_keys_as_series,
)
from nautobot.core.views.mixins import PERMISSIONS_ACTION_MAP, ObjectDataComplianceViewMixin
from nautobot.dcim.models import Device
from nautobot.dcim.views import DeviceUIViewSet
from nautobot.extras.models import Job, JobResult
from rest_framework.decorators import action
from rest_framework.response import Response

from nautobot_golden_config import details, filters, forms, models, tables
from nautobot_golden_config.api import serializers
from nautobot_golden_config.utilities.config_postprocessing import get_config_postprocessing
from nautobot_golden_config.utilities.graphql import graph_ql_query
from nautobot_golden_config.utilities.helper import (
    add_intended_requirements_message,
    add_message,
    any_setting_enabled,
    any_settings_enabled,
    calculate_aggr_percentage,
)

# TODO: Future #4512
PERMISSIONS_ACTION_MAP.update(
    {
        "backup": "view",
        "compliance": "view",
        "intended": "view",
        "sotagg": "view",
        "postprocessing": "view",
        "devicetab": "view",
    }
)
LOGGER = logging.getLogger(__name__)

#
# GoldenConfig
#


def _split_unified_diff(diff_text):
    """Rebuild the original and modified text of each hunk in a unified diff.

    Returns a tuple of (original, modified) containing only the lines covered by the diff's hunks,
    with each hunk header kept on both sides as a separator.

    Expects the format stored in `GoldenConfig.compliance_config` by
    `nornir_plays.config_compliance.diff_files`: lines read with their own line endings, diffed with
    `lineterm=""` and joined with newlines, which leaves an empty string after each line.
    """
    original, modified = [], []
    in_hunk = False
    for line in diff_text.split("\n"):
        if line.startswith("@@"):
            in_hunk = True
            original.append(line)
            modified.append(line)
        elif not in_hunk or not line:
            # Skip the file header, and the empty strings left by lines that kept their own line ending.
            continue
        elif line.startswith("-"):
            original.append(line[1:])
        elif line.startswith("+"):
            modified.append(line[1:])
        else:
            original.append(line[1:])
            modified.append(line[1:])
    return "\n".join(original), "\n".join(modified)


class GoldenConfigUIViewSet(  # pylint: disable=abstract-method
    views.ObjectDetailViewMixin,
    views.ObjectDestroyViewMixin,
    views.ObjectBulkDestroyViewMixin,
    views.ObjectBulkUpdateViewMixin,
    views.ObjectListViewMixin,  # TODO: Changing the order of the mixins breaks things... why?
    ObjectDataComplianceViewMixin,  # TODO: Import from views after nautobot release
):
    """Views for the GoldenConfig model."""

    bulk_update_form_class = forms.GoldenConfigBulkEditForm
    table_class = tables.GoldenConfigTable
    filterset_class = filters.GoldenConfigFilterSet
    filterset_form_class = forms.GoldenConfigFilterForm
    queryset = models.GoldenConfig.objects.all()
    serializer_class = serializers.GoldenConfigSerializer
    action_buttons = ("export",)
    object_detail_content = details.golden_config

    def __init__(self, *args, **kwargs):
        """Used to set default variables on GoldenConfigUIViewSet."""
        super().__init__(*args, **kwargs)
        self.device = None
        self.output = ""
        self.structured_format = None
        self.title_name = None
        self.is_modal = None
        self.config_details = None
        self.action_template_name = None

    def filter_queryset(self, queryset):
        """Add a warning message when GoldenConfig Table is out of sync."""
        queryset = super().filter_queryset(queryset)
        # Only adding a message when no filters are applied
        if self.filter_params:
            return queryset

        sync_job = Job.objects.get(
            module_name="nautobot_golden_config.jobs", job_class_name="SyncGoldenConfigWithDynamicGroups"
        )
        sync_job_link = format_html(
            "<a href='{}'>{}</a>", reverse("extras:job_run", kwargs={"pk": sync_job.pk}), sync_job.name
        )
        out_of_sync_message = format_html(
            "The expected devices and actual devices here are not in sync. "
            "Running the job {} will put it back in sync.",
            sync_job_link,
        )

        gc_dynamic_group_device_pks = models.GoldenConfig.get_dynamic_group_device_pks()
        gc_device_pks = models.GoldenConfig.get_golden_config_device_ids()
        if gc_dynamic_group_device_pks != gc_device_pks:
            messages.warning(self.request, message=out_of_sync_message)

        return queryset

    def _get_device_context(self, instance):
        return {
            "Backup Config": reverse(
                "plugins:nautobot_golden_config:goldenconfig_backup", kwargs={"pk": instance.device.pk}
            ),
            "Intended Config": reverse(
                "plugins:nautobot_golden_config:goldenconfig_intended", kwargs={"pk": instance.device.pk}
            ),
            "Compliance Config": reverse(
                "plugins:nautobot_golden_config:goldenconfig_compliance", kwargs={"pk": instance.device.pk}
            ),
        }

    def get_extra_context(self, request, instance=None):
        """Get extra context data."""
        context = super().get_extra_context(request, instance)
        if self.action == "retrieve":
            context["device_object"] = self._get_device_context(instance)
        enabled = any_settings_enabled("backup", "intended", "compliance")
        context.update(enabled)
        jobs = []
        jobs.append(["BackupJob", enabled["backup"]])
        jobs.append(["IntendedJob", enabled["intended"]])
        jobs.append(["ComplianceJob", enabled["compliance"]])
        add_message(jobs, request)
        return context

    def _pre_helper(self, pk, request):
        self.device = Device.objects.get(pk=pk)
        if request.GET.get("config_plan_id"):
            self.config_details = models.ConfigPlan.objects.get(id=request.GET.get("config_plan_id"))
        else:
            self.config_details = models.GoldenConfig.objects.filter(device=self.device).first()
        self.action_template_name = "nautobot_golden_config/goldenconfig_details.html"
        self.structured_format = "json"
        self.is_modal = False
        if request.GET.get("modal") == "true":
            self.action_template_name = "nautobot_golden_config/goldenconfig_detailsmodal.html"
            self.is_modal = True

    def _post_render(self, request, **extra_context):
        context = {
            "output": self.output,
            "device": self.device,
            "device_name": self.device.name,
            "format": self.structured_format,
            "title_name": self.title_name,
            "is_modal": self.is_modal,
            **extra_context,
        }
        return render(request, self.action_template_name, context)

    @action(detail=True, methods=["get"])
    def backup(self, request, pk, *args, **kwargs):
        """Additional action to handle backup_config."""
        self._pre_helper(pk, request)
        self.output = self.config_details.backup_config
        self.structured_format = "cli"
        self.title_name = "Backup Configuration Details"
        return self._post_render(request)

    @action(detail=True, methods=["get"])
    def intended(self, request, pk, *args, **kwargs):
        """Additional action to handle intended_config."""
        self._pre_helper(pk, request)
        self.output = self.config_details.intended_config
        self.structured_format = "cli"
        self.title_name = "Intended Configuration Details"
        return self._post_render(request)

    @action(detail=True, methods=["get"])
    def postprocessing(self, request, pk, *args, **kwargs):
        """Additional action to handle postprocessing."""
        self._pre_helper(pk, request)
        self.output = get_config_postprocessing(self.config_details, request)
        self.structured_format = "cli"
        self.title_name = "Post Processing"
        return self._post_render(request)

    @action(detail=True, methods=["get"])
    def sotagg(self, request, pk, *args, **kwargs):
        """Additional action to handle sotagg."""
        self._pre_helper(pk, request)
        self.structured_format = "json"
        if request.GET.get("format") in ["json", "yaml"]:
            self.structured_format = request.GET.get("format")

        device_setting = models.GoldenConfigSetting.objects.get_for_device(self.device)
        if device_setting is not None:
            if not device_setting.enable_sotagg:
                self.output = {"Error": "SoT aggregation is not enabled on the device's `Golden Config Setting`"}
            elif device_setting.sot_agg_query is not None:
                _, self.output = graph_ql_query(request, self.device, device_setting.sot_agg_query.query)
            else:
                self.output = {"Error": "No saved `GraphQL Query` query was configured in the `Golden Config Setting`"}
        else:
            self.output = {"Error": f"{self.device.name} does not map to a Golden Config Setting."}

        if self.structured_format == "yaml":
            self.output = yaml.dump(json.loads(json.dumps(self.output)), default_flow_style=False)
        else:
            self.output = json.dumps(self.output, indent=4)
        self.title_name = "Aggregate Data"
        return self._post_render(request)

    @action(detail=True, methods=["get"])
    def compliance(self, request, pk, *args, **kwargs):
        """Additional action to handle compliance."""
        self._pre_helper(pk, request)

        self.output = ""
        self.structured_format = "diff"
        self.title_name = "Compliance Details"
        backup_date = self.config_details.backup_last_success_date
        intended_date = self.config_details.intended_last_success_date
        backup_config = self.config_details.backup_config
        intended_config = self.config_details.intended_config
        changed_sections_only = False
        no_differences = bool(backup_config and intended_config) and backup_config == intended_config
        if not (backup_config and intended_config):
            # The full configs are only stored in the database by the backup and intended jobs. When the
            # repositories are populated by other means, fall back to the diff stored by the compliance job,
            # which is empty when the device was compliant.
            if self.config_details.compliance_config:
                backup_config, intended_config = _split_unified_diff(self.config_details.compliance_config)
                changed_sections_only = True
            elif self.config_details.compliance_last_success_date:
                no_differences = True
        return self._post_render(
            request,
            backup_config=backup_config,
            intended_config=intended_config,
            backup_date=backup_date.strftime("%b %d %Y") if backup_date else None,
            intended_date=intended_date.strftime("%b %d %Y") if intended_date else None,
            changed_sections_only=changed_sections_only,
            no_differences=no_differences,
        )


#
# ConfigCompliance
#


def _get_filtered_compliance_device_ids(query_params):
    """Return a deduplicated list of device IDs from ConfigCompliance records that match query_params.

    Uses ConfigComplianceFilterSet so every filter condition (location, status, platform, etc.)
    hits the same device JOIN chain. .order_by() strips default ordering that would otherwise
    add extra columns to GROUP BY; .distinct() ensures each device_id appears exactly once
    even when multiple filter conditions would otherwise produce duplicate rows.
    """
    return list(
        filters.ConfigComplianceFilterSet(query_params, models.ConfigCompliance.objects.all())
        .qs.order_by()
        .values_list("device_id", flat=True)
        .distinct()
    )


def _get_feature_compliance_queryset(device_ids):
    """Return annotated ComplianceFeature queryset for the given device IDs.

    Annotates each ComplianceFeature with count, compliant, non_compliant, and comp_percent
    scoped to the provided device IDs. Uses filter= on Count/Sum so that no rows are inflated
    by JOIN multiplicity. comp_percent is NULL (not zero) when count is zero, preventing
    division-by-zero.
    """
    device_filter = Q(feature__rule__device__in=device_ids)
    return models.ComplianceFeature.objects.annotate(
        count=Count("feature__rule", filter=device_filter),
        compliant=Coalesce(Sum("feature__rule__compliance_int", filter=device_filter), 0),
        non_compliant=Count("feature__rule", filter=device_filter)
        - Coalesce(Sum("feature__rule__compliance_int", filter=device_filter), 0),
        comp_percent=ExpressionWrapper(
            100.0
            * Coalesce(Sum("feature__rule__compliance_int", filter=device_filter), 0)
            / NullIf(Count("feature__rule", filter=device_filter), Value(0)),
            output_field=FloatField(),
        ),
    ).order_by("-comp_percent")


def get_compliance_overview_queryset(query_params):
    """Return an annotated ComplianceFeature queryset scoped to devices matching query_params.

    Combines _get_filtered_compliance_device_ids and _get_feature_compliance_queryset:
    1. Extract a deduplicated list of device IDs from ConfigCompliance records that satisfy
       the filter — this is a plain DISTINCT SELECT, so no aggregation runs here.
    2. Annotate ComplianceFeature using those IDs as a CASE WHEN inside Count/Sum (the
       filter= parameter), never as a WHERE JOIN — so rows cannot multiply before GROUP BY.

    This separation is what prevents Cartesian-product inflation when any filter path
    traverses a one-to-many or many-to-many relationship before aggregation.
    """
    device_ids = _get_filtered_compliance_device_ids(query_params)
    return _get_feature_compliance_queryset(device_ids)


class ConfigComplianceUIViewSet(  # pylint: disable=abstract-method
    views.ObjectDetailViewMixin,
    views.ObjectDestroyViewMixin,
    views.ObjectBulkDestroyViewMixin,
    views.ObjectListViewMixin,
):
    """Views for the ConfigCompliance model."""

    filterset_class = filters.ConfigComplianceFilterSet
    filterset_form_class = forms.ConfigComplianceFilterForm
    queryset = models.ConfigCompliance.objects.all().order_by("device__name")
    serializer_class = serializers.ConfigComplianceSerializer
    table_class = tables.ConfigComplianceTable
    table_delete_class = tables.ConfigComplianceDeleteTable

    custom_action_permission_map = None
    action_buttons = ("export",)
    object_detail_content = details.config_compliance

    def __init__(self, *args, **kwargs):
        """Used to set default variables on ConfigComplianceUIViewSet."""
        super().__init__(*args, **kwargs)
        self.pk_list = None
        self.report_context = None
        self.store_table = None  # Used to store the table for bulk delete. No longer required in Nautobot 2.3.11

    def get_extra_context(self, request, instance=None):
        """A ConfigCompliance helper function to warn if the Job is not enabled to run."""
        context = super().get_extra_context(request, instance)
        # TODO Remove when dropping support for Nautobot < 2.3.11
        if self.action == "bulk_destroy":
            context["table"] = self.store_table

        enabled = any_settings_enabled("backup", "intended", "compliance")
        context.update(enabled)
        add_message([["ComplianceJob", enabled["compliance"]]], request)
        return context

    def alter_queryset(self, request):
        """Build actual runtime queryset as the build time queryset of table `pivoted`."""
        # Super because alter_queryset() calls get_queryset(), which is what calls queryset.restrict()
        self.queryset = super().alter_queryset(request)
        return pivot(
            self.queryset,
            ["device", "device__name"],
            "rule__feature__slug",
            "compliance_int",
            aggregation=Max,
        )

    def perform_bulk_destroy(self, request, **kwargs):
        """Overwrite perform_bulk_destroy to handle special use case in which the UI shows devices but want to delete ConfigCompliance objects."""
        model = self.queryset.model
        # `alter_queryset()` runs only after this method returns, so `self.queryset` is not restricted here yet.
        deletable_queryset = self.queryset.restrict(request.user, "delete")
        # Are we deleting *all* objects in the queryset or just a selected subset?
        if request.POST.get("_all"):
            filter_params = self.get_filter_params(request)
            if not filter_params:
                compliance_objects = model.objects.only("pk").all().values_list("pk", flat=True)
            elif self.filterset_class is None:
                raise NotImplementedError("filterset_class must be defined to use _all")
            else:
                compliance_objects = self.filterset_class(filter_params, model.objects.only("pk")).qs
            # When selecting *all* the resulting request args are ConfigCompliance object PKs
            self.pk_list = [item[0] for item in deletable_queryset.filter(pk__in=compliance_objects).values_list("id")]
        elif "_confirm" not in request.POST:
            # When it is not being confirmed, the pk's are the device objects.
            device_objects = request.POST.getlist("pk")
            self.pk_list = [
                item[0] for item in deletable_queryset.filter(device__pk__in=device_objects).values_list("id")
            ]
        else:
            self.pk_list = request.POST.getlist("pk")

        form_class = self.get_form_class(**kwargs)
        data = {}
        if "_confirm" in request.POST:
            form = form_class(request.POST)
            if form.is_valid():
                return self.form_valid(form)
            return self.form_invalid(form)

        table = self.table_delete_class(deletable_queryset.filter(pk__in=self.pk_list), orderable=False)

        if not table.rows:
            messages.warning(
                request,
                f"No {self.queryset.model._meta.verbose_name_plural} were selected for deletion.",
            )
            return redirect(self.get_return_url(request))

        # TODO Remove when dropping support for Nautobot < 2.3.11
        self.store_table = table

        if not request.POST.get("_all"):
            data.update({"table": table, "total_objs_to_delete": len(table.rows)})
        else:
            data.update({"table": None, "delete_all": True, "total_objs_to_delete": len(table.rows)})
        return Response(data)

    @action(detail=True, methods=["get"])
    def devicetab(self, request, pk, *args, **kwargs):
        """Additional action to handle backup_config."""
        device = get_object_or_404(Device, pk=pk)
        context = {}
        compliance_details = models.ConfigCompliance.objects.filter(device=device)
        context["compliance_details"] = compliance_details
        if request.GET.get("compliance") == "compliant":
            context["compliance_filter"] = "compliant"
            context["compliance_details"] = compliance_details.filter(compliance=True)
        elif request.GET.get("compliance") == "non-compliant":
            context["compliance_filter"] = "non-compliant"
            context["compliance_details"] = compliance_details.filter(compliance=False)

        context["active_tab"] = request.GET.get("tab")
        context["device"] = device
        context["object"] = device
        context["object_detail_content"] = DeviceUIViewSet.object_detail_content
        context["verbose_name"] = "Device"

        return render(request, "nautobot_golden_config/configcompliance_devicetab.html", context)

    @action(detail=False, methods=["get"], custom_view_base_action="view")
    def overview(self, request, *args, **kwargs):  # pylint: disable=too-many-locals
        """Custom action to show the visual report of the compliance stats."""
        # Basic Setup
        context = {}
        theme = request.COOKIES["theme"] if "theme" in request.COOKIES else "light"
        if theme not in ["light", "dark"]:
            theme = "light"

        context["filter_form"] = forms.ComplianceFeatureFilterFormAlt(request.GET)
        context["action_buttons"] = ("export",)

        # Queryset & Filter Setup

        filtered_device_ids = _get_filtered_compliance_device_ids(request.GET)
        feature_qs = _get_feature_compliance_queryset(filtered_device_ids)

        # Table Setup
        table = tables.ConfigComplianceGlobalFeatureTable(feature_qs, user=request.user)
        paginate = {
            "paginator_class": views.EnhancedPaginator,
            "per_page": views.get_paginate_count(request),
        }
        RequestConfig(request, paginate).configure(table)
        context["table"] = table

        # Bar Chart Setup
        chart_data = queryset_to_nested_dict_keys_as_series(
            queryset=feature_qs,
            record_key="slug",
            value_keys=["compliant", "non_compliant"],
        )

        bar_chart_panel = EChartsPanel(
            label="Compliance Overview",
            weight=100,
            chart_kwargs={
                "chart_type": EChartsTypeChoices.BAR,
                "header": "Compliance per Feature",
                "description": "This shows the compliance status for each feature.",
                "theme_colors": EChartsThemeColors.LIGHTER_GREEN_RED_COLORS,
                "data": chart_data,
            },
        )
        context["bar_chart_panel"] = [bar_chart_panel]

        # Pie Charts Setup
        # Re-use filtered_device_ids to avoid JOIN chains or Cartesian product
        cc_qs = models.ConfigCompliance.objects.filter(device_id__in=filtered_device_ids)

        # Device pie: total = distinct devices with ≥1 compliance record;
        # compliants = devices with zero non-compliant records.
        device_total = cc_qs.values("device_id").distinct().count()
        device_non_compliant = cc_qs.filter(compliance=False).values("device_id").distinct().count()
        device_aggr = calculate_aggr_percentage(
            {"total": device_total, "compliants": device_total - device_non_compliant}
        )

        pie_device_panel = EChartsPanel(
            label="Device Compliance Overview",
            weight=100,
            chart_kwargs={
                "chart_type": EChartsTypeChoices.PIE,
                "header": "Compliant vs Non-Compliant Devices",
                "description": "This shows the compliance status on a device level.",
                "theme_colors": EChartsThemeColors.LIGHTER_GREEN_RED_COLORS,
                "data": {
                    "Device Compliance": {
                        "Compliant": device_aggr["compliants"],
                        "Non-Compliant": device_aggr["non_compliants"],
                    }
                },
            },
        )
        context["pie_device_panel"] = [pie_device_panel]

        # Feature pie: total = all compliance records for filtered devices;
        # compliants = those marked compliant.
        feature_aggr = calculate_aggr_percentage(
            cc_qs.aggregate(total=Count("id"), compliants=Count("id", filter=Q(compliance=True)))
        )

        pie_feature_panel = EChartsPanel(
            label="Feature Compliance Overview",
            weight=100,
            chart_kwargs={
                "chart_type": EChartsTypeChoices.PIE,
                "header": "Compliant vs Non-Compliant Features",
                "description": "This shows the compliance status on a feature level.",
                "theme_colors": EChartsThemeColors.LIGHTER_GREEN_RED_COLORS,
                "data": {
                    "Feature Compliance": {
                        "Compliant": feature_aggr["compliants"],
                        "Non-Compliant": feature_aggr["non_compliants"],
                    }
                },
            },
        )
        context["pie_feature_panel"] = [pie_feature_panel]

        return Response(context)


class ComplianceFeatureUIViewSet(views.NautobotUIViewSet):
    """Views for the ComplianceFeature model."""

    bulk_update_form_class = forms.ComplianceFeatureBulkEditForm
    filterset_class = filters.ComplianceFeatureFilterSet
    filterset_form_class = forms.ComplianceFeatureFilterForm
    form_class = forms.ComplianceFeatureForm
    queryset = models.ComplianceFeature.objects.all()
    serializer_class = serializers.ComplianceFeatureSerializer
    table_class = tables.ComplianceFeatureTable
    lookup_field = "pk"
    object_detail_content = details.compliance_feature

    def get_extra_context(self, request, instance=None):
        """A ComplianceFeature helper function to warn if the Job is not enabled to run."""
        add_message([["ComplianceJob", any_setting_enabled("compliance")]], request)
        return super().get_extra_context(request, instance)


class ComplianceRuleUIViewSet(views.NautobotUIViewSet):
    """Views for the ComplianceRule model."""

    bulk_update_form_class = forms.ComplianceRuleBulkEditForm
    filterset_class = filters.ComplianceRuleFilterSet
    filterset_form_class = forms.ComplianceRuleFilterForm
    form_class = forms.ComplianceRuleForm
    queryset = models.ComplianceRule.objects.all()
    serializer_class = serializers.ComplianceRuleSerializer
    table_class = tables.ComplianceRuleTable
    lookup_field = "pk"
    object_detail_content = details.compliance_rule

    def get_extra_context(self, request, instance=None):
        """A ComplianceRule helper function to warn if the Job is not enabled to run."""
        add_message([["ComplianceJob", any_setting_enabled("compliance")]], request)
        return super().get_extra_context(request, instance)


class GoldenConfigSettingUIViewSet(views.NautobotUIViewSet):
    """Views for the GoldenConfigSetting model."""

    bulk_update_form_class = forms.GoldenConfigSettingBulkEditForm
    filterset_class = filters.GoldenConfigSettingFilterSet
    filterset_form_class = forms.GoldenConfigSettingFilterForm
    form_class = forms.GoldenConfigSettingForm
    queryset = models.GoldenConfigSetting.objects.select_related("dynamic_group")
    serializer_class = serializers.GoldenConfigSettingSerializer
    table_class = tables.GoldenConfigSettingTable
    lookup_field = "pk"
    object_detail_content = details.golden_config_setting
    extra_buttons = ("clone",)

    def get_extra_context(self, request, instance=None):
        """A GoldenConfig helper function to warn if the Job is not enabled to run."""
        context = super().get_extra_context(request, instance)
        if self.action == "retrieve":
            dg = getattr(instance, "dynamic_group", None)
            context["dg_data"] = {"Dynamic Group": dg, "Filter Query Logic": dg.filter, "Scope of Devices": dg}

        enabled = any_settings_enabled("backup", "compliance", "deploy", "intended", "plan", "sotagg")
        all_features_enabled = list(enabled.values())

        jobs = []
        jobs.append(["BackupJob", enabled["backup"]])
        jobs.append(["IntendedJob", enabled["intended"]])
        jobs.append(["DeployConfigPlans", enabled["deploy"]])
        jobs.append(["ComplianceJob", enabled["compliance"]])
        jobs.append(["AllGoldenConfig", all_features_enabled])
        jobs.append(["AllDevicesGoldenConfig", all_features_enabled])
        add_message(jobs, request)

        # Non-blocking warning for Settings that have Intended enabled but are missing required fields.
        if self.action == "retrieve":
            add_intended_requirements_message([instance], request)
        elif self.action == "list":
            add_intended_requirements_message(self.queryset.restrict(request.user, "view"), request)
        return context


class ConfigRemoveUIViewSet(views.NautobotUIViewSet):
    """Views for the ConfigRemove model."""

    bulk_update_form_class = forms.ConfigRemoveBulkEditForm
    filterset_class = filters.ConfigRemoveFilterSet
    filterset_form_class = forms.ConfigRemoveFilterForm
    form_class = forms.ConfigRemoveForm
    queryset = models.ConfigRemove.objects.all()
    serializer_class = serializers.ConfigRemoveSerializer
    table_class = tables.ConfigRemoveTable
    lookup_field = "pk"
    object_detail_content = details.config_remove

    def get_extra_context(self, request, instance=None):
        """A ConfigRemove helper function to warn if the Job is not enabled to run."""
        add_message([["BackupJob", any_setting_enabled("backup")]], request)
        return super().get_extra_context(request, instance)


class ConfigReplaceUIViewSet(views.NautobotUIViewSet):
    """Views for the ConfigReplace model."""

    bulk_update_form_class = forms.ConfigReplaceBulkEditForm
    filterset_class = filters.ConfigReplaceFilterSet
    filterset_form_class = forms.ConfigReplaceFilterForm
    form_class = forms.ConfigReplaceForm
    queryset = models.ConfigReplace.objects.all()
    serializer_class = serializers.ConfigReplaceSerializer
    table_class = tables.ConfigReplaceTable
    lookup_field = "pk"
    object_detail_content = details.config_replace

    def get_extra_context(self, request, instance=None):
        """A ConfigReplace helper function to warn if the Job is not enabled to run."""
        add_message([["BackupJob", any_setting_enabled("backup")]], request)
        return super().get_extra_context(request, instance)


class RemediationSettingUIViewSet(views.NautobotUIViewSet):
    """Views for the RemediationSetting model."""

    # bulk_create_form_class = forms.RemediationSettingCSVForm
    bulk_update_form_class = forms.RemediationSettingBulkEditForm
    filterset_class = filters.RemediationSettingFilterSet
    filterset_form_class = forms.RemediationSettingFilterForm
    form_class = forms.RemediationSettingForm
    queryset = models.RemediationSetting.objects.all()
    serializer_class = serializers.RemediationSettingSerializer
    table_class = tables.RemediationSettingTable
    lookup_field = "pk"
    object_detail_content = details.config_remediation

    def get_extra_context(self, request, instance=None):
        """A RemediationSetting helper function to warn if the Job is not enabled to run."""
        add_message([["ComplianceJob", any_setting_enabled("compliance")]], request)
        return super().get_extra_context(request, instance)


class ConfigPlanUIViewSet(views.NautobotUIViewSet):
    """Views for the ConfigPlan model."""

    bulk_update_form_class = forms.ConfigPlanBulkEditForm
    filterset_class = filters.ConfigPlanFilterSet
    filterset_form_class = forms.ConfigPlanFilterForm
    form_class = forms.ConfigPlanForm
    queryset = models.ConfigPlan.objects.all()
    serializer_class = serializers.ConfigPlanSerializer
    table_class = tables.ConfigPlanTable
    lookup_field = "pk"
    action_buttons = ("add",)
    update_form_class = forms.ConfigPlanUpdateForm
    object_detail_content = details.config_plan

    def alter_queryset(self, request):
        """Build actual runtime queryset to automatically remove `Completed` by default."""
        if "Completed" not in request.GET.getlist("status"):
            return self.queryset.exclude(status__name="Completed")
        return self.queryset

    def get_extra_context(self, request, instance=None):
        """A ConfigPlan helper function to warn if the Job is not enabled to run."""
        context = super().get_extra_context(request, instance)
        jobs = []
        enabled = any_settings_enabled("plan", "deploy")
        jobs.append(["GenerateConfigPlans", enabled["plan"]])
        jobs.append(["DeployConfigPlans", enabled["deploy"]])
        jobs.append(["DeployConfigPlanJobButtonReceiver", enabled["deploy"]])
        add_message(jobs, request)
        return context


class ConfigPlanBulkDeploy(views.ObjectPermissionRequiredMixin, View):
    """View to run the Config Plan Deploy Job."""

    queryset = models.ConfigPlan.objects.all()

    def get_required_permission(self):
        """Permissions required for the view."""
        return "extras.run_job"

    # Once https://github.com/nautobot/nautobot/issues/4529 is addressed, can turn this on.
    # Permalink reference: https://github.com/nautobot/nautobot-app-golden-config/blob/017d5e1526fa9f642b9e02bfc7161f27d4948bef/nautobot_golden_config/views.py#L609-L612
    # @action(detail=False, methods=["post"])
    # def bulk_deploy(self, request):
    def post(self, request):
        """Enqueue the job and redirect to the job results page."""
        config_plan_pks = request.POST.getlist("pk")
        if not config_plan_pks:
            messages.warning(request, "No Config Plans selected for deployment.")
            return redirect("plugins:nautobot_golden_config:configplan_list")

        job_data = {"config_plan": config_plan_pks}
        job = Job.objects.get(name="Generate Config Plans")

        job_result = JobResult.enqueue_job(
            job,
            request.user,
            data=job_data,
            **job.job_class.serialize_data(request),
        )
        return redirect(job_result.get_absolute_url())


class GenerateIntendedConfigView(PermissionRequiredMixin, TemplateView):
    """View to generate the intended configuration."""

    template_name = "nautobot_golden_config/generate_intended_config.html"
    permission_required = ["dcim.view_device", "extras.view_gitrepository"]

    def get_context_data(self, **kwargs):
        """Get the context data for the view."""
        context = super().get_context_data(**kwargs)
        context["form"] = forms.GenerateIntendedConfigForm()
        return context
