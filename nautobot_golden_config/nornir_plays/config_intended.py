"""Nornir job for generating the intended config."""

# pylint: disable=relative-beyond-top-level
import logging
import os
from datetime import datetime

from django.utils.timezone import make_aware
from nautobot_plugin_nornir.constants import NORNIR_SETTINGS
from nautobot_plugin_nornir.logger import NornirLogger
from nautobot_plugin_nornir.plugins.inventory.nautobot_orm import NautobotORMInventory
from nornir import InitNornir
from nornir.core.plugins.inventory import InventoryPluginRegister
from nornir.core.task import Result, Task
from nornir_nautobot.exceptions import NornirNautobotException
from nornir_nautobot.plugins.tasks.dispatcher import dispatcher

from nautobot_golden_config.exceptions import IntendedGenerationFailure
from nautobot_golden_config.models import GoldenConfig
from nautobot_golden_config.nornir_plays.processor import ProcessGoldenConfig
from nautobot_golden_config.utilities.constant import PLUGIN_CFG
from nautobot_golden_config.utilities.db_management import close_threaded_db_connections
from nautobot_golden_config.utilities.graphql import graph_ql_query
from nautobot_golden_config.utilities.helper import (
    dispatch_params,
    get_django_env,
    render_jinja_template,
    verify_settings,
)
from nautobot_golden_config.utilities.yang import (
    canonical_json,
    get_file_rule_drivers,
    get_yang_file_path,
    get_yang_rules,
    get_yang_validator,
    render_yang_intended,
    strip_template_extension,
    write_yang_document,
)

InventoryPluginRegister.register("nautobot-inventory", NautobotORMInventory)
LOGGER = logging.getLogger(__name__)


def generate_yang_intended(  # pylint: disable=too-many-arguments
    task: Task, logger: NornirLogger, obj, settings, yang_rules: list, jinja_env, validator=None
) -> dict:
    """Render, validate and write one intended document per YANG rule.

    Every rule is attempted, so one broken snippet does not stop the others from being written.

    Returns:
        dict: `{path: document}` for every YANG rule.

    Raises:
        NornirNautobotException: After every other document is written, when any rule failed with E3041 to E3043.
    """
    rendered_jinja_template = render_jinja_template(obj, logger, strip_template_extension(settings.jinja_path_template))
    rendered_intended_template = render_jinja_template(
        obj, logger, strip_template_extension(settings.intended_path_template)
    )
    documents, failed, error_codes = {}, [], set()
    for _, yang_path in yang_rules:
        try:
            document = render_yang_intended(
                yang_path=yang_path,
                jinja_root=settings.jinja_repository.filesystem_path,
                rendered_jinja_template=rendered_jinja_template,
                jinja_env=jinja_env,
                context=task.host.data,
                validator=validator,
            )
        except NornirNautobotException as err:
            logger.error(str(err), extra={"object": obj})
            failed.append(yang_path.path)
            error_codes.add(str(err).split(":", 1)[0])
            continue
        write_yang_document(
            get_yang_file_path(
                settings.intended_repository.filesystem_path, rendered_intended_template, yang_path, ".json"
            ),
            document,
        )
        documents[yang_path.path] = document
    if failed:
        raise NornirNautobotException(
            f"`{', '.join(sorted(error_codes))}:` Unable to generate {len(failed)} of {len(yang_rules)} YANG intended document(s): {', '.join(failed)}."
        )
    return documents


