"""Nornir job for backing up actual config."""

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

from nautobot_golden_config.error_codes import get_error_message
from nautobot_golden_config.exceptions import BackupFailure
from nautobot_golden_config.models import ConfigRemove, ConfigReplace, GoldenConfig
from nautobot_golden_config.nornir_plays.processor import ProcessGoldenConfig
from nautobot_golden_config.utilities.db_management import close_threaded_db_connections
from nautobot_golden_config.utilities.helper import (
    dispatch_params,
    render_jinja_template,
    verify_settings,
)
from nautobot_golden_config.utilities.yang import (
    canonical_json,
    check_yang_config_result,
    get_file_rule_drivers,
    get_yang_file_path,
    get_yang_rules,
    strip_template_extension,
    write_yang_document,
)

InventoryPluginRegister.register("nautobot-inventory", NautobotORMInventory)


def backup_yang_paths(task: Task, logger: logging.Logger, obj, settings, yang_rules: list) -> dict:
    """Fetch every YANG rule path with the dispatcher's `get_yang_config` and write one file per path.

    Returns:
        dict: `{path: document}` for every path that was backed up.

    Raises:
        NornirNautobotException: `E3046` when the dispatcher breaks the `get_yang_config` contract, and `E3040`
            after every other file is written when any path failed.
    """
    paths = [yang_path.path for _, yang_path in yang_rules]
    result = task.run(
        task=dispatcher,
        obj=obj,
        logger=logger,
        name="SAVE YANG BACKUPS TO FILES",
        paths=paths,
        **dispatch_params("get_yang_config", obj.platform.network_driver, logger),
    )[1].result
    try:
        config, failed = check_yang_config_result(result, paths)
    except NornirNautobotException as err:
        logger.error(str(err), extra={"object": obj})
        raise

    rendered_template = render_jinja_template(obj, logger, strip_template_extension(settings.backup_path_template))
    for _, yang_path in yang_rules:
        if yang_path.path in config:
            write_yang_document(
                get_yang_file_path(settings.backup_repository.filesystem_path, rendered_template, yang_path, ".json"),
                config[yang_path.path],
            )

    for path, reason in failed.items():
        logger.error(get_error_message("E3040", path=path, reason=reason), extra={"object": obj})
    if failed:
        raise NornirNautobotException(
            f"`E3040:` Unable to back up {len(failed)} of {len(paths)} YANG path(s): {', '.join(failed)}."
        )
    return {path: config[path] for path in paths}


