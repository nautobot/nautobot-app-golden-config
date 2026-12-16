# Navigating Compliance Using YANG

YANG compliance checks YANG-modeled, API-first devices one YANG path at a time. Each `YANG` rule names one RESTCONF path. The backup job stores the device's JSON document for that path, the intended job renders a small Jinja snippet for it, and the compliance job compares the two.

Community SONiC is the first platform this was built and tested against. Any device that serves RFC 7951 JSON over RESTCONF can work, given a dispatcher that implements `get_yang_config` (see [Backup and the dispatcher](#backup-and-the-dispatcher)).

## Caveats

- A `YANG` rule's **Config to Match** holds exactly one **full** RESTCONF path, including the root, for example `/restconf/data/sonic-vlan:sonic-vlan`. The short form `sonic-vlan:sonic-vlan` is rejected, because vendors do not all use `/restconf/data/` as the root.
- The path from its first `module:container` segment onward names the rule's files, so several rules can check different parts of one container, such as `/restconf/data/openconfig-system:system/ntp` and `/restconf/data/openconfig-system:system/aaa`. Two `YANG` rules on one platform cannot use the same path, even with different roots.
- Remediation and config plans are not supported for `YANG` rules yet.
- **Config Ordered** decides whether list order matters. Leave it off for lists that a device returns sorted by key.
- The backup job's `remove_lines` and `substitute_lines` (Config Remove and Config Replace) and intended postprocessing do not apply to YANG documents.
- A platform can mix `YANG` rules with CLI, JSON or XML rules. A platform with only `YANG` rules has no full-device backup or intended file.

## How it works

Every job builds file locations the same way: `<repository>/<rendered path template>/<container>/<module>[/<subpath>]<extension>`, where `<subpath>` is the rest of the path after `module:container`, list keys included. A literal file extension at the end of the path template is dropped first, so YANG files sit in a folder beside the device's full config file on a mixed platform.

| Use | Template field | Extension | Example for `leaf01` and `/restconf/data/sonic-vlan:sonic-vlan` |
| --- | --- | --- | --- |
| Backup | `backup_path_template` = `{{ obj.name }}.cfg` | `.json` | `<backup repo>/leaf01/sonic-vlan/sonic-vlan.json` |
| Intended | `intended_path_template` = `{{ obj.name }}.cfg` | `.json` | `<intended repo>/leaf01/sonic-vlan/sonic-vlan.json` |
| Jinja snippet | `jinja_path_template` = `{{ obj.platform.network_driver }}.j2` | `.j2` | `<jinja repo>/sonic/sonic-vlan/sonic-vlan.j2` |

A deeper path adds folders: for `/restconf/data/openconfig-system:system/ntp`, the backup of `leaf01` is `<backup repo>/leaf01/system/openconfig-system/ntp.json`.

Only an extension written literally after the template's last `}}` is dropped. A device named `leaf01.example.com` keeps its full name as the folder.

Documents are written as JSON with sorted keys and four-space indentation, so unchanged data gives an unchanged file and Git diffs stay small.

### Backup and the dispatcher

For each device, the backup job collects the paths of the platform's `YANG` rules and calls the dispatcher method `get_yang_config` once with all of them. The dispatcher is set per platform with the `custom_dispatcher` setting (see [App Configuration](../admin/install.md#app-configuration)). The method must return:

```python
Result(
    host=task.host,
    result={
        "config": {"/restconf/data/sonic-vlan:sonic-vlan": {"sonic-vlan:sonic-vlan": {...}}},
        "failed": {"/restconf/data/sonic-port:sonic-port": "HTTP 404 Not Found"},
    },
)
```

- `paths` are the rule paths, used verbatim. The dispatcher only adds the scheme, host and port.
- Every requested path appears in exactly one of `config` and `failed`.
- The dispatcher writes no files; Golden Config writes them.
- A failure that stops every path, such as no connection or bad credentials, should raise as other dispatcher methods do.

A failed path is logged with [E3040](../admin/troubleshooting/E3040.md). The other paths are still written, and the device is marked failed. A result that breaks this contract is logged with [E3046](../admin/troubleshooting/E3046.md).

### Intended snippets

For each `YANG` rule, the intended job renders its snippet with the same Jinja environment, filters and GraphQL data as a device template. `{% include %}` and `{% import %}` resolve from the root of the Jinja repository.

The output may be YAML or JSON. It must be either empty or a mapping with the single top-level key a RESTCONF server returns for the path: the target node, qualified with its module, such as `sonic-vlan:sonic-vlan` for `/restconf/data/sonic-vlan:sonic-vlan` or `openconfig-system:ntp` for `/restconf/data/openconfig-system:system/ntp`. Empty output means nothing is configured and is stored as `{}`, which matches the `{}` a RESTCONF server returns for an empty container.

```jinja
{% if config_context.sonic.vlans %}
sonic-vlan:sonic-vlan:
  VLAN:
    VLAN_LIST:
{% for vlan in config_context.sonic.vlans %}
      - name: Vlan{{ vlan.vid }}
        vlanid: {{ vlan.vid }}
{% endfor %}
{% endif %}
```

A missing snippet is logged with [E3041](../admin/troubleshooting/E3041.md), and output that fails to render or parse with [E3042](../admin/troubleshooting/E3042.md). The other snippets are still written, and the device is marked failed.

### Validation

When `yang_models_path` points at a folder of `.yang` files, each intended document is validated against those models before it is written. A failure is logged with [E3043](../admin/troubleshooting/E3043.md).

- Install the optional extra: `pip install "nautobot-golden-config[yang]"`. It builds the libyang bindings, which need `gcc` and the operating system's `libyang-dev` package (Debian and Ubuntu).
- Use the models that match the device's software. On SONiC they are in `/usr/local/yang-models` on the device.
- Every model in the folder is loaded once per job run, because models reference each other.
- Each document is checked on its own for structure, types and patterns. Leafref and `must` constraints are not checked, because they depend on the data of other paths.

If `yang_models_path` is set but libyang is not installed or the folder does not exist, the job stops with [E3044](../admin/troubleshooting/E3044.md).

### Compliance

Each `YANG` rule loads its backup and intended documents and compares them with DeepDiff. **Missing** and **Extra** list the paths that differ, for example `root['sonic-port:sonic-port']['PORT']['PORT_LIST'][0]['mtu']`. If either file is missing, the rule is skipped, keeping its previous result, and [E3045](../admin/troubleshooting/E3045.md) is logged.

The device's configuration diff shows one section per YANG path, headed `backup/<container>/<module>[/<subpath>].json` and `intended/<container>/<module>[/<subpath>].json`.

## Quick Start Guide (community SONiC)

1. Enable RESTCONF on the device. It needs `sonic-mgmt-framework`, which not every community build includes.
1. Create a Platform with the network driver `sonic`, and give the device a primary IP address and a Secrets Group that holds its username and password. Golden Config's Nornir credentials class must read Secrets Groups.
1. Point the platform at a dispatcher that implements `get_yang_config`:

    ```python
    PLUGINS_CONFIG = {
        "nautobot_golden_config": {
            "custom_dispatcher": {"sonic": "my_package.dispatchers.RestconfSonic"},
            "yang_models_path": "/opt/nautobot/yang-models/sonic",  # optional, turns on validation
        },
    }
    ```

1. Create the rules, one per path, with **Config Type** `YANG`:

    | Feature | Config to Match |
    | --- | --- |
    | vlan | `/restconf/data/sonic-vlan:sonic-vlan` |
    | port | `/restconf/data/sonic-port:sonic-port` |
    | portchannel | `/restconf/data/sonic-portchannel:sonic-portchannel` |
    | interface | `/restconf/data/sonic-interface:sonic-interface` |

    ![Example YANG Rule](../images/01-navigating-compliance-yang.png)

1. Add one snippet per rule to the Jinja repository, for example `sonic/sonic-vlan/sonic-vlan.j2`.
1. Run **Backup Configurations**, then **Generate Intended Configurations**, then **Perform Configuration Compliance**.
1. Check the results in `Golden Config -> Configuration Compliance`.

    ![Example YANG Compliance Results](../images/02-navigating-compliance-yang.png)

1. Open the device's compliance tab to see each non-compliant path's intended and actual documents, with the differing paths under **Missing Configuration** and **Extra Configuration**.

    ![Example YANG Compliance Detail](../images/03-navigating-compliance-yang.png)