@close_threaded_db_connections
def run_template(  # pylint: disable=too-many-arguments,too-many-locals
    task: Task,
    logger: NornirLogger,
    device_to_settings_map,
    job_class_instance,
    jinja_env,
    yang_rules=None,
    file_rule_drivers=frozenset(),
    yang_validator=None,
) -> Result:
    """Render Jinja Template.

    Only one template is supported, so the expectation is that that template includes all other templates.

    Args:
        task (Task): Nornir task individual object
        logger (NornirLogger): Logger to log messages to.
        global_settings (GoldenConfigSetting): The settings for GoldenConfigApp.
        job_class_instance (Result): The the output from the Nautobot Job instance being run.
        yang_rules (dict): `get_yang_rules()` output, `{network_driver: [(rule, YangPath), ...]}`.
        file_rule_drivers (set): Network drivers that have CLI, JSON or XML rules. A driver with YANG rules and no
            others renders its YANG snippets only, without the device template.
        yang_validator (YangValidator): Validates YANG documents, or `None` when validation is off.

    Returns:
        result (Result): Result from Nornir task
    """
    obj = task.host.data["obj"]
    settings = device_to_settings_map[obj.id]

    intended_obj = GoldenConfig.objects.filter(device=obj).first()
    if not intended_obj:
        intended_obj = GoldenConfig.objects.create(device=obj)
    intended_obj.intended_last_attempt_date = task.host.defaults.data["now"]
    intended_obj.save()

    network_driver = obj.platform.network_driver
    device_yang_rules = (yang_rules or {}).get(network_driver, [])
    yang_only = bool(device_yang_rules) and network_driver not in file_rule_drivers

    job_class_instance.request.user = job_class_instance.user
    status, device_data = graph_ql_query(job_class_instance.request, obj, settings.sot_agg_query.query)
    if status != 200:  # noqa: PLR2004
        error_msg = f"`E3012:` The GraphQL query return a status of {str(status)} with error of {str(device_data)}"
        logger.error(error_msg, extra={"object": obj})
        raise NornirNautobotException(error_msg)

    task.host.data.update(device_data)

    if yang_only:
        generated_config = canonical_json(
            generate_yang_intended(task, logger, obj, settings, device_yang_rules, jinja_env, yang_validator)
        )
    else:
        intended_directory = settings.intended_repository.filesystem_path
        intended_path_template_obj = render_jinja_template(obj, logger, settings.intended_path_template)
        output_file_location = os.path.join(intended_directory, intended_path_template_obj)
        jinja_template = render_jinja_template(obj, logger, settings.jinja_path_template)
        generated_config = task.run(
            task=dispatcher,
            name="GENERATE CONFIG",
            obj=obj,
            logger=logger,
            jinja_template=jinja_template,
            jinja_root_path=settings.jinja_repository.filesystem_path,
            output_file_location=output_file_location,
            jinja_filters=jinja_env.filters,
            jinja_env=jinja_env,
            **dispatch_params("generate_config", network_driver, logger),
        )[1].result["config"]
        if device_yang_rules:
            generate_yang_intended(task, logger, obj, settings, device_yang_rules, jinja_env, yang_validator)

    intended_obj.intended_last_success_date = task.host.defaults.data["now"]
    intended_obj.intended_config = generated_config
    intended_obj.save()

    logger.info("Successfully generated the intended configuration.", extra={"object": obj})

    return Result(host=task.host, result=generated_config)


def config_intended(job):
    """
    Nornir play to generate configurations.

    Args:
        job (Job): The Nautobot Job instance being run.

    Returns:
        None: Intended configuration files are written to filesystem.

    Raises:
        IntendedGenerationFailure: If failure found in Nornir tasks then Exception will be raised.
    """
    now = make_aware(datetime.now())
    logger = NornirLogger(job.job_result, job.logger.getEffectiveLevel())

    for setting in set(job.gc_advanced_settings_filter["intended"][True].values()):
        verify_settings(
            logger,
            setting,
            [
                "jinja_repository",
                "jinja_path_template",
                "intended_repository",
                "intended_path_template",
                "sot_agg_query",
            ],
        )

    jinja_env = get_django_env()
    yang_rules = get_yang_rules()
    file_rule_drivers = get_file_rule_drivers()
    yang_validator = None
    if yang_rules:
        try:
            yang_validator = get_yang_validator(PLUGIN_CFG.get("yang_models_path", ""))
        except NornirNautobotException as err:
            logger.error(str(err))
            raise
    try:
        with InitNornir(
            runner=NORNIR_SETTINGS.get("runner"),
            logging={"enabled": False},
            inventory={
                "plugin": "nautobot-inventory",
                "options": {
                    "credentials_class": NORNIR_SETTINGS.get("credentials"),
                    "params": NORNIR_SETTINGS.get("inventory_params"),
                    "queryset": job.task_qs,
                    "defaults": {"now": now},
                },
            },
        ) as nornir_obj:
            nr_with_processors = nornir_obj.with_processors([ProcessGoldenConfig(logger)])

            logger.debug("Run nornir render config tasks.")
            # Run the Nornir Tasks
            results = nr_with_processors.run(
                task=run_template,
                name="RENDER CONFIG",
                logger=logger,
                device_to_settings_map=job.gc_advanced_settings_filter["intended"][True],
                job_class_instance=job,
                jinja_env=jinja_env,
                yang_rules=yang_rules,
                file_rule_drivers=file_rule_drivers,
                yang_validator=yang_validator,
            )
    except NornirNautobotException as err:
        logger.error(
            f"`E3029:` NornirNautobotException raised during intended tasks. Original exception message: ```{err}```"
        )
        # re-raise Exception if it's raised from nornir-nautobot or nautobot-app-nornir
        if str(err).startswith("`E2") or str(err).startswith("`E1"):
            raise NornirNautobotException(err) from err
    if results.failed:
        raise IntendedGenerationFailure()