@close_threaded_db_connections  # TODO: Is this still needed?
def run_backup(  # pylint: disable=too-many-arguments,too-many-locals
    task: Task,
    logger: logging.Logger,
    device_to_settings_map,
    remove_regex_dict,
    replace_regex_dict,
    yang_rules=None,
    file_rule_drivers=frozenset(),
) -> Result:
    r"""Backup configurations to disk.

    Args:
        task (Task): Nornir task individual object
        remove_regex_dict (dict): {'cisco_ios': ['^Building\\s+configuration.*\\n', '^Current\\s+configuration.*\\n', '^!\\s+Last\\s+configuration.*'], 'arista_eos': ['.s*']}
        replace_regex_dict (dict): {'cisco_ios': [{'regex_replacement': '<redacted_config>', 'regex_search': 'username\\s+\\S+\\spassword\\s+5\\s+(\\S+)\\s+role\\s+\\S+'}]}
        yang_rules (dict): `get_yang_rules()` output, `{network_driver: [(rule, YangPath), ...]}`.
        file_rule_drivers (set): Network drivers that have CLI, JSON or XML rules. A driver with YANG rules and no
            others is backed up per YANG path only, without `get_config`.

    Returns:
        result (Result): Result from Nornir task
    """
    obj = task.host.data["obj"]
    settings = device_to_settings_map[obj.id]

    backup_obj = GoldenConfig.objects.filter(device=obj).first()
    if not backup_obj:
        backup_obj = GoldenConfig.objects.create(
            device=obj,
        )
    backup_obj.backup_last_attempt_date = task.host.defaults.data["now"]
    backup_obj.save()

    network_driver = obj.platform.network_driver
    device_yang_rules = (yang_rules or {}).get(network_driver, [])
    yang_only = bool(device_yang_rules) and network_driver not in file_rule_drivers

    if settings.backup_test_connectivity is not False:
        task.run(
            task=dispatcher,
            logger=logger,
            obj=obj,
            name="TEST CONNECTIVITY",
            **dispatch_params("check_connectivity", network_driver, logger),
        )
    if yang_only:
        running_config = canonical_json(backup_yang_paths(task, logger, obj, settings, device_yang_rules))
    else:
        backup_directory = settings.backup_repository.filesystem_path
        backup_path_template_obj = render_jinja_template(obj, logger, settings.backup_path_template)
        backup_file = os.path.join(backup_directory, backup_path_template_obj)
        running_config = task.run(
            task=dispatcher,
            obj=obj,
            logger=logger,
            name="SAVE BACKUP CONFIGURATION TO FILE",
            backup_file=backup_file,
            remove_lines=remove_regex_dict.get(network_driver, []),
            substitute_lines=replace_regex_dict.get(network_driver, []),
            **dispatch_params("get_config", network_driver, logger),
        )[1].result["config"]
        if device_yang_rules:
            backup_yang_paths(task, logger, obj, settings, device_yang_rules)

    backup_obj.backup_last_success_date = task.host.defaults.data["now"]
    backup_obj.backup_config = running_config
    backup_obj.save()

    logger.info("Successfully extracted running configuration from device.", extra={"object": obj})

    return Result(host=task.host, result=running_config)


def config_backup(job):
    """
    Nornir play to backup configurations.

    Args:
        job (Job): The Nautobot Job instance being run.

    Returns:
        None: Backup configuration files are written to filesystem.

    Raises:
        BackupFailure: If failure found in Nornir tasks then Exception will be raised.
    """
    now = make_aware(datetime.now())
    logger = NornirLogger(job.job_result, job.logger.getEffectiveLevel())

    for setting in set(job.gc_advanced_settings_filter["backup"][True].values()):
        verify_settings(logger, setting, ["backup_repository", "backup_path_template"])

    # Build a dictionary, with keys of platform.network_driver, and the regex line in it for the netutils func.
    remove_regex_dict = {}
    for regex in ConfigRemove.objects.all():
        if not remove_regex_dict.get(regex.platform.network_driver):
            remove_regex_dict[regex.platform.network_driver] = []
        remove_regex_dict[regex.platform.network_driver].append({"regex": regex.regex})

    # Build a dictionary, with keys of platform.network_driver, and the regex and replace keys for the netutils func.
    replace_regex_dict = {}
    for regex in ConfigReplace.objects.all():
        if not replace_regex_dict.get(regex.platform.network_driver):
            replace_regex_dict[regex.platform.network_driver] = []
        replace_regex_dict[regex.platform.network_driver].append({"replace": regex.replace, "regex": regex.regex})

    yang_rules = get_yang_rules()
    file_rule_drivers = get_file_rule_drivers()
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

            logger.debug("Run nornir backup tasks.")
            results = nr_with_processors.run(
                task=run_backup,
                name="BACKUP CONFIG",
                logger=logger,
                device_to_settings_map=job.gc_advanced_settings_filter["backup"][True],
                remove_regex_dict=remove_regex_dict,
                replace_regex_dict=replace_regex_dict,
                yang_rules=yang_rules,
                file_rule_drivers=file_rule_drivers,
            )
            logger.debug("Completed configuration from devices.")
    except NornirNautobotException as err:
        logger.error(
            f"`E3027:` NornirNautobotException raised during backup tasks. Original exception message: ```{err}```"
        )
        # re-raise Exception if it's raised from nornir-nautobot or nautobot-app-nornir
        if str(err).startswith("`E2") or str(err).startswith("`E1"):
            raise NornirNautobotException(err) from err
    logger.debug("Completed configuration backup job for devices.")
    if results.failed:
        raise BackupFailure()
